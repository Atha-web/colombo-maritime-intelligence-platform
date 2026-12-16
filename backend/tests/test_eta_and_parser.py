from datetime import datetime, timedelta, timezone

import pytest

from app.eta import predict_eta
from app.geo import PORT_REF, haversine_nm
from app.providers.aisstream import parse_message, parse_time_utc
from app.services.ingest import PositionUpdate, StaticUpdate

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ ETA model
def test_eta_unavailable_when_not_under_way():
    r = predict_eta(7.5, 76.0, 0.2, NOW, [0.1, 0.0], NOW)
    assert not r.available and "not under way" in r.reason


def test_eta_matches_distance_over_speed():
    lat, lon = 7.0, 70.0
    r = predict_eta(lat, lon, 15.0, NOW, [15.0] * 10, NOW)
    assert r.available
    expected_h = haversine_nm(lat, lon, *PORT_REF) * 1.05 / 15.0
    got_h = (r.eta - NOW).total_seconds() / 3600
    assert got_h == pytest.approx(expected_h + 12 * (1 / 10 - 1 / 15), rel=0.01)  # includes approach slow-down
    assert r.lower < r.eta < r.upper
    assert r.to_dict()["label"] == "PLATFORM ESTIMATE"
    assert "not an official ETA" in r.to_dict()["disclaimer"]


def test_eta_uses_position_time_not_now_for_aged_positions():
    aged = NOW - timedelta(hours=3)
    r = predict_eta(7.0, 70.0, 15.0, aged, [15.0] * 6, NOW)
    fresh = predict_eta(7.0, 70.0, 15.0, NOW, [15.0] * 6, NOW)
    assert r.stale and not fresh.stale
    assert r.eta < fresh.eta  # a 3 h old position has 3 h less to go


def test_eta_refuses_old_positions_near_the_port():
    r = predict_eta(7.5, 79.0, 15.0, NOW - timedelta(hours=13), [15.0], NOW)   # ~60 nm out: should be heard from
    assert not r.available and "too old" in r.reason


def test_eta_carries_across_a_coverage_gap_for_far_ships():
    seen = NOW - timedelta(days=3)
    r = predict_eta(-34.8, 19.1, 18.4, seen, [18.4] * 3, NOW)                   # off South Africa, silent for 3 days
    assert r.available and r.confidence == "low" and r.eta >= NOW
    assert abs((r.eta - seen).total_seconds() / 3600 - r.distance_nm / 18.4) < 12  # extrapolated from the last position


def test_eta_gives_up_when_a_far_ship_should_have_arrived_long_ago():
    r = predict_eta(5.0, 90.0, 15.0, NOW - timedelta(days=9), [15.0] * 3, NOW)  # 600 nm = ~2 days; silent 9 days
    assert not r.available and "should have arrived" in r.reason


def test_eta_east_of_island_is_longer_than_straight_line():
    around = predict_eta(8.5, 82.0, 14.0, NOW, [14.0] * 6, NOW)
    straight_h = haversine_nm(8.5, 82.0, *PORT_REF) / 14.0
    assert (around.eta - NOW).total_seconds() / 3600 > straight_h * 1.3


def test_eta_confidence_levels():
    near = predict_eta(7.3, 79.2, 14.0, NOW, [14.0] * 10, NOW)
    far = predict_eta(-29.0, 31.0, 14.0, NOW, [14.0] * 10, NOW)
    assert near.confidence == "high"
    assert far.confidence == "low"
    assert (far.upper - far.lower) > (near.upper - near.lower)


def test_eta_never_in_the_past():
    r = predict_eta(6.96, 79.85, 12.0, NOW - timedelta(hours=1), [12.0] * 5, NOW)
    assert r.eta >= NOW


# ------------------------------------------------------------------ AISstream parser
POSITION = {
    "MessageType": "PositionReport",
    "MetaData": {"MMSI": 636012345, "ShipName": "TEST VESSEL  ", "latitude": 6.9, "longitude": 79.8,
                 "time_utc": "2026-11-19 05:59:58.123456789 +0000 UTC"},
    "Message": {"PositionReport": {"Cog": 90.4, "Latitude": 6.95, "Longitude": 79.85, "NavigationalStatus": 0,
                                   "Sog": 12.3, "TrueHeading": 91, "UserID": 636012345, "Timestamp": 12}},
}


