import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(__file__))
from geom_utils import centroid, extract_placemarks

NS = 'xmlns="http://www.opengis.net/kml/2.2"'


def _root(body):
    return ET.fromstring(f'<kml {NS}><Document>{body}</Document></kml>')


def test_point_polygon_line():
    root = _root(
        '<Placemark><name>P</name><Point><coordinates>121.5,25.0,0</coordinates></Point></Placemark>'
        '<Placemark><name>A</name><Polygon><outerBoundaryIs><LinearRing><coordinates>'
        '121,24 122,24 122,25 121,25 121,24</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>'
        '<Placemark><name>L</name><LineString><coordinates>120,23 122,23</coordinates></LineString></Placemark>')
    entries, bad = extract_placemarks(root)
    assert bad == []
    assert [e['geom'] for e in entries] == ['點', '面', '線']
    assert (entries[1]['lon'], entries[1]['lat']) == (121.5, 24.5)
    assert (entries[2]['lon'], entries[2]['lat']) == (121.0, 23.0)


def test_bad_coords_reported():
    root = _root('<Placemark><name>壞</name><Point><coordinates>abc</coordinates></Point></Placemark>')
    entries, bad = extract_placemarks(root)
    assert entries == [] and bad == [(1, '壞')]


def test_degenerate_polygon_falls_back_to_mean():
    assert centroid([(121, 24), (122, 24), (123, 24)]) == (122.0, 24.0)


if __name__ == '__main__':
    for k, v in list(globals().items()):
        if k.startswith('test_'):
            v()
    print('ok')
