# KYROS × ITACHI — Status

**As of:** 2026-12-21

## Current state

- Phase: **Phase 1 — Step 2 (Architecture, Design System & Roadmap Stop Gate)**
- Waiting for: **owner approval before modifying any source code**

## Verified baseline

| Item | Result | Evidence |
| --- | --- | --- |
| `kyros-v1` tests | **OK** — `Ran 16 tests in 20.983s` | `python3 -m unittest discover -s tests` on 2026-12-21 |
| `kyros-v1` revision | `c02bc24f53b75ff835f72b6e306953e2c9f1b399` | `git log -1` |
| `kyros-android` revision | `ddbcc60a599e8a9ea7e4c9afb277912a65b80480` | `git log -1` |
| SQLite DB | 21 tables; conversations 105, messages 487, study_chapters 81, providers 7, pending_approvals 23, audit_logs 191 | `data/kyros_v1.db` |
| Documentation | `docs/PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DESIGN_SYSTEM.md`, `ROADMAP.md`, `DECISIONS.md`, `STATUS.md` created | this commit |

## Known baseline issues

1. Non-fatal `ResourceWarning: unclosed database` in test run — fix in Phase 2.
2. `grep` shell wrapper in this environment is broken (`-G: error while loading shared libraries`); use `rg` or Python for searching.
3. `sqlite3` CLI is not installed; use `python3 -c "import sqlite3..."`.
4. Piper TTS cold CLI spawn measured at 14.45 s for 4 words — fix in Phase 4.
5. Gemini Live WebSocket handshake, free-tier quota, Hindi/Hinglish latency, and combined daemon RSS are unmeasured — verify in Phase 4 before committing to it.
6. Android build requires GitHub Actions (local Termux lacks Android SDK).

## Next actions after approval

1. Create backup branches/tags in both repos (`step3` baseline).
2. Fix SQLite connection warnings + add typed central config schema (`SettingsSchema`).
3. Implement Phase 2 modules: `guardian.py`, `cortex.py`, `memory_graph.py` + API routes + unit tests.
4. Commit milestone, update `TEST_REPORT.md` and `STATUS.md`.
