import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(__file__))
from extra_utils import safe_cell, extra_columns
from geom_utils import extract_placemarks


def test_safe_cell():
    assert safe_cell('=1+1') == "'=1+1"
    assert safe_cell('@SUM') == "'@SUM"
    assert safe_cell('廠區A') == '廠區A'
    assert safe_cell(None) == ''


def test_extra_columns_order_and_reserved():
    rs = [{'extra': {'分類': 'a', '淹水風險': 'x'}}, {}, {'extra': {'負責人': 'b', '分類': 'c'}}]
    assert extra_columns(rs, {'淹水風險'}) == [('分類', '分類'), ('淹水風險', '淹水風險（自訂）'), ('負責人', '負責人')]


def test_extract_extra_from_kml():
    kml = ('<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><name>A</name>'
           '<ExtendedData><Data name="分類"><value>廠區</value></Data></ExtendedData>'
           '<Point><coordinates>121.5,25,0</coordinates></Point></Placemark>'
           '<Placemark><name>B</name><Point><coordinates>121.6,25,0</coordinates></Point></Placemark></kml>')
    entries, _ = extract_placemarks(ET.fromstring(kml))
    assert entries[0]['extra'] == {'分類': '廠區'}
    assert 'extra' not in entries[1]
