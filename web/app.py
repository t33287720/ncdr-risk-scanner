import io
import os
import json
import uuid
import glob
import time
import csv as csv_mod
import xml.etree.ElementTree as ET
import requests as _requests
from datetime import datetime, timezone, timedelta
from summary_utils import build_summary
from score_utils import score_rows, add_score_columns, NOTE as SCORE_NOTE
from compare_utils import diff_jobs
from kml_utils import kml_warnings
from job_utils import delete_job_files, request_cancel
from csv_utils import parse_csv_extras, attach_extras, points_to_kml
from geocode_utils import geocode_rows

OLLAMA_URL   = os.environ.get('OLLAMA_URL', 'http://host.docker.internal:11434')
OLLAMA_MODEL = os.environ.get('OLLAMA_MODEL', 'llama3.1:8b')

TW_TZ = timezone(timedelta(hours=8))
def now_tw():
    return datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')

from flask import Flask, abort, jsonify, render_template, request, send_file
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024  # 32 MB

_prefix = os.environ.get('SCRIPT_NAME', '')
if _prefix:
    class _PrefixMiddleware:
        def __init__(self, wsgi_app):
            self.wsgi_app = wsgi_app
        def __call__(self, environ, start_response):
            environ['SCRIPT_NAME'] = _prefix
            path = environ.get('PATH_INFO', '')
            if path.startswith(_prefix):
                environ['PATH_INFO'] = path[len(_prefix):]
            return self.wsgi_app(environ, start_response)
    app.wsgi_app = _PrefixMiddleware(app.wsgi_app)

_STATIC_VER = str(int(time.time()))

@app.context_processor
def inject_ver():
    return {'ver': _STATIC_VER}

_LEVEL_CLASS = {'第一級':'lv1','第二級':'lv2','第三級':'lv3','第四級':'lv4','第五級':'lv5'}

@app.template_filter('risk_badge')
def risk_badge(val):
    from markupsafe import Markup
    if not val or val in ('—', '無', '無資料'):
        return Markup('<span class="risk-badge lv0">—</span>')
    cls = _LEVEL_CLASS.get(val, 'lv-err')
    return Markup(f'<span class="risk-badge {cls}">{val}</span>')

DATA_DIR    = os.environ.get('DATA_DIR', '/data')
KML_DIR     = os.path.join(DATA_DIR, 'kmls')
POINTS_DIR  = os.path.join(DATA_DIR, 'points')   # 快速查詢暫存，不顯示在列表
RESULTS_DIR = os.path.join(DATA_DIR, 'results')
JOBS_DIR    = os.path.join(DATA_DIR, 'jobs')

for d in [KML_DIR, POINTS_DIR, RESULTS_DIR, JOBS_DIR]:
    os.makedirs(d, exist_ok=True)


# ── Helpers ───────────────────────────────────────────────

def _load_jobs(limit=50):
    jobs = []
    for f in glob.glob(os.path.join(JOBS_DIR, '*.json')):
        try:
            with open(f, encoding='utf-8') as fh:
                jobs.append(json.load(fh))
        except Exception:
            pass
    # 依建立時間排序（最新的在前），取前 limit 筆
    jobs.sort(key=lambda j: j.get('created', ''), reverse=True)
    return jobs[:limit]


def _points_to_kml(points):
    """[{'name','lat','lon'}] → KML；轉換邏輯共用 csv_utils.points_to_kml。"""
    return points_to_kml(
        [(str(p.get('name', '未命名')), p['lon'], p['lat']) for p in points])


VALID_SCENARIOS = {'1.5C', '2C', '4C', 'all'}   # all = 三情境對比
SCENARIO_LABELS = {'1.5C': '1.5°C', '2C': '2°C', '4C': '4°C', 'all': '三情境對比'}

def _create_job(kml_name, scenario='2C'):
    return _create_job_with_path(kml_name, os.path.join(KML_DIR, kml_name), scenario, 'batch')

def _create_job_with_path(kml_name, kml_path, scenario='2C', job_type='point'):
    scenario = scenario if scenario in VALID_SCENARIOS else '2C'
    job_id = uuid.uuid4().hex[:8]
    job = {
        'id':       job_id,
        'kml_name': kml_name,
        'kml_path': kml_path,
        'scenario': scenario,
        'type':     job_type,
        'status':   'pending',
        'created':  now_tw(),
    }
    with open(os.path.join(JOBS_DIR, f'{job_id}.json'), 'w', encoding='utf-8') as f:
        json.dump(job, f, ensure_ascii=False)
    return job_id


