-- Convenience view: latest known AIS position for every vessel.
CREATE OR REPLACE VIEW vessel_latest_positions AS
SELECT DISTINCT ON (p.vessel_id)
    p.vessel_id, p.mmsi, p.latitude, p.longitude, p.position,
    p.speed_knots, p.course_deg, p.heading_deg, p.navigation_status,
    p.destination, p.reported_eta, p.observed_at, p.source
FROM ais_positions p
ORDER BY p.vessel_id, p.observed_at DESC;
