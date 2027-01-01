#!/usr/bin/env python3
# coding: utf-8
"""
Worker daemon — polls /data/jobs/ for pending jobs and queries NCDR risk levels
directly via WMS GetFeatureInfo API (no browser required).
"""

import os
import json
import glob
import time
import math
import csv
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from html import escape as _esc

TW_TZ = timezone(timedelta(hours=8))
def now_tw():
    return datetime.now(TW_TZ).strftime('%Y-%m-%d %H:%M:%S')

import requests
from bs4 import BeautifulSoup
import folium

from retry_utils import failed_indexes, merge_retry
from geom_utils import extract_placemarks
from cache_utils import WmsCache
from progress_utils import build_progress, should_write
from extra_utils import safe_cell, extra_columns
from cancel_utils import is_cancelled, clear_cancel, orphan_flags

_session = requests.Session()
_session.headers.update({'User-Agent': 'ncdr-risk-scanner'})

DATA_DIR    = os.environ.get('DATA_DIR', '/data')
JOBS_DIR    = os.path.join(DATA_DIR, 'jobs')
RESULTS_DIR = os.path.join(DATA_DIR, 'results')
KML_DIR     = os.path.join(DATA_DIR, 'kmls')
KML_NS      = 'http://www.opengis.net/kml/2.2'

TOKEN_URL     = 'https://dra.ncdr.nat.gov.tw/Frontend/Tools/GetToken'
FLOOD_WMS_URL = 'https://dwgis1.ncdr.nat.gov.tw/server/services/MAP0626AR6GWLsFlood/AR6GWLsFlood_TW/MapServer/WMSServer'
LAND_WMS_URL  = 'https://dwgis1.ncdr.nat.gov.tw/server/services/MAP0626AR6GWLsLand/AR6GWLsLand_TW/MapServer/WMSServer'
SCENARIO_LAYERS = {
    '1.5C': '68',
    '2C':   '43',
    '4C':   '20',
}
DEFAULT_SCENARIO = '2C'
ALL_SCENARIOS = 'all'   # 一次查 1.5／2／4°C 三種情境，結果並排比較

RISK_COLORS = {
    '第一級': '#CACABA',
    '第二級': '#CAB453',
    '第三級': '#CA7D1D',
    '第四級': '#CA3B00',
    '第五級': '#9F0000',
}
RISK_LEVELS = {1: '第一級', 2: '第二級', 3: '第三級', 4: '第四級', 5: '第五級'}

for d in [JOBS_DIR, RESULTS_DIR, KML_DIR]:
    os.makedirs(d, exist_ok=True)

# 座標＋情境的查詢結果快取；WMS_CACHE_DAYS=0 即停用
try:
    _cache_days = float(os.environ.get('WMS_CACHE_DAYS', '7'))
except ValueError:
    _cache_days = 7
_cache = WmsCache(os.path.join(DATA_DIR, 'cache', 'wms-cache.json'), days=_cache_days)

_seed = '/app/test.kml'
if os.path.exists(_seed) and not os.path.exists(os.path.join(KML_DIR, 'test.kml')):
    shutil.copy(_seed, os.path.join(KML_DIR, 'test.kml'))


# ── Token 管理 ────────────────────────────────────────────

_token = None
_token_expires = 0
TOKEN_TTL = 50 * 60  # 50 分鐘（官方 55 分鐘，留緩衝）

def get_token():
    global _token, _token_expires
    if _token and time.time() < _token_expires:
        return _token
    for attempt in range(3):
        try:
            print("取得 NCDR token...")
            r = _session.get(TOKEN_URL, timeout=10)
            r.raise_for_status()
            _token = r.text.strip()
            _token_expires = time.time() + TOKEN_TTL
            print(f"token 取得成功（有效至 {datetime.fromtimestamp(_token_expires).strftime('%H:%M:%S')}）")
            return _token
        except Exception as e:
            if attempt < 2:
                print(f"token 取得失敗（第 {attempt+1} 次）：{e}，重試中...")
                time.sleep(2 ** attempt)
            else:
                raise RuntimeError(f"無法取得 NCDR token：{e}") from e


