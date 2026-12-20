# Exposure — Stage 4

Stage 1–3 plus advisory amendments/withdrawals, exploit `since` flags,
moment-based exposure timelines with late scans, `known` reads as of an
earlier knowledge cutoff, accepted-risk coverage, and stage-3 import floors.
Python 3.12 standard library only; no runtime outbound network is needed and
the inline `/dashboard` loads nothing from another host.

## Build and start (no manual setup)

```sh
docker build -t exposure-stage-4 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-4
```

The service listens on `0.0.0.0:$PORT` (PORT defaults to 8080). Check readiness:

```sh
curl -s http://127.0.0.1:8080/health
```

Open the dashboard at `http://127.0.0.1:8080/dashboard`.

State (including full history for `as_of`) is stored under `/app/data` inside the
container and survives restarts, including SIGKILL.

## Files

- `app.py` — threaded HTTP server, JSON and inline-HTML responses
- `service.py` — routing, auth, permissions, check ordering, query validation
- `state.py` — domain state, requirements/`via`, moment timelines, known/as_of reads, planner, events
- `versions.py` — plain/wren/heron/crane version grammars and total orders
- `store.py` — atomic snapshots, fsynced WAL, stage-4 export/import plus stage-1/2/3 import
- `validation.py` — strict schema, ecosystem, version, requires, revision/acceptance and query validation
- `dashboard.py` — inline HTML/CSS/JS operations dashboard
