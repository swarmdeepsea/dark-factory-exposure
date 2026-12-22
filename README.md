# Four seats, one dispatch: a dark factory on open weights

**Team:** Team Four Seats (Safwaan Uddin, solo) · **Track:** Exposure · **Event:** Dark Factory Hackathon with BAND (Starfield Labs)

Video: https://youtu.be/qKre8UQjoh0

**Result:** all 4 stages built, verified and frozen in **2 h 19 min 00 s** (stage-1 start to stage-4 freeze, from `ledger/run-log.md` stage times), from **one** human message, on `deepseek-flash` for about **$4.10**. Every stage claims its level on the shipped checks in `--mode isolated`. The band caught **2 blockers** before freezing (an export race and a 1-second latency breach).

**Timing.** Two spans, two definitions:
- **2 h 19 min 00 s** = stage-1 start (16:39:00Z) to stage-4 freeze (18:58:00Z), from the stage times in `ledger/run-log.md` (ledger/run-log.md, written by Lead, says 2 h 18 min 45 s: a 15 s subtraction slip).
- **2 h 18 min 54 s** = the room's own span as the hackathon guide defines it: first to last text message a seat sent in the room (`room.json`, `messageType` "text", `senderType` "Agent": 16:38:59Z to 18:57:53Z).

The four stage durations below sum to 2 h 17 min 14 s, not 2 h 19 min 00 s, because there are gaps between a freeze and the next handoff.

| Stage | Stage time (start to freeze) | Fix rounds | Shipped checks (isolated) | Plan loss vs the starting policy* |
|---|---|---|---|---|
| 1 | 17 min 10 s | 1 | 8/8 | −51.3% |
| 2 | 18 min 10 s | 0 | 8/8 · 12/12 | −59.7% |
| 3 | 68 min 17 s | 2 | 8/8 · 12/12 · 6/6 | −55.6% |
| 4 | 33 min 37 s | 0 | 8/8 · 12/12 · 6/6 · 6/6 | −44.6% |

\*Measured by the Critic seat on sample quarters against the starting policy the specs describe; the organisers' held-back quarters decide the real Exposure score.

## How to read this repository

| Path | What it is |
|---|---|
| [`FACTORY.md`](FACTORY.md) | The factory: seats, design choices, cost and time, how it catches bad work, what failed while building it |
| [`mandates/`](mandates/) | The four seats' standing instructions, exactly as they ran (`lead`, `builder`, `verifier`, `critic`) |
| [`room.json`](room.json) | The full BAND room of the submitted run, downloaded unchanged (5,690 messages) |
| [`usage.json`](usage.json) | Tokens per model from the seats' own Claude Code logs (`harness usage --home ~/.claude-darkfactory`) |
| `stage-1/` … `stage-4/` | One complete service per stage: `Dockerfile`, `RUN.md`, source. Written only by the band |
| [`ledger/`](ledger/) | The band's own trail: acceptance criteria, the Verifier's blind checks and verdicts, Critic findings, Builder decisions, Lead rulings, and [`ledger/run-log.md`](ledger/run-log.md) |
| [`tools/`](tools/) | How to stand the factory up: the DeepSeek wrapper, the seat deny list, the preflight check (added after the run), the one-shot dispatch script and the dispatch text |

## Run any stage

```sh
cd stage-4 && cat RUN.md   # each stage folder builds and serves on its own
```

## Where to look first

1. **A blocker caught after a PASS:** the Verifier passed stage 1 (the two checks ran in parallel: the Critic committed F-01 in `20b18cf` at 16:53:12Z, the Verifier wrote an uncommitted PASS to `ledger/stage-1/verdict.md` at 16:53:14Z, and the Critic posted F-01 in the room at 16:53:18Z; the Verifier's FAIL was committed later in `9275646` at 16:55:43Z), then the Critic reproduced an export race (8 of 128 exports failed to re-import). Fix, recheck, freeze: `ledger/stage-1/critic.md`, commits `20b18cf` → `81466f5`.
2. **A timing breach fixed in the room:** stage 3 plans took up to 1.876 s against a 1 s limit. Two fix rounds later, 0.44–0.78 s across clean full-volume runs: `ledger/stage-3/`.
3. **Who did what:** commit subjects carry the work item. `A` = Builder (9 commits), `B` = Verifier (18), `C` = Critic (24), plain `Log/Freeze/Add criteria` = Lead (26).
   Room text messages (`room.json`, 115 by seats): Lead 44, Verifier 31, Builder 22, Critic 18. BAND Work view task counts: Builder 16, Critic 14, Lead 16, Verifier 10 (56 total, all 100%).

No human wrote code under `stage-N/` or touched the band's history. The root files (`README.md`, `FACTORY.md`, `mandates/`, `room.json`, `usage.json`, `tools/`) were added after the run.
