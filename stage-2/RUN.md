# Exposure — Stage 2

Stage-1 HTTP API widened with four package ecosystems (`plain`, `wren`, `heron`,
`crane`) and their version grammars/orders, shared-slot plans, yanked releases,
deployment freezes, stage-1 export import, and a self-contained operations
dashboard at `GET /dashboard`. Python 3.12 standard library only; no runtime
outbound network is needed and the dashboard loads nothing from another host.

## Build and start (no manual setup)

```sh
docker build -t exposure-stage-2 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-2
```

The service listens on `0.0.0.0:$PORT` (PORT defaults to 8080). Check readiness:

```sh
curl -s http://127.0.0.1:8080/health
```

Open the dashboard at `http://127.0.0.1:8080/dashboard`.

State is stored under `/app/data` inside the container. When the same container is
restarted (including after SIGKILL), it recovers from that directory before
answering `/health`.

## Files

- `app.py` — threaded HTTP server, JSON and inline-HTML responses
- `service.py` — routing, auth, permissions, check ordering, request handlers
- `state.py` — domain state, ecosystems, exposures, planner, event application
- `versions.py` — plain/wren/heron/crane version grammars and total orders
- `store.py` — atomic snapshots, fsynced WAL, stage-2 export/import (and stage-1 import)
- `validation.py` — strict schema, ecosystem, version, id and range validation
- `dashboard.py` — inline HTML/CSS/JS operations dashboard