def test_parse_time_utc_uses_metadata_not_the_seconds_field():
    assert parse_time_utc("2026-11-19 05:59:58.123456789 +0000 UTC") == datetime(2026, 11, 19, 5, 59, 58, 123456, tzinfo=timezone.utc)
    assert parse_time_utc("garbage") is None


def test_parse_position_report():
    u = parse_message(POSITION, NOW)
    assert isinstance(u, PositionUpdate)
    assert (u.mmsi, u.lat, u.lon, u.sog, u.heading, u.nav_status) == ("636012345", 6.95, 79.85, 12.3, 91, 0)
    assert u.observed_at.year == 2026 and u.observed_at.second == 58  # not "12 seconds after 1970"
    assert u.name == "TEST VESSEL"


def test_parse_rejects_unavailable_position():
    bad = {**POSITION, "Message": {"PositionReport": {**POSITION["Message"]["PositionReport"], "Latitude": 91, "Longitude": 181}}}
    assert parse_message(bad, NOW) is None
    assert parse_message({"MessageType": "Unknown"}, NOW) is None
    assert parse_message({"MessageType": "PositionReport", "MetaData": {}, "Message": {}}, NOW) is None


def test_parse_ship_static_data():
    msg = {"MessageType": "ShipStaticData", "MetaData": {"MMSI": 636012345, "ShipName": "TEST VESSEL"},
           "Message": {"ShipStaticData": {
               "Name": "TEST VESSEL", "ImoNumber": 9074729, "CallSign": "ABCD1", "Type": 70, "Destination": "COLOMBO",
               "Dimension": {"A": 200, "B": 50, "C": 15, "D": 17}, "MaximumStaticDraught": 11.2,
               "Eta": {"Month": 11, "Day": 21, "Hour": 6, "Minute": 30}, "UserID": 636012345}}}
    u = parse_message(msg, NOW)
    assert isinstance(u, StaticUpdate)
    assert (u.imo, u.ship_type, u.length_m, u.beam_m, u.draught_m) == ("9074729", 70, 250, 32, 11.2)
    assert u.eta == datetime(2026, 11, 21, 6, 30, tzinfo=timezone.utc)


def test_ais_eta_not_available_sentinels_and_year_rollover():
    base = {"MessageType": "ShipStaticData", "MetaData": {"MMSI": 636012345},
            "Message": {"ShipStaticData": {"Type": 70, "Eta": {"Month": 0, "Day": 0, "Hour": 24, "Minute": 60}}}}
    assert parse_message(base, NOW).eta is None
    base["Message"]["ShipStaticData"]["Eta"] = {"Month": 1, "Day": 5, "Hour": 8, "Minute": 0}
    assert parse_message(base, NOW).eta == datetime(2027, 1, 5, 8, 0, tzinfo=timezone.utc)  # next occurrence


def test_parse_class_b_static_report():
    msg = {"MessageType": "StaticDataReport", "MetaData": {"MMSI": 412345678, "ShipName": "B BOAT"},
           "Message": {"StaticDataReport": {"ReportA": {"Name": "B BOAT"}, "ReportB": {"ShipType": 79, "CallSign": "XYZ"}}}}
    u = parse_message(msg, NOW)
    assert isinstance(u, StaticUpdate) and u.ship_type == 79 and u.name == "B BOAT"


def test_stopped_ship_uses_crew_eta_only_when_reachable():
    ok = predict_eta(-2.09, 105.0, 0.0, NOW, [0.0], NOW, reported_eta=NOW + timedelta(days=7))
    assert ok.available and ok.method == "crew-eta-speed-check-v1" and ok.confidence == "low"
    assert ok.eta == NOW + timedelta(days=7) and NOW <= ok.lower <= ok.eta < ok.upper
    for bad in (None, NOW - timedelta(hours=1), NOW + timedelta(hours=10)):  # missing, past, impossibly soon
        assert not predict_eta(-2.09, 105.0, 0.0, NOW, [0.0], NOW, reported_eta=bad).available
