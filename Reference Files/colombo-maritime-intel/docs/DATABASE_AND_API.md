# Database and API reference

## Entity relationships

```mermaid
erDiagram
  PORTS ||--o{ PORT_CALLS : hosts
  VESSELS ||--o{ AIS_POSITIONS : transmits
  VESSELS ||--o{ VOYAGES : undertakes
  VESSELS ||--o{ PORT_CALLS : visits
  PORT_CALLS ||--o{ PORT_EVENTS : records
  PORTS ||--o{ BERTHS : contains
  BERTHS ||--o{ PORT_CALLS : serves
  VESSELS ||--o{ PREDICTIONS : receives
  PORT_CALLS ||--o{ PREDICTIONS : predicts
  PORTS ||--o{ PORT_GEOFENCES : defined_by
```

## Identifier strategy

Use the internal `vessels.id` as the database primary key. Keep IMO and MMSI as searchable identifiers, not the relational primary key. IMO should be preferred when present. A vessel may have a missing or invalid IMO, and MMSI may be reassigned or broadcast incorrectly; future schema revisions should add a `vessel_identifiers` history table with validity periods and source confidence.

## Public REST routes

The API is read-only for public visitors. Internal connector workers write to the database directly or use future private ingestion routes protected by service authentication.

### Search

`GET /api/v1/vessels/search?q=EVER+GIVEN&limit=20`

Supports a partial name or exact IMO/MMSI against the local vessel catalogue. When `MARINETRAFFIC_API_KEY` is configured, the backend calls the provider's global search endpoint and caches returned master records in both a 12-hour provider response cache and the local vessel catalogue. Without that key, a name search only finds vessels already known to the database. VesselFinder can provide identifier-based current vessel lookup when its API key is configured.

### Vessel detail

`GET /api/v1/vessels/{imo_or_mmsi}`

Returns master identity and latest stored AIS position.

### Position history

`GET /api/v1/vessels/{imo_or_mmsi}/positions?limit=100`

Returns newest-first historic positions.

### ETA baseline

`GET /api/v1/vessels/{imo_or_mmsi}/eta`

Returns a screening ETA only when position and speed are available. The endpoint reports method and disclaimer.

### Colombo port

- `GET /api/v1/dashboard/summary`
- `GET /api/v1/port/colombo/map`
- `GET /api/v1/port/colombo/arrivals`
- `GET /api/v1/port/colombo/departures`
- `GET /api/v1/port/colombo/berths`

### WebSocket

`WS /ws/v1/vessels`

Sends latest stored vessel positions every 15 seconds. This is a simple starter broadcast; a production implementation should use a shared pub/sub mechanism if the API is horizontally scaled.
