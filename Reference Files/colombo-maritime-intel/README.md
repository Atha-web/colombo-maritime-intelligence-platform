# Colombo Maritime Intelligence — MVP starter

A public-facing vessel discovery and Colombo Port monitoring starter. It combines a FastAPI backend, PostgreSQL/PostGIS, an AISstream WebSocket worker, optional commercial vessel-search/lookup adapters, and a Next.js + Leaflet frontend.

> **Important:** The repository starts in `DEMO_MODE=true`. Its five sample vessels and port calls are synthetic. They are present only to demonstrate the UI and API. They are not live ships, real schedules, or operational port information. The ETA endpoint is a disclosed distance/speed screening baseline, not an ML prediction and not suitable for navigation or dispatch.

## Agreed scope

- Global commercial-vessel discovery/search through a licensed catalogue provider, with Colombo as the principal port of interest. The default AISstream pilot feed is only the configured Colombo-area bounding box; worldwide continuous live AIS coverage requires a separately licensed global data product.
- Search by vessel name, IMO, or MMSI.
- Public access; no user registration is required for vessel search and tracking.
- Hybrid source strategy: regional/free-tier AIS stream for the initial pilot, plus optional commercial search, position and port-call APIs.
- Minimal initial infrastructure: one Docker Compose deployment and a single PostgreSQL/PostGIS database.

## Architecture

```text
MarineTraffic (optional global name search) ─┐
VesselFinder (optional IMO/MMSI, port calls) ──┼──> Provider adapters ──┐
AISstream (Colombo-area WebSocket) ────────────┘                       │
SLPA/terminal schedule CSV (authorized) ──────────────────────────────┤
                                                                      v
                                                         Normalize + validate
                                                                      |
                                                +---------------------+----------------+
                                                |                                      |
                                                v                                      v
                                      PostgreSQL + PostGIS                    ETA baseline / ML
                                                |                                      |
                                                +-------------------+------------------+
                                                                    v
                                                           FastAPI / WebSocket
                                                                    |
                                                           Next.js public website
```

The architecture deliberately avoids Kafka, Kubernetes, TimescaleDB and multiple microservices at the MVP stage. PostgreSQL stores vessel master records, AIS positions, voyages, port calls, operational events and prediction snapshots. A future migration to TimescaleDB or partitioned tables is appropriate once actual message volume is measured.

## Quick start — local development

Requirements: Docker Desktop / Docker Engine with Compose, and a modern browser.

1. Copy environment variables:

   ```bash
   cp .env.example .env
   ```

   On Windows PowerShell:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Start the stack:

   ```bash
   docker compose up --build
   ```

3. Open:
   - Website: http://localhost:3000
   - API documentation: http://localhost:8000/docs
   - Health check: http://localhost:8000/health

The database initialization scripts create the schema and insert clearly marked demo records. The demo insert scripts run only when PostgreSQL initializes a new, empty data volume. Demo records are hidden from public API responses when `DEMO_MODE=false`; before production, remove them explicitly with:

```bash
docker compose exec api python -m app.clean_demo_data
```

To reset the database and rerun the demo seed (this deletes local database data):

```bash
docker compose down -v
docker compose up --build
```

### Public deployment notes

The sample Compose file binds the database, API and Next.js ports to loopback so they are not directly exposed to the internet. Put a TLS reverse proxy in front of the site; `deploy/nginx.conf.example` includes WebSocket proxying and a starter per-IP search rate limit. Replace the sample domain and certificate paths. For public production, change `POSTGRES_PASSWORD` and update `DATABASE_URL` to match it (URL-encode reserved password characters), restrict CORS, configure backups, and verify provider data display/redistribution rights.

### Start the AIS worker

The AIS worker is disabled by default. Add an AISstream key to `.env`, then start the optional profile:

```bash
docker compose --profile ais up --build
```

The default AIS bounding box is limited to the Colombo / Sri Lankan waters pilot. The key is consumed only by the server-side worker; it is never sent to the browser. Configure the subscription area in `AISSTREAM_BBOX_JSON`. Do not expand to huge global areas on a free or limited plan without checking provider limits and intended use.

## Environment variables

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `DEMO_MODE` | Displays warning that starter records are synthetic |
| `AISSTREAM_API_KEY` | Optional server-side AISstream WebSocket key |
| `AISSTREAM_BBOX_JSON` | JSON array of AISstream `[southwest, northeast]` bounding boxes in `[lat, lon]` order |
| `MARINETRAFFIC_API_KEY` | Optional global name / identifier search |
| `VESSELFINDER_API_KEY` | Optional current vessel lookup and port-call API |
| `VESSELFINDER_PORT_LOCODE` | Provider port filter; default `LKCMB`, confirm with the provider account |
| `CORS_ORIGINS` | Browser origins permitted to call the API |
| `NEXT_PUBLIC_API_BASE_URL` | Browser-visible backend URL; never put provider keys here |

Real provider API plans, endpoint entitlements, request limits and display/redistribution rights must be confirmed before public launch. A successful API response is not itself permission to cache, republish, or redistribute the data.

