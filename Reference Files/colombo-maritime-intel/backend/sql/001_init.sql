CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS ports (
    id BIGSERIAL PRIMARY KEY,
    unlocode VARCHAR(8) UNIQUE NOT NULL,
    name VARCHAR(160) NOT NULL,
    country VARCHAR(100) NOT NULL,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    location GEOGRAPHY(POINT, 4326),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS vessels (
    id BIGSERIAL PRIMARY KEY,
    imo VARCHAR(7),
    mmsi VARCHAR(9),
    name VARCHAR(160) NOT NULL,
    callsign VARCHAR(32),
    vessel_type VARCHAR(80),
    ais_ship_type SMALLINT,
    flag VARCHAR(8),
    length_m NUMERIC(8,2),
    beam_m NUMERIC(8,2),
    max_draught_m NUMERIC(8,2),
    gross_tonnage INTEGER,
    deadweight_tonnes INTEGER,
    is_commercial BOOLEAN NOT NULL DEFAULT TRUE,
    is_demo BOOLEAN NOT NULL DEFAULT FALSE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ,
    last_position_at TIMESTAMPTZ,
    source VARCHAR(80),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_vessels_name_lower ON vessels (LOWER(name));
CREATE INDEX IF NOT EXISTS idx_vessels_imo ON vessels (imo);
CREATE INDEX IF NOT EXISTS idx_vessels_mmsi ON vessels (mmsi);

CREATE TABLE IF NOT EXISTS ais_positions (
    id BIGSERIAL PRIMARY KEY,
    vessel_id BIGINT NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    mmsi VARCHAR(9),
    latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    position GEOGRAPHY(POINT, 4326),
    speed_knots NUMERIC(6,2),
    course_deg NUMERIC(6,2),
    heading_deg SMALLINT,
    navigation_status SMALLINT,
    draught_m NUMERIC(6,2),
    destination VARCHAR(160),
    reported_eta VARCHAR(32),
    observed_at TIMESTAMPTZ NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source VARCHAR(80) NOT NULL,
    raw_message JSONB,
    CONSTRAINT uq_ais_position_source UNIQUE (mmsi, observed_at, source)
);
CREATE INDEX IF NOT EXISTS idx_ais_positions_vessel_time ON ais_positions (vessel_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_ais_positions_position ON ais_positions USING GIST (position);
CREATE INDEX IF NOT EXISTS idx_ais_positions_observed_at ON ais_positions (observed_at DESC);

CREATE TABLE IF NOT EXISTS voyages (
    id BIGSERIAL PRIMARY KEY,
    vessel_id BIGINT NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    origin_port VARCHAR(160),
    origin_unlocode VARCHAR(8),
    destination_port VARCHAR(160),
    destination_unlocode VARCHAR(8),
    departure_at TIMESTAMPTZ,
    reported_eta TIMESTAMPTZ,
    source VARCHAR(80),
    source_updated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_voyages_vessel ON voyages (vessel_id, source_updated_at DESC);

CREATE TABLE IF NOT EXISTS berths (
    id BIGSERIAL PRIMARY KEY,
    port_id BIGINT NOT NULL REFERENCES ports(id),
    terminal_name VARCHAR(120),
    berth_code VARCHAR(60) NOT NULL,
    berth_name VARCHAR(160),
    length_m NUMERIC(8,2),
    max_draught_m NUMERIC(8,2),
    location GEOGRAPHY(POINT, 4326),
    data_source VARCHAR(80),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (port_id, berth_code)
);

CREATE TABLE IF NOT EXISTS port_calls (
    id BIGSERIAL PRIMARY KEY,
    vessel_id BIGINT NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    port_id BIGINT NOT NULL REFERENCES ports(id),
    terminal_name VARCHAR(120),
    berth_id BIGINT REFERENCES berths(id),
    eta_reported TIMESTAMPTZ,
    eta_predicted TIMESTAMPTZ,
    arrival_actual TIMESTAMPTZ,
    anchorage_entry_actual TIMESTAMPTZ,
    berth_time_predicted TIMESTAMPTZ,
    berth_time_actual TIMESTAMPTZ,
    departure_predicted TIMESTAMPTZ,
    departure_actual TIMESTAMPTZ,
    status VARCHAR(40) NOT NULL DEFAULT 'expected',
    source VARCHAR(80),
    source_reference VARCHAR(160),
    confidence NUMERIC(5,4),
    is_demo BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_port_calls_port_eta ON port_calls (port_id, eta_predicted, eta_reported);
CREATE INDEX IF NOT EXISTS idx_port_calls_vessel ON port_calls (vessel_id, created_at DESC);

CREATE TABLE IF NOT EXISTS port_events (
    id BIGSERIAL PRIMARY KEY,
    port_call_id BIGINT REFERENCES port_calls(id) ON DELETE CASCADE,
    vessel_id BIGINT NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    port_id BIGINT NOT NULL REFERENCES ports(id),
    event_type VARCHAR(48) NOT NULL,
    event_at TIMESTAMPTZ NOT NULL,
    event_source VARCHAR(80) NOT NULL,
    source_reference VARCHAR(160),
    confidence NUMERIC(5,4),
    raw_event JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_port_events_vessel_time ON port_events (vessel_id, event_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_port_event_source_event ON port_events (vessel_id, event_type, event_at, event_source);

CREATE TABLE IF NOT EXISTS predictions (
    id BIGSERIAL PRIMARY KEY,
    vessel_id BIGINT NOT NULL REFERENCES vessels(id) ON DELETE CASCADE,
    port_call_id BIGINT REFERENCES port_calls(id) ON DELETE SET NULL,
    prediction_type VARCHAR(40) NOT NULL,
    predicted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    predicted_event_at TIMESTAMPTZ,
    lower_bound_at TIMESTAMPTZ,
    upper_bound_at TIMESTAMPTZ,
    model_name VARCHAR(100) NOT NULL,
    model_version VARCHAR(60),
    confidence NUMERIC(5,4),
    input_snapshot JSONB,
    method VARCHAR(100),
    is_demo BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_predictions_vessel_type_time ON predictions (vessel_id, prediction_type, predicted_at DESC);

CREATE TABLE IF NOT EXISTS weather_observations (
    id BIGSERIAL PRIMARY KEY,
    observed_at TIMESTAMPTZ NOT NULL,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL,
    wind_speed_ms NUMERIC(7,2),
    wind_direction_deg NUMERIC(6,2),
    wave_height_m NUMERIC(7,2),
    sea_surface_temp_c NUMERIC(6,2),
    provider VARCHAR(80) NOT NULL,
    raw_data JSONB
);

CREATE TABLE IF NOT EXISTS provider_search_cache (
    provider VARCHAR(80) NOT NULL,
    normalized_query VARCHAR(120) NOT NULL,
    payload JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (provider, normalized_query)
);
CREATE INDEX IF NOT EXISTS idx_provider_search_cache_expiry ON provider_search_cache (expires_at);

CREATE TABLE IF NOT EXISTS data_sources (
    id BIGSERIAL PRIMARY KEY,
    source_name VARCHAR(100) UNIQUE NOT NULL,
    source_type VARCHAR(40) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'not_configured',
    last_success_at TIMESTAMPTZ,
    last_error_at TIMESTAMPTZ,
    last_error TEXT,
    last_record_at TIMESTAMPTZ,
    records_received BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS port_geofences (
    id BIGSERIAL PRIMARY KEY,
    port_id BIGINT NOT NULL REFERENCES ports(id),
    name VARCHAR(120) NOT NULL,
    fence_type VARCHAR(40) NOT NULL,
    area GEOMETRY(POLYGON, 4326) NOT NULL,
    is_approximate BOOLEAN NOT NULL DEFAULT TRUE,
    source VARCHAR(80),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_port_geofences_area ON port_geofences USING GIST (area);

INSERT INTO ports (unlocode, name, country, latitude, longitude, location)
VALUES ('LKCMB', 'Colombo', 'Sri Lanka', 6.9514, 79.8478,
        ST_SetSRID(ST_MakePoint(79.8478, 6.9514), 4326)::geography)
ON CONFLICT (unlocode) DO NOTHING;

INSERT INTO data_sources (source_name, source_type, status)
VALUES
 ('AISstream', 'ais_stream', 'not_configured'),
 ('VesselFinder', 'commercial_ais_api', 'not_configured'),
 ('MarineTraffic', 'commercial_vessel_search', 'not_configured'),
 ('SLPA', 'port_schedule', 'manual_or_authorized_feed')
ON CONFLICT (source_name) DO NOTHING;

-- Clearly synthetic records so the UI can be tested before provider credentials are purchased.
INSERT INTO vessels (imo, mmsi, name, callsign, vessel_type, ais_ship_type, flag, is_commercial, is_demo, source, last_seen_at, last_position_at)
VALUES
 ('9000001', '700000001', 'DEMO CONTAINER ONE', 'DCO1', 'Container ship', 70, 'XX', TRUE, TRUE, 'Demo seed', NOW(), NOW()),
 ('9000002', '700000002', 'DEMO BULK TWO', 'DBT2', 'Bulk carrier', 80, 'XX', TRUE, TRUE, 'Demo seed', NOW(), NOW()),
 ('9000003', '700000003', 'DEMO TANKER THREE', 'DTT3', 'Oil tanker', 80, 'XX', TRUE, TRUE, 'Demo seed', NOW(), NOW()),
 ('9000004', '700000004', 'DEMO CARGO FOUR', 'DCF4', 'General cargo', 70, 'XX', TRUE, TRUE, 'Demo seed', NOW(), NOW()),
 ('9000005', '700000005', 'DEMO GAS FIVE', 'DGF5', 'Gas carrier', 80, 'XX', TRUE, TRUE, 'Demo seed', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO ais_positions (vessel_id, mmsi, latitude, longitude, position, speed_knots, course_deg, heading_deg, navigation_status, destination, observed_at, source, raw_message)
SELECT v.id, v.mmsi,
       sample.lat, sample.lon,
       ST_SetSRID(ST_MakePoint(sample.lon, sample.lat), 4326)::geography,
       sample.speed, sample.course, sample.course::int, 0, 'COLOMBO', NOW() - sample.minutes_ago * INTERVAL '1 minute',
       'Demo seed', jsonb_build_object('demo', true)
FROM (VALUES
 ('DEMO CONTAINER ONE', 7.25::float, 80.45::float, 14.2::numeric, 95.0::numeric, 8),
 ('DEMO BULK TWO', 4.90::float, 77.20::float, 12.8::numeric, 75.0::numeric, 5),
 ('DEMO TANKER THREE', 8.80::float, 82.30::float, 11.1::numeric, 250.0::numeric, 12),
 ('DEMO CARGO FOUR', 6.50::float, 82.00::float, 0.4::numeric, 0.0::numeric, 18),
 ('DEMO GAS FIVE', 10.80::float, 79.10::float, 13.6::numeric, 180.0::numeric, 2)
) AS sample(name, lat, lon, speed, course, minutes_ago)
JOIN vessels v ON v.name = sample.name
WHERE NOT EXISTS (SELECT 1 FROM ais_positions p WHERE p.vessel_id = v.id AND p.source = 'Demo seed');

INSERT INTO port_calls (vessel_id, port_id, eta_reported, eta_predicted, status, source, is_demo)
SELECT v.id, p.id, NOW() + sample.hours * INTERVAL '1 hour', NOW() + (sample.hours + sample.delta) * INTERVAL '1 hour', 'expected', 'Demo seed', TRUE
FROM (VALUES
 ('DEMO CONTAINER ONE', 5::int, 0::int),
 ('DEMO BULK TWO', 17::int, 2::int),
 ('DEMO TANKER THREE', 27::int, -1::int),
 ('DEMO GAS FIVE', 41::int, 3::int)
) AS sample(name, hours, delta)
JOIN vessels v ON v.name = sample.name
JOIN ports p ON p.unlocode = 'LKCMB'
WHERE NOT EXISTS (SELECT 1 FROM port_calls pc WHERE pc.vessel_id = v.id AND pc.is_demo = TRUE);