# ── 座標轉換 ─────────────────────────────────────────────

def to_3857(lat, lon):
    x = lon * 20037508.34 / 180
    y = math.log(math.tan((90 + lat) * math.pi / 360)) / (math.pi / 180)
    y = y * 20037508.34 / 180
    return x, y


# ── WMS 查詢通用函式 ──────────────────────────────────────

def _wms_query(url, lat, lon, layer):
    token = get_token()
    cx, cy = to_3857(lat, lon)
    d = 200
    params = {
        'REQUEST': 'GetFeatureInfo', 'SERVICE': 'WMS', 'VERSION': '1.3.0',
        'LAYERS': layer, 'QUERY_LAYERS': layer, 'STYLES': '',
        'CRS': 'EPSG:3857',
        'BBOX': f'{cx-d},{cy-d},{cx+d},{cy+d}',
        'WIDTH': '101', 'HEIGHT': '101', 'I': '50', 'J': '50',
        'INFO_FORMAT': 'text/html', 'TOKEN': token,
    }
    for attempt in range(3):
        try:
            r = _session.get(url, params=params, timeout=20)
            r.encoding = 'utf-8'
            rows = BeautifulSoup(r.text, 'html.parser').find_all('tr')
            if len(rows) >= 2:
                headers = [td.get_text(strip=True) for td in rows[0].find_all(['th', 'td'])]
                values  = [td.get_text(strip=True) for td in rows[1].find_all(['th', 'td'])]
                return dict(zip(headers, values))
            return {}
        except Exception as e:
            if attempt < 2:
                wait = 2 ** attempt
                print(f"    WMS 查詢失敗（第 {attempt+1} 次），{wait}s 後重試：{e}")
                time.sleep(wait)
            else:
                raise


def _parse_level(val):
    try:
        n = int(float(val))
        return RISK_LEVELS.get(n, '無')
    except (ValueError, TypeError):
        return '無'


# ── 風險查詢 ─────────────────────────────────────────────

def query_risk(lat, lon, scenario=DEFAULT_SCENARIO):
    """先查快取；只有成功解析出等級的結果才寫入快取。"""
    cached = _cache.get(lat, lon, scenario)
    if cached is not None:
        return cached
    result = _query_risk_uncached(lat, lon, scenario)
    if result['flood_risk'] != '無':
        _cache.put(lat, lon, scenario, result)
    return result


def _query_risk_uncached(lat, lon, scenario):
    layer = SCENARIO_LAYERS.get(scenario, SCENARIO_LAYERS[DEFAULT_SCENARIO])
    flood = _wms_query(FLOOD_WMS_URL, lat, lon, layer)
    land  = _wms_query(LAND_WMS_URL,  lat, lon, layer)

    result = {
        'flood_risk':        _parse_level(flood.get('眾數_R')),
        'flood_hazard':      _parse_level(flood.get('眾數_H')),
        'flood_vuln':        _parse_level(flood.get('v_lv')),
        'flood_hazard_vuln': _parse_level(flood.get('眾數_HV')),
        'flood_exposure':    _parse_level(flood.get('e1_lv')),
        'land_hazard':       _parse_level(land.get('眾數_H')),
        'land_hazard_vuln':  _parse_level(land.get('眾數_HV')),
    }

    # 地圖顏色以淹水風險為主
    main_level = result['flood_risk']
    result['level'] = main_level
    result['color'] = RISK_COLORS.get(main_level, '#888888')
    return result


def _level_num(label):
    for n, name in RISK_LEVELS.items():
        if name == label:
            return n
    return None


