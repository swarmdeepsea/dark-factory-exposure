# FACTORY.md

A four-seat dark factory on open weights: **Lead, Builder, Verifier, Critic**, all Claude Code on `deepseek-flash` through DeepSeek's Anthropic-compatible API. One dispatch message started the submitted run; nothing else came from a human until the Lead's final report.

**Result:** 4 of 4 stages, 2 h 18 min 45 s wall clock, about $4.10 in model spend. Six defects caught inside the band before a stage froze.

## Seats

| Seat | Owns | Never does | Hands off to |
|---|---|---|---|
| Lead | Acceptance criteria, work items, handoffs, freeze decision, run log, final report | Writes product code | Builder, Verifier, Critic (same full requirements, same moment) |
| Builder | All product code, commits per work item | Grades its own work | Verifier + Lead with revision, run steps, known gaps |
| Verifier | Its own acceptance checks, written from the requirements **before** any code exists; PASS/FAIL per revision in a separate git worktree | Edits product code, suggests code fixes | Builder + Lead with the failing requirement, command and output |
| Critic | Gap list (stated behaviour nobody checks), metric measurement vs the reference behaviour, UI walk-through; CLEAR or tagged findings | Edits product code | Lead, Builder, Verifier |

Mandates are in [`mandates/`](mandates/). They hold no task detail: no endpoints, fields or error codes. The same four files ran the practice toy track unchanged.

## Design choices and why

1. **Blind tests first.** The Verifier writes checks from the requirement text before it sees an implementation, so the checks test the spec, not the code. The idea is borrowed from Nightshift, the winner of an earlier BAND dark-factory hackathon; no code was reused.
2. **Two independent reviewers.** The Verifier asks "does it meet what was written?"; the Critic asks "what did nobody check, and does it score well?". In the submitted run the Critic caught an export race (8 of 128 exports failed to re-import) after the Verifier had already passed the same revision; in stage 3 the Verifier refused a fix that passed once and failed once on timing.
3. **Freeze rule.** A stage freezes only on a Verifier PASS for a committed revision **and** a Critic CLEAR (or every blocker fixed). Each MAJOR is fixed or written down with a reason.
4. **Fix-round cap of 3** per work item, then the Lead decides from the requirements and records why. Stops loops without a human.
5. **No human after dispatch.** Every mandate ends with "never ask the human". Blockers become the recorded outcome.
6. **Everything in the ledger.** `ledger/<stage>/` holds criteria, the Verifier's checks and verdicts, Critic findings, Builder decisions; `ledger/run-log.md` holds start/freeze times, fix rounds and every defect with the seat that caught it.
7. **One check at a time**, final check always `--mode isolated`, so timing failures are real.

## How it catches bad work

| Layer | What it catches | Evidence |
|---|---|---|
| Verifier's blind checks | Requirement misses, edge cases, timing | `ledger/*/verifier-checks/`, `verdicts.md` |
| Critic gap list + metric runs | Untested behaviour, races, worse-than-reference results | `ledger/*/critic.md` |
| Isolated harness run | Build/run drift, overshoot into the next stage | `ledger/*/verdict.md` |
| Freeze rule | Shipping with an open blocker | `ledger/run-log.md` |

Defects caught in the submitted run (from `ledger/run-log.md`):

| Stage | Defect | Caught by | Outcome |
|---|---|---|---|
| 1 | **F-01 BLOCKER**: export race under concurrent writes; 8/128 exported documents failed to re-import (Verifier reproduced 13/160) | Critic, after a Verifier PASS | Fixed in `81466f5` (deep copy under the lock); 0 mismatches, 100/100 concurrent exports re-import |
| 1 | F-02 minor: a trailing-slash path answered 200 instead of 404 | Critic | Fixed in `81466f5` |
| 2 | U2-01..03 minor dashboard polish notes | Critic | Recorded with reasons, left unfixed |
| 3 | **F3-01 BLOCKER**: plan latency 1.136 s and 1.876 s at full volume vs the 1 s limit | Critic (timing probe) | Round 1 still hit 1.172 s, so the Verifier kept it FAIL; round 2 (`cb9a242`, lazy upper-bound planner) passed at 0.443–0.783 s |
| 4 | A4-01: wrong floor on stage-3 legacy imports | Builder self-audit | Fixed in `851a8d6` before review |