# ── Pages ─────────────────────────────────────────────────

@app.route('/')
def index():
    kmls = []
    for f in sorted(glob.glob(os.path.join(KML_DIR, '*.kml'))):
        name = os.path.basename(f)
        kmls.append({
            'name':     name,
            'size':     os.path.getsize(f),
            'modified': datetime.fromtimestamp(os.path.getmtime(f), tz=TW_TZ).strftime('%Y-%m-%d %H:%M'),
        })
    jobs = _load_jobs()
    batch_jobs = [j for j in jobs if j.get('status') == 'done'
                  and j.get('type', 'batch') == 'batch'
                  and j.get('results')]
    map_jobs = [j for j in jobs if j.get('status') == 'done' and j.get('results')]
    return render_template('index.html', kmls=kmls, jobs=jobs,
                           batch_jobs=batch_jobs, map_jobs=map_jobs)


@app.route('/map-query')
def map_query():
    return render_template('map_query.html')


@app.route('/about')
def about():
    return render_template('about.html')


def _read_job(job_id):
    """讀取工作 JSON；找不到時回傳 None。"""
    job_file = os.path.join(JOBS_DIR, f'{job_id}.json')
    if not os.path.exists(job_file):
        return None
    with open(job_file, encoding='utf-8') as f:
        return json.load(f)


def _load_job_rows(job_id):
    job = _read_job(job_id)
    if job is None:
        abort(404)
    rows = []
    csv_path = os.path.join(RESULTS_DIR, job_id, 'results.csv')
    if os.path.exists(csv_path):
        with open(csv_path, encoding='utf-8-sig') as f:
            rows = list(csv_mod.DictReader(f))
    return job, rows


def _scenario_label(job):
    """回傳 (是否為三情境模式, 主表格的情境標籤)；三情境模式的主表格以 2°C 為基準，另有對比表。"""
    compare = job.get('scenario') == 'all'
    return compare, '2°C' if compare else SCENARIO_LABELS.get(job.get('scenario', '2C'), '2°C')


@app.route('/results/<job_id>')
def results(job_id):
    job, rows = _load_job_rows(job_id)
    compare, scenario_label = _scenario_label(job)
    overview = build_summary(rows, compare) if job.get('status') == 'done' else None
    history, diff, base_job = [], None, None
    if job.get('status') == 'done':
        # 同一份 KML、同情境、較早完成的分析可供比較
        history = [j for j in _load_jobs(200)
                   if j.get('id') != job_id and j.get('status') == 'done'
                   and j.get('kml_name') == job.get('kml_name')
                   and j.get('scenario') == job.get('scenario')
                   and j.get('created', '') < job.get('created', '')]
        want = request.args.get('compare', '')
        base_job = next((j for j in history if j.get('id') == want), None)
        if base_job:
            _, old_rows = _load_job_rows(base_job['id'])
            diff = diff_jobs(old_rows, rows)
    scores = score_rows(rows)
    return render_template('results.html', job=job, rows=rows, scenario_label=scenario_label,
                           compare=compare, overview=overview, history=history,
                           diff=diff, base_job=base_job, scores=scores, score_note=SCORE_NOTE)


LEVEL_NAMES = {1: '第一級', 2: '第二級', 3: '第三級', 4: '第四級', 5: '第五級'}
_LEVEL_NUM = {'第一級': 1, '第二級': 2, '第三級': 3, '第四級': 4, '第五級': 5}
# 報告用的風險維度：(CSV 欄位, 顯示名稱)
_REPORT_DIMS = [
    ('淹水風險', '淹水風險'), ('淹水危害度', '淹水危害度'), ('淹水脆弱度', '淹水脆弱度'),
    ('淹水危害脆弱度', '淹水危害脆弱度'), ('淹水暴露度', '淹水暴露度'),
    ('坡地危害度', '坡地危害度'), ('坡地危害脆弱度', '坡地危害脆弱度'),
]


