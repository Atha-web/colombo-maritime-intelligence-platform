import pytest

from app.classify import (classify_ship_type, is_valid_imo, is_valid_mmsi, normalize_name, parse_colombo_destination)
from app.geo import (HARBOUR_POLYGON, PORT_REF, haversine_nm, point_in_polygon, route_distance_nm, waypoints_to_port,
                     zone_of, destination_point, bearing_deg)


def test_haversine_known_distance():
    # Colombo -> Singapore is roughly 1,470 nautical miles.
    assert 1450 < haversine_nm(*PORT_REF, 1.29, 103.85) < 1500
    assert haversine_nm(*PORT_REF, *PORT_REF) == pytest.approx(0, abs=1e-6)


def test_destination_point_roundtrip():
    lat, lon = destination_point(6.0, 80.0, 90.0, 60.0)
    assert haversine_nm(6.0, 80.0, lat, lon) == pytest.approx(60.0, abs=0.1)
    assert bearing_deg(6.0, 80.0, lat, lon) == pytest.approx(90.0, abs=0.5)


def test_point_in_polygon():
    assert point_in_polygon(6.95, 79.845, HARBOUR_POLYGON)
    assert not point_in_polygon(6.95, 79.90, HARBOUR_POLYGON)


@pytest.mark.parametrize("lat,lon,zone", [
    (6.95, 79.845, "harbour"), (6.95, 79.78, "anchorage"),
    (6.950, 79.830, "harbour"), (6.960, 79.829, "harbour"), (6.950, 79.823, "harbour"),  # South Harbour
    (6.950, 79.815, "anchorage"),  # just outside its breakwater
    (6.990, 79.828, "anchorage"),  # north-west of the port
    (6.9712, 79.840, "approach"),  # open water north of the breakwater
    (7.20, 79.90, "approach"), (5.0, 85.0, "outside")])
def test_zone_of(lat, lon, zone):
    assert zone_of(lat, lon) == zone


def test_east_coast_traffic_routes_around_the_south_of_the_island():
    # A vessel off Trincomalee cannot sail straight across Sri Lanka.
    assert waypoints_to_port(8.5, 82.0)
    straight = haversine_nm(8.5, 82.0, *PORT_REF)
    assert route_distance_nm(8.5, 82.0) > straight * 1.3
    assert waypoints_to_port(7.0, 70.0) == []


def test_route_distance_includes_allowance():
    assert route_distance_nm(7.0, 70.0) == pytest.approx(haversine_nm(7.0, 70.0, *PORT_REF) * 1.05, rel=1e-6)


@pytest.mark.parametrize("code,category,commercial", [
    (70, "cargo", True), (79, "cargo", True), (80, "tanker", True), (60, "passenger", True), (99, "other", True),
    (37, "unknown", False),  # pleasure craft
    (36, "unknown", False),  # sailing vessel
    (35, "unknown", False),  # military: the starter project wrongly treated 35-37 as commercial
    (30, "unknown", False), (52, "unknown", False), (None, "unknown", False)])
def test_ship_type_classification(code, category, commercial):
    assert classify_ship_type(code) == (category, commercial)


def test_imo_checksum():
    assert is_valid_imo("9074729")
    assert not is_valid_imo("9074720")
    assert not is_valid_imo("907472")
    assert not is_valid_imo("abcdefg")


def test_mmsi_format():
    assert is_valid_mmsi("636012345")
    assert not is_valid_mmsi("12345")
    assert not is_valid_mmsi("100000000")  # leading digit 1 is not a ship station
    assert not is_valid_mmsi("63601234x")


def test_normalize_name():
    assert normalize_name("  ever   given@@ ") == "EVER GIVEN"
    assert normalize_name(None) == ""


@pytest.mark.parametrize("text,bound", [
    ("COLOMBO", True), ("colombo sri lanka", True), ("LKCMB", True), ("LK CMB", True), ("SINGAPORE>COLOMBO", True),
    ("SG SIN-LK CMB", True), ("SINGAPORE TO COLOMBO", True),
    ("COLOMBO>SINGAPORE", False),  # departing Colombo, not bound for it
    ("COLON", False), ("SINGAPORE", False), ("", False), (None, False)])
def test_colombo_destination_detection(text, bound):
    is_bound, basis = parse_colombo_destination(text)
    assert is_bound is bound
    assert (basis is not None) is bound
    if bound:
        assert "unverified" in basis


import pytest  # noqa: E402

from app.classify import parse_srilanka_destination  # noqa: E402


@pytest.mark.parametrize("text,port", [
    ("NLRTM>LKCMB", "Colombo"), ("LK CMB", "Colombo"), ("LKGAL", "Galle"), ("GALLE FOR ORDERS", "Galle"),
    ("SINGAPORE>HAMBANTOTA", "Hambantota"), ("LKHBA", "Hambantota"), ("SRI LANKA", "Sri Lanka"),
    ("LKCMB > GHTEM", None), ("ALKMAAR", None), ("COLUMBIA RIVER", None), ("GALLEON", None), (None, None),
])
def test_parse_srilanka_destination(text, port):
    assert parse_srilanka_destination(text) == port