The Verifier's own checks grew with each stage: 69 (stage 1) → 103 (stage 3) → 124 (stage 4), each set committed before the build it judged.

## Cost and time

| Run | Wall clock | Tokens (deepseek-flash) | Spend |
|---|---|---|---|
| Toy practice (4/4 stages) | 24 min 29 s | 0.74M uncached in, 82.8M cached in, 0.62M out | ~$0.75 |
| Exposure, submitted (4/4 stages) | 2 h 18 min 45 s | 2.10M uncached in, 753.9M cached in, 2.53M out | $4.10 |

Prices: DeepSeek off-peak, per 1M tokens: $0.003 cached input, $0.15 uncached input, $0.60 output (peak is 2x). `usage.json` is produced by `python -m harness usage` from the seats' own Claude Code logs; the harness has no price row for `deepseek-flash`, so the spend above is computed from those token counts.

## Setup (another team can copy this)

1. BAND Desktop 0.6.3, Claude Code 2.1.x, Docker, Python 3.12 (`uv`).
2. A wrapper, [`tools/claude-ds`](tools/claude-ds), that runs Claude Code with `ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic`, the DeepSeek key, and `CLAUDE_CONFIG_DIR` pointing at an **empty** folder, so no personal CLAUDE.md, hooks, skills or memory reach the seats.
3. A deny list in that folder's `settings.json` ([`tools/claude-darkfactory-settings.json`](tools/claude-darkfactory-settings.json)) (no `git push`, `sudo`, `rm -rf`, keychain, SSH or credential files). The seats run `bypassPermissions`: Claude Code's auto-mode classifier does not run against a non-Anthropic endpoint, so auto mode refuses shell commands at random.
4. Create each seat once, from a person's terminal:
   `band agent create --name Builder --handle builder --transport claude-code-cli --spawn-command <path>/claude-ds --runtime-model deepseek-flash --runtime-effort high --runtime-auth api_key --claude-context-mode local_config --cwd <seat folder> --claude-permission-mode bypassPermissions --instructions-file mandates/builder.md`
5. [`tools/dispatch.sh`](tools/dispatch.sh) `<task file>` opens a fresh room with all four seats, adds the human and sends the single dispatch.

## What failed while building the factory

- **Auto permission mode on DeepSeek:** Bash refused about two calls in three. Fixed with `bypassPermissions` + deny list.
- **Overriding the mode in the wrapper:** BAND checks the mode a seat reports against the one it was created with and stops the runtime. The mode has to be set in BAND.
- **Extra CLI arguments (`--add-dir`):** BAND only allows model/budget flags on owned Claude Code runtimes; seats never woke. Removed.
- **One working folder for several seats:** BAND scopes an agent identity per folder; each seat needs its own.
- **First review of the mandates** (independent reviewer): Critic was never asked for a verdict after a PASS, a possible deadlock; Verifier's `git checkout` could collide with other seats' commits. Fixed with an explicit Critic verdict step and per-Verifier git worktrees.

## Known limits

- **Loss figures are ours, not the judges'.** The Critic measured −51.3/−59.7/−55.6/−44.6% against its own implementation of the starting policy on sample quarters. The organisers' held-back quarters decide the score.
- **Timing depends on the host.** The stage-3 slow runs happened while the host was heavily loaded (load average ~14). Stage 4's final timing run peaked at 0.499 s with a p95 of 0.011 s.
- **The Lead read the practice ledger.** The submitted run started with a fresh Claude Code conversation per seat and an empty config folder; no practice memory or messages carried over. The Lead did find the practice repository (`band-work/toy-result`, the kit's toy track) on disk in its first minute and read its ledger to copy the format. That is file access by the band, not human input, and we disclose it here.
- **One git author.** All 77 band commits share the author "Dark Factory Band", so seat attribution comes from the work-item prefix in each commit subject (A = Builder, B = Verifier, C = Critic, ledger/freeze = Lead) and from the room.
- **Shipped checks are small** (3–9% of each graded suite), which is why the Verifier's blind checks and the Critic's gap lists matter more than the shipped green.
