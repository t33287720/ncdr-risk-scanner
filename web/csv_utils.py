"""CSV 地點清單轉 KML：純函式，不依賴 Flask，方便單獨測試。"""
import csv
import io
from xml.sax.saxutils import escape

NAME_KEYS = ('名稱', 'name')
LAT_KEYS = ('緯度', 'lat', 'latitude')
LNG_KEYS = ('經度', 'lng', 'lon', 'longitude')
ADDR_KEYS = ('地址', 'address')
EXTRA_MAX_COLS = 5    # 額外欄位上限（超過的欄位忽略）
EXTRA_MAX_LEN = 100   # 額外欄位值的長度上限


def decode_csv(raw):
    """依序嘗試 UTF-8（含 BOM）與 Big5 解碼。"""
    for enc in ('utf-8-sig', 'big5'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError('無法判斷 CSV 編碼，請另存為 UTF-8')


def _find_col(header, keys):
    for i, h in enumerate(header):
        if h.strip().lower() in keys:
            return i
    return None


def parse_csv(raw):
    """回傳 (points, pending)；不需要額外欄位時用這個。細節見 parse_csv_extras。"""
    points, pending, _ = parse_csv_extras(raw)
    return points, pending


def parse_csv_extras(raw):
    """回傳 (points, pending, extras)。

    points：[(名稱, lon, lat)]，pending：[(名稱, 地址)]（該列沒有座標、只有地址，需轉換）。
    有緯度／經度欄時一律照座標處理；沒有座標欄但有地址欄時，所有列都進 pending。
    extras：{名稱: [{欄位: 值}, ...]}，為名稱／座標／地址以外的欄位（最多 EXTRA_MAX_COLS 欄，
    值截斷為 EXTRA_MAX_LEN 字）；同名地點依列順序排列，供 attach_extras 對回轉換後的地點。
    欄位缺漏或座標格式錯誤時丟出 ValueError（訊息可直接顯示）。
    """
    rows = list(csv.reader(io.StringIO(decode_csv(raw))))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise ValueError('CSV 是空的')
    header = rows[0]
    ni, yi, xi, ai = (_find_col(header, k) for k in (NAME_KEYS, LAT_KEYS, LNG_KEYS, ADDR_KEYS))
    has_coord = yi is not None and xi is not None
    if not has_coord and ai is None:
        missing = [label for label, idx in (('名稱', ni), ('緯度', yi), ('經度', xi)) if idx is None]
        raise ValueError('CSV 缺少欄位：' + '、'.join(missing) + '（需要「名稱,緯度,經度」或「名稱,地址」）')
    if ni is None:
        raise ValueError('CSV 缺少欄位：名稱（需要「名稱,緯度,經度」或「名稱,地址」）')
    used = {i for i in (ni, yi, xi, ai) if i is not None}
    extra_idx = [(i, h.strip()) for i, h in enumerate(header)
                 if i not in used and h.strip()][:EXTRA_MAX_COLS]
    points, pending, extras = [], [], {}
    for n, row in enumerate(rows[1:], 2):
        name = (row[ni].strip() if ni < len(row) else '') or f'地點 {n - 1}'
        extras.setdefault(name, []).append(
            {h: (row[i].strip()[:EXTRA_MAX_LEN] if i < len(row) else '') for i, h in extra_idx})
        if has_coord:
            try:
                lat, lon = float(row[yi]), float(row[xi])
            except (ValueError, IndexError):
                raise ValueError(f'第 {n} 列的緯度／經度不是數字')
            points.append((name, lon, lat))
        else:
            addr = row[ai].strip() if ai < len(row) else ''
            if not addr:
                raise ValueError(f'第 {n} 列沒有地址')
            pending.append((name, addr))
    if not points and not pending:
        raise ValueError('CSV 沒有任何地點')
    return points, pending, (extras if extra_idx else {})


def attach_extras(points, extras):
    """依名稱與列順序，把 parse_csv_extras 的 extras 配給最終地點，回傳與 points 等長的 list（可能為 {}）。"""
    queues = {k: list(v) for k, v in extras.items()}
    return [(queues.get(name) or [{}]).pop(0) for name, _, _ in points]


def csv_to_points(raw):
    """只接受含座標的 CSV，回傳 [(名稱, lon, lat)]；僅有地址的 CSV 請改用 parse_csv。"""
    points, pending = parse_csv(raw)
    if pending:
        raise ValueError('此 CSV 只有地址，沒有緯度／經度欄')
    return points


def points_to_kml(points, extras=None):
    """[(名稱, lon, lat)] → 與 worker 相容的 KML 字串（名稱已跳脫）。

    extras：與 points 等長的 [{欄位: 值}]，寫成 ExtendedData 讓 worker 帶進結果。
    """
    def ext(i):
        d = extras[i] if extras else None
        if not d:
            return ''
        return '<ExtendedData>' + ''.join(
            f'<Data name="{escape(k, {chr(34): "&quot;"})}"><value>{escape(v)}</value></Data>'
            for k, v in d.items()) + '</ExtendedData>'
    marks = ''.join(
        f'<Placemark><name>{escape(name)}</name>{ext(i)}'
        f'<Point><coordinates>{lon},{lat},0</coordinates></Point></Placemark>'
        for i, (name, lon, lat) in enumerate(points))
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            + marks + '</Document></kml>')
