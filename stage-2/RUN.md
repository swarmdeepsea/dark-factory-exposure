# Exposure — Stage 1

HTTP service for deployments, releases, advisories, scans, exposures, daily patch
plans, risk summary, idempotent retries and export/import state transfer.
Python 3.12 standard library only; no runtime outbound network is needed.

## Build and start (no manual setup)

```sh
docker build -t exposure-stage-1 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-1
```

The service listens on `0.0.0.0:$PORT` (PORT defaults to 8080). Check readiness with:

```sh
curl -s http://127.0.0.1:8080/health
```

State is stored under `/app/data` inside the container. When the same container is
restarted (including after SIGKILL), it recovers from that directory before
answering `/health`.

## Files

- `app.py` — threaded HTTP server and request dispatch
- `service.py` — routing, auth, permissions, check ordering, request handlers
- `state.py` — domain state, exposures, planner, deterministic event application
- `store.py` — atomic snapshots, fsynced write-ahead log, export/import documents
- `validation.py` — strict schema, version, id and range validation
