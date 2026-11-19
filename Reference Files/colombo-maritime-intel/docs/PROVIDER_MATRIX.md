# Provider matrix and integration decisions

| Need | First-choice connector | Why | MVP mode |
|---|---|---|---|
| Colombo-area live positions | AISstream | WebSocket + bounding-box subscription | Optional live worker |
| Global name discovery | MarineTraffic Ship Search | Documented search by vessel name, IMO and MMSI | Optional on-demand search |
| Latest position for identifier | VesselFinder Vessels API | Documented IMO/MMSI lookup and AIS dataset | Optional on-demand lookup |
| Colombo arrival/departure events | VesselFinder PortCalls or SLPA feed | Provider port call dataset / operational schedule | Scheduled sync / authorized import |
| Confirmed berth assignment | SLPA / CICT / SAGT / CWIT | Operational ground truth | Requires access agreement |
| Historical port-event labels | SLPA / terminal event records + licensed AIS | Required for berth and departure models | Future phase |
| Weather and sea state | Commercially licensed marine weather service | Useful contextual features | Deferred |

## Cost-aware operating pattern

- Keep one AISstream connection focused on the Colombo region and only the message types needed.
- Cache a global vessel search by normalized query (the starter uses a 12-hour PostgreSQL cache). Do not forward every keystroke to a paid API.
- Put a rate limit / daily credit budget at the CDN or reverse proxy before opening the provider-backed search to unrestricted public traffic.
- For a user who has an IMO or MMSI, query the position endpoint only when the stored position is stale, subject to contract rate limits.
- Poll Colombo PortCalls at a schedule (for example, every 30–60 minutes initially) rather than per visitor. Tune the frequency against the purchased plan and operational need.
- Store provider provenance and freshness. Show a source and timestamp in the UI.

## Important provider constraints verified in documentation

### AISstream

- WebSocket endpoint: `wss://stream.aisstream.io/v0/stream`.
- Subscriptions require one or more geographic bounding boxes.
- MMSI filter is optional and supports up to 200 nine-character IDs per subscription.
- Documentation currently notes three connections per account and per originating IP.
- Must send initial subscription within three seconds and consume stream continuously.
- No service SLA or durable event replay is documented; implement reconnect with exponential backoff and persist messages immediately.
- API key must remain server-side; direct browser connections are not permitted.

### VesselFinder

- `vessels` supports IMO and/or MMSI parameters and returns AIS with optional Voyage and Master datasets.
- `portcalls` supports filtering by port UN/LOCODE, vessel identifier, event type and time range; it is credit-based.
- `livedata` is a subscription service for a predefined area and filters, with minimum polling intervals set by the subscription.
- Do not assume a free live-data subscription.

### MarineTraffic

- `shipsearch/{api_key}` supports name, IMO or MMSI search.
- Search returns up to the documented first 100 name matches, with exact matches first.
- Request frequency is contract-specific; the API documentation also describes a technical ceiling of 100 requests/minute/key.
- Check whether the selected product includes public display and caching rights for your use case.

## Colombo identifiers and port-event definitions

- The system's default canonical Colombo UN/LOCODE is `LKCMB` (verify compatibility with the particular feed; SLPA's location page also displays its own code field).
- Recommended event vocabulary: `expected_arrival`, `port_approach`, `anchorage_arrival`, `berth_assigned`, `first_line`, `all_fast`, `cargo_ops_start`, `cargo_ops_complete`, `last_line`, `port_departure`, `port_exit`.
- Store source event names and normalized event names separately when adding provider event mapping.
