"""Self-contained operations dashboard page (inline HTML/CSS/JS, no external hosts)."""
from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure — Operations Dashboard</title>
<style>
  :root {
    --bg: #f5f7fb;
    --panel: #ffffff;
    --ink: #142033;
    --muted: #5b6b82;
    --line: #d5ddea;
    --accent: #1d4ed8;
    --accent-ink: #ffffff;
    --danger-bg: #fdecec;
    --danger-ink: #8a1c1c;
    --danger-line: #f0b4b4;
    --chip: #eef3fb;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--ink);
    line-height: 1.4;
    font-size: 15px;
  }
  header {
    background: #0f1b2d;
    color: #ffffff;
    padding: 18px 20px;
  }
  header h1 { margin: 0 0 4px; font-size: 1.35rem; font-weight: 650; }
  header p { margin: 0; color: #b9c6da; font-size: 0.9rem; }
  main { max-width: 1120px; margin: 0 auto; padding: 18px 16px 40px; }
  .panel {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 10px;
    padding: 16px;
    margin-bottom: 16px;
    box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
  }
  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: flex-end;
  }
  .field { display: flex; flex-direction: column; gap: 5px; flex: 1 1 260px; min-width: 0; }
  label { font-size: 0.82rem; font-weight: 600; color: var(--muted); }
  input[type="text"], select {
    width: 100%;
    min-height: 40px;
    padding: 8px 10px;
    border: 1px solid #b9c5d8;
    border-radius: 7px;
    font: inherit;
    color: var(--ink);
    background: #fff;
  }
  input[type="text"]:focus, select:focus, button:focus {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  button {
    min-height: 40px;
    padding: 8px 16px;
    border-radius: 7px;
    border: 1px solid var(--accent);
    background: var(--accent);
    color: var(--accent-ink);
    font: inherit;
    font-weight: 600;
    cursor: pointer;
  }
  button.secondary {
    background: #fff;
    color: var(--accent);
  }
  button:hover { filter: brightness(0.96); }
  .error {
    margin-top: 12px;
    padding: 10px 12px;
    border-radius: 7px;
    background: var(--danger-bg);
    border: 1px solid var(--danger-line);
    color: var(--danger-ink);
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .filter-row {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: flex-end;
    justify-content: space-between;
  }
  .filter-field { flex: 0 1 240px; }
  .hint { color: var(--muted); font-size: 0.85rem; margin: 2px 0 0; }
  .summary-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px;
    margin-bottom: 16px;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 10px;
    padding: 12px 14px;
    min-width: 0;
  }
  .card .label {
    display: block;
    font-size: 0.78rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    margin-bottom: 5px;
  }
  .card .value {
    display: block;
    font-size: 1.5rem;
    font-weight: 700;
    overflow-wrap: anywhere;
  }
  h2 { margin: 0; font-size: 1.05rem; }
  .section-head {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: baseline;
    justify-content: space-between;
    margin-bottom: 10px;
  }
  .count-note { color: var(--muted); font-size: 0.85rem; }
  .exposures-head {
    display: grid;
    grid-template-columns: minmax(120px, 1.4fr) minmax(110px, 1fr) minmax(70px, 0.7fr) minmax(90px, 0.8fr);
    gap: 8px;
    padding: 0 10px 6px;
    font-size: 0.76rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
  }
  .exposures { display: flex; flex-direction: column; gap: 8px; }
  .exposure-row {
    display: grid;
    grid-template-columns: minmax(120px, 1.4fr) minmax(110px, 1fr) minmax(70px, 0.7fr) minmax(90px, 0.8fr);
    gap: 8px;
    align-items: center;
    padding: 10px;
    border: 1px solid var(--line);
    border-radius: 8px;
    background: #fbfcfe;
  }
  .cell { min-width: 0; overflow-wrap: anywhere; }
  .cell .cell-label {
    display: none;
    font-size: 0.72rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    margin-bottom: 2px;
  }
  .id-line { font-size: 0.76rem; color: var(--muted); margin-top: 3px; overflow-wrap: anywhere; }
  .state {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--chip);
    font-size: 0.85rem;
    font-weight: 650;
  }
  .state-exploited { background: #fde2e2; color: #8a1414; }
  .state-overdue { background: #fff1d6; color: #7a4b00; }
  .state-open { background: #e7f4ea; color: #145c2b; }
  .empty { color: var(--muted); padding: 8px 2px; }
  @media (max-width: 620px) {
    main { padding: 12px 10px 28px; }
    .panel { padding: 12px; }
    .exposures-head { display: none; }
    .exposure-row { grid-template-columns: 1fr; gap: 6px; }
    .cell .cell-label { display: block; }
    .controls button { flex: 1 1 140px; }
  }
</style>
</head>
<body>
<header>
  <h1>Exposure Operations Dashboard</h1>
  <p>Enter the operations token to view fleet risk and open exposures.</p>
</header>
<main>
  <section class="panel" aria-label="Connection">
    <div class="controls">
      <div class="field">
        <label for="dashboard-token-input">Operations token</label>
        <input id="dashboard-token-input" data-testid="dashboard-token" type="text"
               autocomplete="off" spellcheck="false" placeholder="Paste the ops token">
      </div>
      <button type="button" data-testid="dashboard-open">Open fleet</button>
      <button type="button" class="secondary" data-testid="dashboard-refresh">Refresh</button>
    </div>
    <div class="error" data-testid="dashboard-error" role="alert" hidden></div>
  </section>

  <section class="panel" aria-label="Filters">
    <div class="filter-row">
      <div class="field filter-field">
        <label for="exposures-ecosystem-select">Ecosystem filter</label>
        <select id="exposures-ecosystem-select" data-testid="exposures-ecosystem">
          <option value="">all ecosystems</option>
          <option value="plain">plain</option>
          <option value="wren">wren</option>
          <option value="heron">heron</option>
          <option value="crane">crane</option>
        </select>
      </div>
      <p class="hint">Shows the first 50 open exposures in the selected ecosystem.</p>
    </div>
  </section>

  <div id="fleet" hidden>
    <section class="summary-grid" aria-label="Fleet summary">
      <div class="card">
        <span class="label">Day</span>
        <span class="value" data-testid="summary-day"></span>
      </div>
      <div class="card">
        <span class="label">Open exposures</span>
        <span class="value" data-testid="summary-open-exposures"></span>
      </div>
      <div class="card">
        <span class="label">Overdue</span>
        <span class="value" data-testid="summary-overdue"></span>
      </div>
      <div class="card">
        <span class="label">Exploited open</span>
        <span class="value" data-testid="summary-exploited-open"></span>
      </div>
      <div class="card">
        <span class="label">Risk</span>
        <span class="value" data-testid="summary-risk"></span>
      </div>
    </section>

    <section class="panel" aria-label="Open exposures">
      <div class="section-head">
        <h2>Open exposures</h2>
        <span class="count-note" id="exposure-count"></span>
      </div>
      <div class="exposures-head" aria-hidden="true">
        <span>Package</span><span>Version</span><span>Fix by</span><span>State</span>
      </div>
      <div data-testid="exposures" class="exposures"></div>
      <p class="empty" id="exposures-empty" hidden>No open exposures match this filter.</p>
    </section>
  </div>
</main>
<script>
(function () {
  "use strict";
  var tokenInput = document.querySelector('[data-testid="dashboard-token"]');
  var openButton = document.querySelector('[data-testid="dashboard-open"]');
  var refreshButton = document.querySelector('[data-testid="dashboard-refresh"]');
  var errorBox = document.querySelector('[data-testid="dashboard-error"]');
  var ecosystemSelect = document.querySelector('[data-testid="exposures-ecosystem"]');
  var fleet = document.getElementById("fleet");
  var exposuresBox = document.querySelector('[data-testid="exposures"]');
  var emptyNote = document.getElementById("exposures-empty");
  var countNote = document.getElementById("exposure-count");
  var summaryFields = {
    day: "summary-day",
    open_exposures: "summary-open-exposures",
    overdue: "summary-overdue",
    exploited_open: "summary-exploited-open",
    risk: "summary-risk"
  };
  var sequence = 0;
  var loaded = false;

  function clearFleet() {
    loaded = false;
    fleet.hidden = true;
    exposuresBox.replaceChildren();
    emptyNote.hidden = true;
    countNote.textContent = "";
    Object.keys(summaryFields).forEach(function (field) {
      var el = document.querySelector('[data-testid="' + summaryFields[field] + '"]');
      if (el) el.textContent = "";
    });
  }

  function showError(message) {
    clearFleet();
    errorBox.textContent = message || "Unable to load the fleet.";
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.textContent = "";
    errorBox.hidden = true;
  }

  function fetchJson(path, token) {
    return fetch(path, {
      method: "GET",
      cache: "no-store",
      headers: {
        "Accept": "application/json",
        "Authorization": "Bearer " + token
      }
    }).then(function (response) {
      return response.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (err) { data = null; }
        if (!response.ok) {
          var msg = "Request failed (" + response.status + ")";
          if (data && data.error && data.error.message) msg = data.error.message;
          else if (data && data.error && data.error.code) msg = data.error.code;
          throw new Error(msg);
        }
        if (data === null || typeof data !== "object") {
          throw new Error("Unexpected response from the service.");
        }
        return data;
      });
    });
  }

  function exposuresPath(ecosystem) {
    var path = "/exposures?limit=50";
    if (ecosystem) path += "&ecosystem=" + encodeURIComponent(ecosystem);
    return path;
  }

  function renderSummary(summary) {
    Object.keys(summaryFields).forEach(function (field) {
      var el = document.querySelector('[data-testid="' + summaryFields[field] + '"]');
      el.textContent = String(summary[field]);
    });
  }

  function stateLabel(exposure) {
    if (exposure.exploited) return "exploited";
    if (exposure.overdue) return "overdue";
    return "open";
  }

  function makeCell(label, testid, text) {
    var cell = document.createElement("div");
    cell.className = "cell";
    var caption = document.createElement("span");
    caption.className = "cell-label";
    caption.textContent = label;
    var value = document.createElement("span");
    value.setAttribute("data-testid", testid);
    value.textContent = text;
    cell.appendChild(caption);
    cell.appendChild(value);
    return cell;
  }

  function renderExposures(exposures) {
    var fragment = document.createDocumentFragment();
    exposures.forEach(function (exposure) {
      var base = "exposure-" + exposure.deployment_id + "/" + exposure.advisory_id;
      var row = document.createElement("div");
      row.className = "exposure-row";
      row.setAttribute("data-testid", base);

      row.appendChild(makeCell("Package", base + "-package",
        String(exposure.ecosystem) + " " + String(exposure.package)));
      row.appendChild(makeCell("Version", base + "-version", String(exposure.version)));
      row.appendChild(makeCell("Fix by", base + "-due", String(exposure.fix_by)));
      var stateText = stateLabel(exposure);
      var stateCell = makeCell("State", base + "-state", stateText);
      var stateValue = stateCell.querySelector('[data-testid]');
      stateValue.classList.add("state", "state-" + stateText);
      row.appendChild(stateCell);

      var idLine = document.createElement("div");
      idLine.className = "id-line";
      idLine.textContent = "deployment " + exposure.deployment_id +
        " · advisory " + exposure.advisory_id;
      row.appendChild(idLine);
      fragment.appendChild(row);
    });
    exposuresBox.replaceChildren(fragment);
    emptyNote.hidden = exposures.length > 0;
    countNote.textContent = exposures.length === 1 ? "1 exposure shown" :
      exposures.length + " exposures shown";
  }

  function readSummaryValid(summary) {
    return Object.keys(summaryFields).every(function (field) {
      return typeof summary[field] === "number" && isFinite(summary[field]);
    });
  }

  function loadFleet() {
    var mine = ++sequence;
    var token = tokenInput.value;
    var ecosystem = ecosystemSelect.value;
    promise = fetchJson("/summary", token).then(function (summary) {
      if (mine !== sequence) return null;
      if (!readSummaryValid(summary)) throw new Error("Unexpected summary response.");
      return fetchJson(exposuresPath(ecosystem), token).then(function (data) {
        if (mine !== sequence) return null;
        if (!data || !Array.isArray(data.exposures)) {
          throw new Error("Unexpected exposures response.");
        }
        renderSummary(summary);
        renderExposures(data.exposures);
        clearError();
        fleet.hidden = false;
        loaded = true;
        return null;
      });
    }).catch(function (err) {
      if (mine !== sequence) return;
      showError(err && err.message ? err.message : "Unable to load the fleet.");
    });
    return promise;
  }
  var promise;

  function reloadExposures() {
    if (!loaded) return;
    var mine = ++sequence;
    var token = tokenInput.value;
    var ecosystem = ecosystemSelect.value;
    fetchJson(exposuresPath(ecosystem), token).then(function (data) {
      if (mine !== sequence) return;
      if (!data || !Array.isArray(data.exposures)) {
        throw new Error("Unexpected exposures response.");
      }
      renderExposures(data.exposures);
    }).catch(function (err) {
      if (mine !== sequence) return;
      showError(err && err.message ? err.message : "Unable to load exposures.");
    });
  }

  openButton.addEventListener("click", function () { loadFleet(); });
  refreshButton.addEventListener("click", function () { loadFleet(); });
  ecosystemSelect.addEventListener("change", function () { reloadExposures(); });
})();
</script>
</body>
</html>
"""
