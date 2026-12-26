"""KML 座標檢查：純函式，不依賴 Flask，方便單獨測試。"""
import xml.etree.ElementTree as ET

KML_NS = '{http://www.opengis.net/kml/2.2}'
# 台灣含離島的粗略邊界框
LON_RANGE = (118.0, 123.0)
LAT_RANGE = (21.5, 26.5)


def _in_taiwan(lon, lat):
    return LON_RANGE[0] <= lon <= LON_RANGE[1] and LAT_RANGE[0] <= lat <= LAT_RANGE[1]


def check_coord(lon, lat):
    """檢查單一座標；正常回傳 None，否則回傳原因字串。"""
    if _in_taiwan(lon, lat):
        return None
    if _in_taiwan(lat, lon):
        return '經緯度疑似顛倒'
    return '座標超出台灣範圍'


def check_points(points):
    """points: [(名稱, lon, lat)]；回傳 [{'name', 'reason'}]。"""
    warnings, seen = [], {}
    for name, lon, lat in points:
        reason = check_coord(lon, lat)
        if reason:
            warnings.append({'name': name, 'reason': reason})
        key = (round(lon, 6), round(lat, 6))
        if key in seen:
            warnings.append({'name': name, 'reason': f'座標與「{seen[key]}」重複'})
        else:
            seen[key] = name
    return warnings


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


def extract_placemarks(root):
    """回傳 (entries, bad)。

    entries：[{'name', 'lon', 'lat', 'geom'}]，geom 為「點／面／線」。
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
                entries.append({'name': name, 'lon': lon, 'lat': lat, 'geom': geom})
            break
    return entries, bad


def extract_points(root):
    """從 KML 根節點取出地點 [(名稱, lon, lat)]；面與線以中心點代表，無法解析的略過（見 kml_warnings）。"""
    entries, _ = extract_placemarks(root)
    return [(e['name'], e['lon'], e['lat']) for e in entries]


def kml_warnings(path):
    """解析 KML 檔並回傳座標警示清單；解析失敗回傳空清單（交給 worker 處理）。"""
    try:
        entries, bad = extract_placemarks(ET.parse(path).getroot())
    except ET.ParseError:
        return []
    warnings = [{'name': name, 'reason': f'第 {i} 個地標「{name}」無法解析座標'} for i, name in bad]
    return warnings + check_points([(e['name'], e['lon'], e['lat']) for e in entries])
