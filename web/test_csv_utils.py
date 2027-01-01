import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(__file__))
from csv_utils import csv_to_points, points_to_kml, parse_csv_extras, attach_extras
from kml_utils import extract_points


def test_basic_and_alias():
    raw = 'Name,LAT,Lon\nA,25.0,121.5\nB,23.5,120.9\n'.encode()
    assert csv_to_points(raw) == [('A', 121.5, 25.0), ('B', 120.9, 23.5)]


def test_bom_and_chinese_header():
    raw = '﻿名稱,緯度,經度\n台北,25.0,121.5\n'.encode('utf-8')
    assert csv_to_points(raw) == [('台北', 121.5, 25.0)]


def test_big5():
    raw = '名稱,緯度,經度\n高雄,22.6,120.3\n'.encode('big5')
    assert csv_to_points(raw)[0][0] == '高雄'


def test_missing_column():
    try:
        csv_to_points(b'name,lat\nA,25\n')
    except ValueError as e:
        assert '經度' in str(e)
    else:
        raise AssertionError


def test_bad_number():
    try:
        csv_to_points(b'name,lat,lng\nA,x,121\n')
    except ValueError as e:
        assert '第 2 列' in str(e)
    else:
        raise AssertionError


def test_kml_escape_roundtrip():
    kml = points_to_kml([('A&B <1>', 121.5, 25.0)])
    pts = extract_points(ET.fromstring(kml))
    assert pts == [('A&B <1>', 121.5, 25.0)]


def test_extras_kept_truncated_and_roundtrip():
    raw = ('名稱,緯度,經度,分類,負責人\nA,25,121.5,廠區,' + 'x' * 150 + '\nA,24,121,門市,小明\n').encode()
    points, pending, extras = parse_csv_extras(raw)
    assert list(extras) == ['A'] and len(extras['A'][0]['負責人']) == 100
    attached = attach_extras(points, extras)
    assert [e['分類'] for e in attached] == ['廠區', '門市']
    kml = points_to_kml(points, attached)
    assert ET.fromstring(kml).find('.//{http://www.opengis.net/kml/2.2}value').text == '廠區'
    assert extract_points(ET.fromstring(kml)) == [('A', 121.5, 25.0), ('A', 121.0, 24.0)]


def test_extras_limit_and_none():
    raw = '名稱,緯度,經度,a,b,c,d,e,f\nA,25,121,1,2,3,4,5,6\n'.encode()
    _, _, extras = parse_csv_extras(raw)
    assert list(extras['A'][0]) == ['a', 'b', 'c', 'd', 'e']
    assert parse_csv_extras(b'name,lat,lng\nA,25,121\n')[2] == {}
    assert '<ExtendedData>' not in points_to_kml([('A', 121.0, 25.0)])


def test_extras_escape_in_kml():
    kml = points_to_kml([('A', 121.0, 25.0)], [{'a"b': '<x>&'}])
    el = ET.fromstring(kml).find('.//{http://www.opengis.net/kml/2.2}Data')
    assert el.get('name') == 'a"b' and el[0].text == '<x>&'


if __name__ == '__main__':
    for k, v in list(globals().items()):
        if k.startswith('test_'):
            v()
    print('ok')