@app.route('/results/<job_id>/report')
def results_report(job_id):
    job, rows = _load_job_rows(job_id)
    if job.get('status') != 'done':
        abort(404)
    _, scenario_label = _scenario_label(job)

    dims = []
    for col, label in _REPORT_DIMS:
        counts = {n: 0 for n in range(1, 6)}
        other = 0
        for r in rows:
            lv = _LEVEL_NUM.get((r.get(col) or '').strip())
            if lv:
                counts[lv] += 1
            else:
                other += 1
        dims.append({'label': label, 'counts': counts, 'other': other})

    ranked = []
    for r in rows:
        levels = [_LEVEL_NUM.get((r.get(col) or '').strip(), 0) for col, _ in _REPORT_DIMS]
        top = max(levels)
        if top:
            ranked.append((top, sum(levels), r))
    ranked.sort(key=lambda t: (-t[0], -t[1]))
    top_rows = [{'row': r, 'top': LEVEL_NAMES[top]} for top, _, r in ranked[:10]]

    return render_template('report.html', job=job, rows=rows, dims=dims,
                           top_rows=top_rows, scenario_label=scenario_label,
                           generated=now_tw(), level_names=LEVEL_NAMES)


@app.route('/results/<job_id>/map')
def results_map(job_id):
    path = os.path.join(RESULTS_DIR, job_id, 'map.html')
    if not os.path.exists(path):
        abort(404)
    return send_file(path)


@app.route('/results/<job_id>/csv')
def results_csv(job_id):
    path = os.path.join(RESULTS_DIR, job_id, 'results.csv')
    if not os.path.exists(path):
        abort(404)
    job = _read_job(job_id) or {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv_mod.DictReader(f))
    if not rows:
        return send_file(path, as_attachment=True,
                         download_name=f"{job.get('kml_name', job_id)}_results.csv")
    out = add_score_columns(rows)
    buf = io.StringIO()
    w = csv_mod.DictWriter(buf, fieldnames=list(out[0].keys()))
    w.writeheader()
    w.writerows(out)
    return send_file(io.BytesIO(buf.getvalue().encode('utf-8-sig')), mimetype='text/csv',
                     as_attachment=True, download_name=f"{job.get('kml_name', job_id)}_results.csv")


# ── API ───────────────────────────────────────────────────

KML_MAX_POINTS = 200

@app.route('/api/upload', methods=['POST'])
def upload_kml():
    if 'file' not in request.files:
        return jsonify({'error': '沒有上傳檔案'}), 400
    f = request.files['file']
    name = secure_filename(f.filename)
    ext = os.path.splitext(name)[1].lower()
    if ext not in ('.kml', '.csv'):
        return jsonify({'error': '只接受 .kml 或 .csv 檔案'}), 400
    failed = []
    converted = 0
    if ext == '.csv':
        try:
            points, pending, extras = parse_csv_extras(f.read())
        except ValueError as e:
            return jsonify({'error': f'{name}：{e}'}), 400
        if len(points) + len(pending) > KML_MAX_POINTS:
            return jsonify({'error': f'CSV 包含 {len(points) + len(pending)} 個地點，上限為 {KML_MAX_POINTS} 個'}), 400
        if pending:
            def _http_get(url, params):
                r = _requests.get(url, params=params, timeout=10,
                                  headers={'User-Agent': 'ncdr-risk-scanner/1.0'})
                r.raise_for_status()
                return r.json()
            geo_points, failed = geocode_rows(
                pending, _http_get, os.path.join(DATA_DIR, 'cache', 'geocode-cache.json'))
            converted = len(geo_points)
            points = points + geo_points
            if not points:
                return jsonify({'error': f'{name}：所有地址都轉換失敗',
                                'failed': [{'name': n, 'address': a} for n, a in failed]}), 400
        name = os.path.splitext(name)[0] + '.kml'
        path = os.path.join(KML_DIR, name)
        with open(path, 'w', encoding='utf-8') as out:
            out.write(points_to_kml(points, attach_extras(points, extras)))
    else:
        path = os.path.join(KML_DIR, name)
        f.save(path)
    # 檢查地點數量
    try:
        count = len(ET.parse(path).findall('.//{http://www.opengis.net/kml/2.2}Point'))
        if count > KML_MAX_POINTS:
            os.remove(path)
            return jsonify({'error': f'KML 包含 {count} 個地點，上限為 {KML_MAX_POINTS} 個'}), 400
    except Exception:
        pass  # 解析失敗讓 worker 處理
    return jsonify({'ok': True, 'name': name, 'warnings': kml_warnings(path),
                    'converted': converted,
                    'failed': [{'name': n, 'address': a} for n, a in failed]})


