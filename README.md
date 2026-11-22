# Colombo Maritime Intelligence

A public website that tracks commercial vessels heading to, waiting at, berthed in, and leaving the **Port of Colombo**,
with predicted arrival, berthing and departure times. Anyone can use it; no login is needed. Search a ship by **name, IMO or
MMSI**, see where it is, and follow its Colombo port call.

Built from the PRD and starter project in `Reference Files/` (left untouched).

> **Read this first: what is real and what is not**
>
> * There is **no demo or synthetic data** in this project. With no data feed configured the site shows no vessels and says so.
> * **Live ships need a free [aisstream.io](https://aisstream.io) API key.** Create one there, put it in `backend/.env` as
>   `AISSTREAM_API_KEY=...`, and restart. The feed covers only the configured area (default: Arabian Sea and Bay of Bengal
>   approaches), so a ship can be found only after the feed has seen it. Worldwide search needs a licensed vessel catalogue.
> * **Official berth and terminal data is not included.** Anchorage, berthing and departure are *inferred from AIS* using
>   approximate geofences, and berthing/departure predictions use generic average durations until enough Colombo history is
>   recorded. Both are labelled as such. An authorised SLPA/terminal CSV can be imported (see below).
> * The **learned ETA model starts untrained** because it needs real completed voyages. Until then the distance/speed
>   baseline is used (see "How the predictions work").
> * Informational only. Not for navigation or dispatch.

## Run it

Requirements: Python 3.12+ and Node 22+ (Docker is optional).

```bash
# 1. API (SQLite, no database server needed)
cd backend
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
# copy .env.example to .env and set AISSTREAM_API_KEY, then:
uvicorn app.main:app --port 8000                          # API docs: http://localhost:8000/docs

# 2. Website
cd ../web
npm install
npm run dev                                               # http://localhost:3000
```

Docker (PostgreSQL + API + worker + web): copy `.env.example` to `.env`, set `POSTGRES_PASSWORD`, then `docker compose up --build`.
Put `deploy/nginx.conf` (TLS, WebSocket proxying, per-IP limits) in front for a public deployment.
The Docker files were written to follow the same configuration as the tested local setup but were **not run** in this build.

Tests: `cd backend && pytest` (88 tests) and `cd web && npm test && npm run typecheck`.

## What it does

| Need | Where |
|---|---|
| Search by name / IMO / MMSI (all words of a name must match; IMO and MMSI validated) | `GET /api/v1/search`, search box |
| Vessel position, speed, course, nav status, freshness, track | `/vessel/<IMO or MMSI>` |
| Live map with status colours, approximate port zones, WebSocket push + polling fallback | dashboard |
| Colombo dashboard: inbound, anchorage, berth, departures | dashboard, `/schedule` |
| Predicted **arrival**, **berthing** and **departure** with uncertainty ranges | vessel page, tables |
| Port-call timeline and event log with provenance | vessel page |
| Prediction accuracy back-test and data-source health | `/status` |
| SLPA berthing programme import (drop the exported file in `backend/data/slpa/`) | `/schedule`, `/berths` |

Every value carries a label: `AIS REPORTED`, `INFERRED FROM AIS`, `PLATFORM ESTIMATE` or `OFFICIAL PORT DATA`.

## How the predictions work

Each Colombo call moves through `expected → approaching → anchorage → berthed → departing → departed` (or `cancelled`).
Stages are inferred from the latest AIS position, approximate Colombo geofences and a stationary-time rule
(`backend/app/services/lifecycle.py`). Times from the AIS `Timestamp` field are not used as clock times (see below).

* **Arrival ETA, baseline** (`app/eta.py`): route-aware distance (sails around the south of Sri Lanka for eastern traffic) ÷ a blend of
  current and recent median speed, plus a slower final approach. Gives a range that widens with distance and speed variability, and a
  confidence rating. Computed from the position's observation time, never from "now", and refused for very old positions.
* **Arrival ETA, learned model** (`app/ml/`): gradient boosting learns how real Colombo arrivals differ from the baseline (log-ratio),
  with 10%/90% quantile models for an 80% interval. Features: route distance, speed and its variability, heading relative to the port,
  vessel type and size. It trains on completed calls collected by this platform, evaluated on **held-out voyages** (split by call, so no
  leakage). It is deployed only if it cuts held-out error by at least 5% and its interval coverage is sensible; otherwise the baseline
  keeps serving. It retrains daily in the worker (`ML_RETRAIN_HOURS`) once `ML_MIN_CALLS` (default 30) calls exist, or manually with
  `python -m app.ml.train`. Status and held-out metrics are on `/status` and `GET /api/v1/model`.
* **Berthing time**: arrival + expected waiting time. **Departure time**: berthing + expected stay.
* The wait/stay durations start as **generic priors by vessel type, not measured at Colombo**. After 5 completed calls per type they are
  replaced automatically by the observed median (`app/services/durations.py`). The UI says which is in use.
* Every material prediction is stored (`predictions` table) and later compared with the inferred actual time (`/status`).
* Berthing and departure use observed medians rather than a learned model, because they need terminal event history we do not have.
* Not used: weather (free marine-weather APIs such as Open-Meteo are restricted to non-commercial use), congestion, berth assignment.

## Architecture

```
AISstream ─► provider adapter ─► validate, de-duplicate, throttle ─► DB (SQLite dev / PostgreSQL prod)
authorised schedule CSV ───────────────────────────────────────────────────────►        │
                                             lifecycle engine (stages + predictions) ◄──┤
                                             FastAPI REST + WebSocket ◄─────────────────┘ ─► Next.js site
```

Modular monolith, as the PRD recommends: no Kafka, Kubernetes or Redis. `backend/app/providers/` holds replaceable adapters;
adding a paid catalogue or port-call API means writing one more adapter that emits `PositionUpdate`/`StaticUpdate`.

## Changes from the starter project

* Removed the starter's synthetic demo vessels and the simulator entirely.
* Replaced PostGIS-only SQL with portable SQLAlchemy models (tests and local runs need no database server). Geofences are simple polygons.
* **Bug fixes:** AIS types 35–37 (military, sailing, pleasure craft) were treated as commercial; the AIS `Timestamp` field
  (seconds 0–59) was parsed as a Unix epoch, giving 1970 dates; the ETA was added to "now" instead of the position time.
* Added the full port-call lifecycle, berth/departure predictions, prediction snapshots and back-test, per-IP rate limiting,
  security headers, batched writes, retention pruning, input validation, accessibility work, CI, and tests.
* The starter's paid adapters were not carried over. MarineTraffic, Kpler and VesselFinder connectors were rebuilt as opt-in,
  budgeted pollers (see `.env.example`). They have only been tested against recorded sample responses, not paid accounts.

## Before a public launch (checklist)

* Confirm licence terms for display, caching and redistribution of every feed you enable. A working API key is not a licence.
* Replace the community OpenStreetMap tile server (`NEXT_PUBLIC_TILE_URL`) if you expect real traffic.
* Replace the approximate geofences in `backend/app/geo.py` with surveyed or SLPA-supplied geometry.
* Use PostgreSQL, a strong password, HTTPS, restricted `CORS_ORIGINS`, and the nginx rate limits. Back up the database.
* Obtain authorised SLPA/terminal data to turn inferred berth/departure times into official ones.
* Add a database migration tool (Alembic) before changing the schema in production; tables are currently created on startup.
* Consider a CDN in front of `/api/` (responses carry a 5-second shared cache header).

## Known limitations

* Terrestrial AIS has gaps far from shore, so a distant ship can go minutes or hours without an update. Stale positions are labelled.
* AIS destination text is free text typed by the crew, so "Colombo-bound" is a reported claim, not a booking.
* Ships that skip anchorage, share a berth, or anchor outside the approximate zone can be mislabelled; hence "inferred".
* The in-process rate limiter protects one instance only; use the proxy limits when running several.