def query_risk_all(lat, lon):
    """查三種情境：主要欄位沿用預設情境，另附各情境淹水風險與升降趨勢。"""
    per = {sc: query_risk(lat, lon, sc) for sc in SCENARIO_LAYERS}
    result = dict(per[DEFAULT_SCENARIO])
    for sc, r in per.items():
        result[f'flood_risk_{sc}'] = r['flood_risk']
        result[f'land_hazard_{sc}'] = r['land_hazard']
    low  = _level_num(per['1.5C']['flood_risk'])
    high = _level_num(per['4C']['flood_risk'])
    if low is None or high is None:
        result['flood_trend'] = '無資料'
    elif high > low:
        result['flood_trend'] = '上升'
    elif high < low:
        result['flood_trend'] = '下降'
    else:
        result['flood_trend'] = '持平'
    return result


# ── KML 解析 ─────────────────────────────────────────────

def parse_kml(kml_path):
    """回傳地點清單；面與線以中心點代表（geom 記錄來源類型），無法解析座標的地標略過並記錄。"""
    entries, bad = extract_placemarks(ET.parse(kml_path).getroot())
    for i, name in bad:
        print(f"  第 {i} 個地標「{name}」無法解析座標，已略過")
    return entries


# ── 結果輸出 ─────────────────────────────────────────────

CSV_FIELDS = [
    ('name',             '地點名稱'),
    ('lon',              '經度'),
    ('lat',              '緯度'),
    ('geom',             '幾何類型'),
    ('flood_risk',       '淹水風險'),
    ('flood_hazard',     '淹水危害度'),
    ('flood_vuln',       '淹水脆弱度'),
    ('flood_hazard_vuln','淹水危害脆弱度'),
    ('flood_exposure',   '淹水暴露度'),
    ('land_hazard',      '坡地危害度'),
    ('land_hazard_vuln', '坡地危害脆弱度'),
]

RISK_FIELDS = [key for key, _ in CSV_FIELDS[3:]]

# 三情境模式額外輸出的欄位（1.5°C → 4°C 淹水風險升降）
COMPARE_FIELDS = [
    ('flood_risk_1.5C',  '淹水風險(1.5°C)'),
    ('flood_risk_2C',    '淹水風險(2°C)'),
    ('flood_risk_4C',    '淹水風險(4°C)'),
    ('land_hazard_1.5C', '坡地危害度(1.5°C)'),
    ('land_hazard_2C',   '坡地危害度(2°C)'),
    ('land_hazard_4C',   '坡地危害度(4°C)'),
    ('flood_trend',      '風險趨勢(1.5→4°C)'),
]