## Included API routes

| Method | Route | Description |
|---|---|---|
| GET | `/health` | API + database health |
| GET | `/api/v1/dashboard/summary` | Colombo port counters |
| GET | `/api/v1/vessels/search?q=` | Search by name, IMO or MMSI in the local catalogue; optional provider-assisted search |
| GET | `/api/v1/vessels/{identifier}` | Vessel profile by IMO or MMSI |
| GET | `/api/v1/vessels/{identifier}/positions` | Stored position history |
| GET | `/api/v1/vessels/{identifier}/eta` | Indicative great-circle ETA baseline |
| GET | `/api/v1/port/colombo/map` | Latest stored positions |
| GET | `/api/v1/port/colombo/arrivals` | Expected / actual port calls |
| GET | `/api/v1/port/colombo/departures` | Predicted / actual departures |
| GET | `/api/v1/port/colombo/berths` | Berth occupancy, when authorized data is available |
| GET | `/api/v1/data-sources` | Provider health and ingestion counters |
| WS | `/ws/v1/vessels` | Read-only position broadcast from stored latest positions |

## Provider integration plan

### 1. AISstream — initial live feed

`backend/app/worker.py` is a server-side WebSocket consumer for `wss://stream.aisstream.io/v0/stream`. It subscribes to `PositionReport`, `StandardClassBPositionReport` and `ExtendedClassBPositionReport`, validates coordinates, stores messages and reconnects with exponential backoff.

The default area is deliberately Colombo-focused. AISstream requires bounding boxes; its published documentation says it has no SLA or durable replay and documents connection, message-buffer and subscription limits. This makes it appropriate for a low-cost pilot, not a sole source of truth or a guarantee of global coverage. The worker therefore persists each accepted position as it arrives.

The worker also subscribes to the `ShipStaticData` message and applies an initial AIS type-range classification, exposing only records classified as commercial in the public map/search APIs. Validate the returned static-data field names and AIS type mappings against live feed samples before production; unknown vessel types remain hidden from the commercial-vessel view until classified.

### 2. MarineTraffic — optional global name search

`backend/app/providers.py` has an adapter for the documented `shipsearch/{api_key}` endpoint using `shipname`, `imo` or `mmsi` query parameters and `protocol=json`. This fills the principal gap in a stream-only architecture: finding vessels by name that are not already in the local AIS database.

The API contract specifies a per-key call allowance and a maximum technical request rate. A 12-hour PostgreSQL provider-search cache is implemented to avoid repeated paid lookups for the same normalized query. Before an unrestricted public launch, also configure rate limiting at the CDN / reverse proxy and set a provider-side daily credit budget; the local cache alone cannot stop high-volume queries with unique terms. MarineTraffic offers separate AIS, real-time events, historical events and predictive-event API categories; select only those actually needed in the quote/contract.

### 3. VesselFinder — optional live lookup and port calls

`VesselFinderClient` uses:

- `/vessels` for current AIS information by IMO and/or MMSI, optionally including Voyage and Master data.
- `/portcalls` for port arrival/departure events using a port UN/LOCODE or vessel identifiers.

This is a credit-based provider. The `/portcalls` query is particularly useful for Colombo but should be called on a scheduled interval and deduplicated by provider event ID / event timestamp, rather than called on every browser request. Verify the Colombo code supported by your particular provider product and contract. The database uses `LKCMB` as Colombo's UN/LOCODE; SLPA's own location page should also be checked with SLPA before relying on a port-code mapping.

### 4. SLPA and terminal operators — operational ground truth

The SLPA website publishes a Berthing Programme and links to terminal-level schedules. This is useful as a reference but no public, documented API for unrestricted live berth-allocation data was confirmed during this design. Do not assume that public web pages imply permission to scrape or redistribute the data.

For the MVP, the project includes a permissioned CSV schedule importer:

```bash
# Demo-only example. For real schedules, mount/copy the authorized CSV into the container.
docker compose exec api python -m app.import_slpa_schedule /app/scripts/sample_slpa_schedule.csv --source "DEMO ONLY"
```

For VesselFinder port-call events, run the scheduled importer at an interval allowed by the paid plan:

```bash
docker compose exec api python -m app.sync_vesselfinder_portcalls --interval-minutes 1440
```


Use the sample CSV only to test the importer; it is labelled as demo. The production importer expects these columns:

`vessel_name, imo, mmsi, eta, terminal, berth, source_reference`

Timestamps must be ISO-8601 with an explicit timezone offset, preferably `+05:30` for SLPA local times. Obtain actual alongside / all-fast, last-line and departure events through an SLPA or terminal-authorized feed or a documented data-sharing agreement.

### 5. Weather and ocean conditions

Weather is not required for the first MVP. Add a marine-weather provider after checking commercial-use terms. Open-Meteo's free API is expressly limited to non-commercial use; an advertised public website that is commercial, ad-supported or used to promote a commercial service should use a commercial licence or a differently licensed source. Weather forecasts are contextual features, not a substitute for actual port restrictions or nautical instructions.

