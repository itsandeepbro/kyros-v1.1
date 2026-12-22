# KYROS × ITACHI — Status

**As of:** 2026-12-22

## Current state

- Phase: **Phase 2 — CORTEX + MEMORY + GUARDIAN — Functionally Verified** (Phase 3 Creator + Predict also Functionally Verified)
- Branch: `feat/kyros-itachi-v2`
- Next: Phase 4 (Voice + Presence) — not started

## Verified baseline

| Item | Result | Evidence |
| --- | --- | --- |
| `kyros-v1` tests | **OK** — `Ran 26 tests in 35.417s`, zero errors, zero SQLite `ResourceWarning`s | `python3 -m py_compile backend/*.py && node --check web/js/*.js && python3 -W error::ResourceWarning -m unittest discover -s tests -v` on 2026-12-22 (16 baseline + 4 Phase 2 AT + 6 Phase 3) |
| `kyros-v1` baseline revision | `c02bc24f53b75ff835f72b6e306953e2c9f1b399` | baseline before v2 work |
| `kyros-android` revision | `ddbcc60a599e8a9ea7e4c9afb277912a65b80480` | `git log -1` |
| SQLite DB | baseline tables + v2 tables (cortex, memory graph, guardian, usage ledger, creator pipeline/sponsors/media, predict runs/plans) | `data/kyros_v1.db` |
| Documentation | `docs/PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DESIGN_SYSTEM.md`, `ROADMAP.md`, `DECISIONS.md`, `STATUS.md` | `docs/` |
| Phase 2 routes | `/api/cortex/tasks`, `/api/cortex/tasks/<id>`, `/api/cortex/events`, `/api/memory/entities|links|commitments|search|export|import`, `/api/guardian/status|quota|policies`; Guardian allowlist + INR 0 quota + `UNTRUSTED_DATA` tagging + CORTEX task logging on tool/chat; central config validation on `/api/settings` | `tests/test_backend.py` (`AT-06`, `AT-08`, `AT-15`, `AT-16`) |
| Phase 3 routes | `/api/creator/pipeline`, `/api/creator/sponsors`, `/api/creator/concepts/analyze`, `/api/creator/media/prep|jobs`, `/api/creator/plan`, `/api/predict/risk` behind auth + CSRF | `tests/test_backend.py` |

## Known baseline issues

1. `grep` shell wrapper in this environment is broken (`-G: error while loading shared libraries`); use `rg` or Python for searching.
2. `sqlite3` CLI is not installed; use `python3 -c "import sqlite3..."`.
3. Piper TTS cold CLI spawn measured at 14.45 s for 4 words — fix in Phase 4.
4. Gemini Live WebSocket handshake, free-tier quota, Hindi/Hinglish latency, and combined daemon RSS are unmeasured — verify in Phase 4 before committing to it.
5. Android build requires GitHub Actions (local Termux lacks Android SDK).
6. `ffmpeg` is not installed in this Termux environment; `creator_ops.media_prep` prepares non-destructive commands and reports `ffmpeg_available: false` until it is installed.

## Next actions

1. Phase 4: `live_voice.py` Gemini Live adapter (after free-tier/latency verification), persistent Piper worker, pronunciation dictionary, per-stage latency telemetry, Android `ActivityGuardObserver`.
2. Keep pre-OAuth creator flow local (INR 0, strict `UNTRUSTED_DATA`); OAuth connectors arrive in Phase 8.
3. Phase 5: accessibility tree `Rect` bounds, annotation overlay, one-action-per-screen verify loop.