def save_results(results, output_dir, compare=False):
    os.makedirs(output_dir, exist_ok=True)
    fields = CSV_FIELDS + COMPARE_FIELDS if compare else CSV_FIELDS
    extras = extra_columns(results, {label for _, label in CSV_FIELDS + COMPARE_FIELDS})

    with open(os.path.join(output_dir, 'results.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow([label for _, label in fields] + [label for _, label in extras])
        for r in results:
            writer.writerow([r.get(key, '') for key, _ in fields]
                            + [safe_cell((r.get('extra') or {}).get(key, '')) for key, _ in extras])

    if not results:
        return

    center_lat = sum(r['lat'] for r in results) / len(results)
    center_lon = sum(r['lon'] for r in results) / len(results)
    m = folium.Map(location=[center_lat, center_lon], zoom_start=12)
    for r in results:
        popup_html = (
            f"<b>{_esc(str(r['name']))}</b><br>"
            f"淹水風險：{_esc(str(r['flood_risk']))}<br>"
            f"淹水危害度：{_esc(str(r['flood_hazard']))}<br>"
            f"淹水脆弱度：{_esc(str(r['flood_vuln']))}<br>"
            f"淹水危害脆弱度：{_esc(str(r['flood_hazard_vuln']))}<br>"
            f"淹水暴露度：{_esc(str(r['flood_exposure']))}<br>"
            f"坡地危害度：{_esc(str(r['land_hazard']))}<br>"
            f"坡地危害脆弱度：{_esc(str(r['land_hazard_vuln']))}"
        )
        if compare:
            popup_html += (
                f"<hr style='margin:4px 0'>淹水風險 1.5°C：{_esc(str(r.get('flood_risk_1.5C', '錯誤')))}"
                f" ／ 2°C：{_esc(str(r.get('flood_risk_2C', '錯誤')))}"
                f" ／ 4°C：{_esc(str(r.get('flood_risk_4C', '錯誤')))}<br>"
                f"趨勢：{_esc(str(r.get('flood_trend', '無資料')))}"
            )
        folium.CircleMarker(
            location=[r['lat'], r['lon']],
            radius=10,
            color=r['color'],
            fill=True,
            fill_color=r['color'],
            fill_opacity=0.8,
            popup=folium.Popup(popup_html, max_width=250),
            tooltip=f"{r['name']}｜淹水風險：{r['flood_risk']}",
        ).add_to(m)
    m.save(os.path.join(output_dir, 'map.html'))


def _write_job(job_file, job):
    """原子寫入：先寫暫存檔再 rename，避免讀到寫到一半的 JSON。"""
    tmp = job_file + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(job, f, ensure_ascii=False)
    os.replace(tmp, job_file)


# ── 工作處理 ─────────────────────────────────────────────

def query_entry(entry, scenario):
    """查詢單一地點；失敗時回傳標成「錯誤」的結果，不丟例外。"""
    try:
        if scenario == ALL_SCENARIOS:
            risk = query_risk_all(entry['lat'], entry['lon'])
        else:
            risk = query_risk(entry['lat'], entry['lon'], scenario)
        print(f"  {entry['name']} → 淹水:{risk['flood_risk']} 坡地H:{risk['land_hazard']}")
        return {**entry, **risk}
    except Exception as e:
        print(f"  {entry['name']} 錯誤: {e}")
        return {**entry, 'level': '錯誤', 'color': '#000000',
                **{k: '錯誤' for k in RISK_FIELDS}}


def _finalize_job(job, job_id, results, scenario):
    """輸出 CSV／地圖／完整結果 JSON，並更新工作摘要。"""
    save_results(results, os.path.join(RESULTS_DIR, job_id), scenario == ALL_SCENARIOS)
    with open(os.path.join(RESULTS_DIR, job_id, 'results.json'), 'w', encoding='utf-8') as f:
        json.dump(results, f, ensure_ascii=False)
    job['status']   = 'done'
    job.pop('progress', None)
    job.pop('partial', None)
    job['finished'] = now_tw()
    job['count']    = len(results)
    reserved = {label for _, label in CSV_FIELDS + COMPARE_FIELDS}
    job['extra_cols'] = [label for _, label in extra_columns(results, reserved)]
    job['summary']  = {lvl: sum(1 for r in results if r.get('flood_risk') == lvl)
                       for lvl in ['第五級', '第四級', '第三級', '第二級', '第一級', '無', '錯誤']}
    job['results']  = [{**{k: r.get(k, '無') for k in ['name', 'lat', 'lon', *RISK_FIELDS]},
                        'scenario': scenario}
                       for r in results]


def query_entries(entries, scenario, job_file, job):
    """逐一查詢地點，並定期把進度（已查／總數／預估剩餘秒數）寫回 job 檔。

    每查完一點檢查取消旗標；被取消就中斷，回傳 (已查結果, 是否被取消)。
    """
    total, t0, results = len(entries), time.time(), []
    job['progress'] = build_progress(0, total, 0)
    for entry in entries:
        if is_cancelled(JOBS_DIR, job['id']):
            return results, True
        results.append(query_entry(entry, scenario))
        done = len(results)
        if should_write(done, total):
            job['progress'] = build_progress(done, total, time.time() - t0)
            _write_job(job_file, job)
    return results, False


def process_retry(job_file, job):
    """只重查原結果中失敗的地點，其餘沿用，合併後重新輸出。"""
    job_id   = job['id']
    scenario = job.get('scenario', DEFAULT_SCENARIO)
    try:
        with open(os.path.join(RESULTS_DIR, job_id, 'results.json'), encoding='utf-8') as f:
            results = json.load(f)
        idx = failed_indexes(results)
        print(f"[{job_id}] 重查 {len(idx)} 個失敗地點")
        retried_list, _ = query_entries([results[i] for i in idx], scenario, job_file, job)
        retried = dict(zip(idx, retried_list))
        # 重查用原本的地點資料，避免殘留舊的錯誤欄位
        retried = {i: {**r, 'name': results[i]['name'], 'lat': results[i]['lat'],
                       'lon': results[i]['lon']} for i, r in retried.items()}
        _finalize_job(job, job_id, merge_retry(results, retried), scenario)
        job.pop('retry', None)
    except Exception as e:
        print(f"[{job_id}] 重查失敗: {e}")
        job['status'] = 'error'
        job['error']  = f'重查失敗：{e}'
        job.pop('retry', None)
    _write_job(job_file, job)
    print(f"[{job_id}] 重查完成")


def process_job(job_file):
    with open(job_file, encoding='utf-8') as f:
        job = json.load(f)

    job_id   = job['id']
    kml_path = job['kml_path']
    print(f"[{job_id}] 處理 {job['kml_name']}")

    if is_cancelled(JOBS_DIR, job_id):  # 排隊期間就被取消
        clear_cancel(JOBS_DIR, job_id)
        job['status']   = 'cancelled'
        job['finished'] = now_tw()
        _write_job(job_file, job)
        return

    job['status']  = 'running'
    job['started'] = now_tw()
    _write_job(job_file, job)

    if job.get('retry'):
        process_retry(job_file, job)
        return

    try:
        entries = parse_kml(kml_path)  # 在 try 內，失敗會正確設為 error
        print(f"[{job_id}] {len(entries)} 個地點")

        scenario = job.get('scenario', DEFAULT_SCENARIO)
        _cache.hits = 0
        results, cancelled = query_entries(entries, scenario, job_file, job)
        job['cache_hits'] = _cache.hits
        if cancelled and not results:
            job.pop('progress', None)
            job['status']   = 'cancelled'
            job['finished'] = now_tw()
        else:
            _finalize_job(job, job_id, results, scenario)
            if cancelled:
                job['partial'] = {'done': len(results), 'total': len(entries)}

    except Exception as e:
        print(f"[{job_id}] 失敗: {e}")
        job['status'] = 'error'
        job['error']  = str(e)

    _write_job(job_file, job)
    clear_cancel(JOBS_DIR, job_id)
    print(f"[{job_id}] 完成")


def _cleanup_old_jobs(keep=100):
    """保留最新 keep 筆，其餘連同 results 一併刪除。"""
    all_jobs = sorted(glob.glob(os.path.join(JOBS_DIR, '*.json')))
    to_delete = all_jobs[:-keep] if len(all_jobs) > keep else []
    for job_file in to_delete:
        try:
            with open(job_file, encoding='utf-8') as f:
                job_id = json.load(f).get('id', '')
            os.remove(job_file)
            result_dir = os.path.join(RESULTS_DIR, job_id)
            if job_id and os.path.isdir(result_dir):
                shutil.rmtree(result_dir)
        except Exception as e:
            print(f"清除舊工作失敗 {job_file}: {e}")
    if to_delete:
        print(f"已清除 {len(to_delete)} 筆舊記錄")
    for flag in orphan_flags(JOBS_DIR):
        clear_cancel(JOBS_DIR, flag)


print("Worker 啟動（API 模式），監聽工作佇列...")
_cleanup_cycle = 0
while True:
    for job_file in sorted(glob.glob(os.path.join(JOBS_DIR, '*.json'))):
        try:
            with open(job_file, encoding='utf-8') as f:
                job = json.load(f)
            if job.get('status') == 'pending':
                process_job(job_file)
        except Exception as e:
            print(f"讀取工作失敗 {job_file}: {e}")
    _cleanup_cycle += 1
    if _cleanup_cycle >= 50:  # 每 ~100 秒清一次
        _cleanup_old_jobs()
        _cleanup_cycle = 0
    time.sleep(2)