## Database schema

The SQL schema is in `backend/sql/001_init.sql` and includes:

| Table | Role |
|---|---|
| `ports` | Port reference data and point coordinates |
| `vessels` | Vessel master and identifier mapping (IMO / MMSI) |
| `ais_positions` | Append-only historical AIS position observations with PostGIS geography point |
| `voyages` | Last port, destination and voyage schedule attributes |
| `provider_search_cache` | 12-hour normalized cache for provider-backed public searches |
| `berths` | Berth / terminal reference information |
| `port_calls` | ETA, arrival, anchorage, berth and departure timestamps |
| `port_events` | Event-sourced arrival / berthing / departure records with source provenance |
| `predictions` | Model output snapshots, time intervals and model version |
| `weather_observations` | Optional weather / sea-state features |
| `data_sources` | Connector status, last success and ingestion counters |
| `port_geofences` | Port and approach polygons; approximate polygons are explicitly identified |

### Important data modelling rules

- IMO is the preferred stable vessel key; MMSI is an AIS identity that can change or be incorrectly broadcast, so preserve identifier history when expanding the system.
- Keep provider/source, received timestamp and original event timestamp for every data observation.
- Do not overwrite a provider ETA with a model ETA. Keep `eta_reported` and `eta_predicted` separately.
- Do not treat `AIS destination = Colombo` as proof of a confirmed port call.
- Do not treat crossing a large radius around Colombo as proof of anchorage or berth entry.
- Confirmed berth allocation and all-fast / last-line times should come from an authorized port or terminal operational source.
- Retain raw payloads only to the extent permitted by the provider's retention and redistribution terms.

## Prediction design

### Current MVP

`/api/v1/vessels/{identifier}/eta` calculates a transparent baseline using great-circle distance to SLPA's published Colombo reference coordinates and current SOG. It applies a simple 1.15 route-distance allowance. This is a screening indicator only; it is not a trained model, sea-route solution, or operational ETA.

### Production ML stages

1. Collect AIS tracks and verified actual port events for complete voyages.
2. Match each voyage's AIS positions to a confirmed Colombo port call.
3. Derive route-aware distance, rolling speed, course changes, vessel class, draft, weather and congestion features.
4. Train an ETA model (XGBoost starter in `backend/ml/train_eta_model.py`) using grouped splits by `voyage_id` to avoid leakage.
5. Evaluate MAE / RMSE by vessel type, route and forecast horizon; compare to a simple speed-distance baseline.
6. Add prediction intervals using quantile regression or conformal calibration, and monitor drift.
7. Train anchorage wait, berth-time and departure models only after actual anchorage, all-fast, last-line and departure event history is available.

A berth model is not realistically trainable from AIS positions alone. It needs berth compatibility, assignment, port congestion and historical terminal event information.

## Security and production checklist

- Keep all provider keys in a secret manager / server-side environment variables; never in `NEXT_PUBLIC_*` values.
- Add edge/CDN rate limiting for public search, especially to protect paid provider credits (the API includes a 12-hour cache for repeated terms, but not a distributed rate limiter).
- Add request size limits, caching, logging, alerting, and abuse prevention at the reverse proxy.
- Use HTTPS, a strong database password, private database networking, automatic backups, restore tests and retention policies.
- Restrict CORS to the production website domain.
- Confirm commercial-use, caching, attribution and public redistribution rights for every feed.
- Replace the default demo database password before any server deployment.
- Replace the demo seeds with real data only after provider/port permissions are in place.
- Keep the public site clearly labelled as informational and not a navigation aid.

## Known starter limitations / next implementation tasks

1. Validate AIS static-data field names and AIS vessel-type mappings against real feed samples; the worker includes an initial static-data parser and classification filter.
2. Test and tune the scheduled VesselFinder PortCalls sync job against the exact commercial account payload and Colombo port-code mapping.
3. Add an SLPA / terminal-authorized schedule connector; currently a permissioned CSV importer is supplied.
4. Add Colombo port/anchorage geofences using surveyed or authorized geometry; do not treat a rough radius as an operational boundary.
5. Add model training data QA, prediction intervals, backtesting and model registry before showing ML predictions. The included ETA is only a distance/speed baseline.
6. Add CDN / reverse-proxy request throttling and provider credit budgets before enabling unrestricted paid global search. Repeated search terms are cached for 12 hours.
7. Add integration tests against a real PostGIS test database and provider fixtures; the starter is a development baseline, not a production-certified release.
8. A global vessel profile can be searched through the commercial catalogue and resolved by IMO/MMSI, but the included continuous AISstream worker does not stream the entire world.

## Attribution / not for navigation

The map uses OpenStreetMap tiles and includes visible attribution. The default OpenStreetMap tile service has a usage policy, no SLA and restrictions on bulk tile download; a production site with significant traffic should select an appropriate tile provider or host tiles instead of relying on the community tile server. AIS and schedules are informational only.