@app.route('/api/delete-kml', methods=['POST'])
def delete_kml():
    name = secure_filename((request.json or {}).get('name', ''))
    path = os.path.join(KML_DIR, name)
    if os.path.exists(path):
        os.remove(path)
    return jsonify({'ok': True})


@app.route('/api/delete-job/<job_id>', methods=['POST'])
def delete_job(job_id):
    job_id = secure_filename(job_id)
    job = _read_job(job_id) if job_id else None
    if job is None:
        return jsonify({'ok': False, 'error': '工作不存在'}), 404
    ok, err = delete_job_files(job_id, JOBS_DIR, RESULTS_DIR, job.get('status'))
    if not ok:
        return jsonify({'ok': False, 'error': '分析仍在執行中，無法刪除'}), 409
    return jsonify({'ok': True})


@app.route('/api/cancel/<job_id>', methods=['POST'])
def cancel_job(job_id):
    """取消等待中／分析中的工作：建立旗標檔，worker 在點與點之間檢查並中止。"""
    job_id = secure_filename(job_id)
    job = _read_job(job_id) if job_id else None
    if job is None:
        return jsonify({'ok': False, 'error': '工作不存在'}), 404
    ok, err = request_cancel(job_id, JOBS_DIR, job.get('status'))
    if not ok:
        return jsonify({'ok': False, 'error': '工作已結束，無法取消'}), 409
    return jsonify({'ok': True})


@app.route('/api/analyze', methods=['POST'])
def analyze():
    data     = request.json or {}
    kml_name = secure_filename(data.get('kml_name', ''))
    kml_path = os.path.realpath(os.path.join(KML_DIR, kml_name))
    if not kml_path.startswith(os.path.realpath(KML_DIR) + os.sep):
        return jsonify({'error': '無效的檔案名稱'}), 400
    if not os.path.exists(kml_path):
        return jsonify({'error': 'KML 不存在'}), 404
    scenario = data.get('scenario', '2C')
    job_id = _create_job(kml_name, scenario)
    return jsonify({'ok': True, 'job_id': job_id})


@app.route('/api/retry/<job_id>', methods=['POST'])
def retry_failed(job_id):
    """只重查失敗的地點：把已完成的工作改回 pending 並標記 retry，由 worker 處理。"""
    job_id = secure_filename(job_id)
    job = _read_job(job_id)
    if job is None:
        return jsonify({'error': '找不到工作'}), 404
    job_file = os.path.join(JOBS_DIR, f'{job_id}.json')
    if job.get('status') != 'done':
        return jsonify({'error': '分析尚未完成'}), 400
    if not any(r.get('flood_risk') == '錯誤' for r in job.get('results', [])):
        return jsonify({'error': '沒有失敗的地點'}), 400
    if not os.path.exists(os.path.join(RESULTS_DIR, job['id'], 'results.json')):
        return jsonify({'error': '此工作建立於舊版本，無法只重查失敗地點，請重新分析'}), 400
    job['status'] = 'pending'
    job['retry']  = True
    tmp = job_file + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(job, f, ensure_ascii=False)
    os.replace(tmp, job_file)
    return jsonify({'ok': True})


@app.route('/api/status/<job_id>')
def job_status(job_id):
    job = _read_job(job_id)
    if job is None:
        return jsonify({'error': '找不到工作'}), 404
    return jsonify(job)


@app.route('/api/save-points', methods=['POST'])
def save_points():
    """Save manually placed map points as a KML file."""
    data     = request.json or {}
    points   = data.get('points', [])
    filename = secure_filename(data.get('filename', 'manual.kml'))
    if not filename.endswith('.kml'):
        filename += '.kml'
    if not points:
        return jsonify({'error': '沒有地點'}), 400

    path = os.path.join(KML_DIR, filename)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(_points_to_kml(points))
    return jsonify({'ok': True, 'name': filename})



@app.route('/api/query-point', methods=['POST'])
def query_point():
    """Create a single-point analysis job — saves to points/ (not shown in KML list)."""
    data = request.json or {}
    try:
        lat = float(data.get('lat'))
        lon = float(data.get('lon'))
    except (TypeError, ValueError):
        return jsonify({'error': '無效的座標'}), 400
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return jsonify({'error': '座標超出範圍'}), 400
    label     = data.get('label') or f'{lat:.4f},{lon:.4f}'
    filename  = f'point_{uuid.uuid4().hex[:6]}.kml'
    kml_path  = os.path.join(POINTS_DIR, filename)

    with open(kml_path, 'w', encoding='utf-8') as f:
        f.write(_points_to_kml([{'name': label, 'lat': lat, 'lon': lon}]))

    scenario = data.get('scenario', '2C')
    job_id   = _create_job_with_path(filename, kml_path, scenario)
    return jsonify({'ok': True, 'job_id': job_id})


