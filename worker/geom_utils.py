"""KML 地標幾何解析：純函式，不依賴網路。
Point 直接取座標；Polygon／LineString 取中心點代表（web/kml_utils.py 有同樣邏輯，修改時請一併調整）。"""
KML_NS = '{http://www.opengis.net/kml/2.2}'


def parse_coords(text):
    """解析 KML coordinates 字串為 [(lon, lat)]；任一點格式錯誤就丟 ValueError。"""
    pts = []
    for tok in (text or '').split():
        parts = tok.split(',')
        if len(parts) < 2:
            raise ValueError('座標格式錯誤')
        pts.append((float(parts[0]), float(parts[1])))
    if not pts:
        raise ValueError('沒有座標')
    return pts


def centroid(pts):
    """多邊形面積加權質心；面積為 0 或頂點不足時退回頂點平均。"""
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    mean = (sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n)
    if n < 3:
        return mean
    a = cx = cy = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(a) < 1e-12:
        return mean
    return cx / (3 * a), cy / (3 * a)


EXTRA_MAX_COLS = 5
EXTRA_MAX_LEN = 100


def extract_extra(pm):
    """讀 Placemark 的 ExtendedData/Data（CSV 上傳的額外欄位），回傳 {欄位: 值}，最多 5 欄、值 100 字。"""
    out = {}
    for d in pm.iter(KML_NS + 'Data'):
        key = (d.get('name') or '').strip()
        if key and key not in out and len(out) < EXTRA_MAX_COLS:
            out[key] = (d.findtext(KML_NS + 'value') or '').strip()[:EXTRA_MAX_LEN]
    return out


def extract_placemarks(root):
    """回傳 (entries, bad)。

    entries：[{'name', 'lon', 'lat', 'geom'[, 'extra']}]，geom 為「點／面／線」；有額外欄位時才帶 extra。
    bad：[(第幾個地標, 名稱)]，沒有可解析座標的地標（不再默默略過）。
    """
    entries, bad = [], []
    for i, pm in enumerate(root.iter(KML_NS + 'Placemark'), 1):
        name = (pm.findtext(KML_NS + 'name') or '').strip() or f'地點 {i}'
        for tag, geom, path in (
            ('Point', '點', KML_NS + 'coordinates'),
            ('Polygon', '面', f'{KML_NS}outerBoundaryIs/{KML_NS}LinearRing/{KML_NS}coordinates'),
            ('LineString', '線', KML_NS + 'coordinates'),
        ):
            el = pm.find(f'.//{KML_NS}{tag}')
            if el is None:
                continue
            c = el.find(path)
            try:
                pts = parse_coords(c.text if c is not None else '')
                lon, lat = pts[0] if geom == '點' else centroid(pts)
            except (ValueError, IndexError):
                bad.append((i, name))
            else:
                entry = {'name': name, 'lon': lon, 'lat': lat, 'geom': geom}
                extra = extract_extra(pm)
                if extra:
                    entry['extra'] = extra
                entries.append(entry)
            break
    return entries, bad