@app.route('/api/save-point-kml', methods=['POST'])
def save_point_kml():
    """把快速查詢的點另存為 KML（顯示在列表中），以時間戳命名。"""
    data    = request.json or {}
    try:
        lat = float(data.get('lat'))
        lon = float(data.get('lon'))
    except (TypeError, ValueError):
        return jsonify({'error': '無效的座標'}), 400
    label   = data.get('label') or f'{lat:.4f},{lon:.4f}'
    ts      = datetime.now(TW_TZ).strftime('%Y%m%d_%H%M%S')
    filename = secure_filename(f'query_{ts}.kml')

    with open(os.path.join(KML_DIR, filename), 'w', encoding='utf-8') as f:
        f.write(_points_to_kml([{'name': label, 'lat': lat, 'lon': lon}]))

    return jsonify({'ok': True, 'name': filename})


@app.route('/api/ai-analyze/<job_id>', methods=['POST'])
def ai_analyze(job_id):
    job = _read_job(job_id)
    if job is None:
        return jsonify({'error': '找不到工作'}), 404
    if job.get('status') != 'done' or not job.get('results'):
        return jsonify({'error': '分析尚未完成'}), 400

    scenario = SCENARIO_LABELS.get(job.get('scenario', '2C'), '2°C')
    results  = job['results']

    purpose = (request.json or {}).get('purpose', '選址評估')

    lines = ['地點名稱 | 淹水風險(整合) | 淹水危害度(強度) | 淹水脆弱度(承受力) | 淹水危害脆弱度 | 淹水暴露度(人口) | 坡地危害度 | 坡地危害脆弱度']
    for r in results:
        row = ' | '.join([
            r.get('name', '—'),
            r.get('flood_risk', '—'),
            r.get('flood_hazard', '—'),
            r.get('flood_vuln', '—'),
            r.get('flood_hazard_vuln', '—'),
            r.get('flood_exposure', '—'),
            r.get('land_hazard', '—'),
            r.get('land_hazard_vuln', '—'),
        ])
        lines.append(row)
    table = '\n'.join(lines)

    prompt = f"""以下是 {len(results)} 個地點在 NCDR「{scenario}暖化情境」下的災害風險資料（第一至五級，五級最高）：

{table}

指標說明：
- 淹水危害度：積水深度與範圍（越高越危險）
- 淹水脆弱度：當地居民承受災害的能力（越高越脆弱，越低代表有能力自我保護）
- 淹水暴露度：受影響的人口密度
- 淹水風險：三者的整合評分
- 坡地危害度：土石流或山崩風險

使用目的：{purpose}

請用繁體中文，針對上述目的，完成以下任務：
1. 比較這些地點的差異，指出哪些地點相對適合、哪些需要避免，說明理由（直接用地點名稱，不要只說「某地點」）。
2. 對最高風險的地點，說明在「{purpose}」情境下具體會發生什麼問題，以及可以採取的對策。
3. 列出 2-3 個做最終決策前需要進一步調查的問題。"""

    try:
        resp = _requests.post(
            f'{OLLAMA_URL}/api/generate',
            json={
                'model': OLLAMA_MODEL,
                'system': '你是一位專業的台灣氣候風險顧問，擅長解讀 NCDR 的災害風險指標並給出具體可行的建議。回答必須精準、有根據、直指問題核心，不說廢話。',
                'prompt': prompt,
                'stream': False,
                'options': {'temperature': 0.3, 'top_p': 0.9},
            },
            timeout=120,
        )
        resp.raise_for_status()
        analysis = resp.json().get('response', '').strip()
        return jsonify({'ok': True, 'analysis': analysis})
    except _requests.exceptions.ConnectionError:
        return jsonify({'error': f'無法連接 Ollama（{OLLAMA_URL}）'}), 503
    except Exception as e:
        app.logger.error(f'AI 分析失敗：{e}')
        return jsonify({'error': 'AI 分析失敗，請稍後再試'}), 500


if __name__ == '__main__':
    dev = os.environ.get('FLASK_DEBUG') == '1'
    app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=dev)
