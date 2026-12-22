# KYROS × ITACHI — Status

**As of:** 2026-12-22

## Current state

- Phase: **Phase 4 — Voice + Presence — Functionally Verified** (backend; Android CI build pending)
- Branch: `feat/kyros-itachi-v2`
- Next: Phase 5 (Vision & execution overlay)

## Verified baseline

| Item | Result | Evidence |
| --- | --- | --- |
| `kyros-v1` tests | **OK** — `Ran 28 tests in 38.015s`, zero errors, zero `ResourceWarning`s | `python3 -m py_compile backend/*.py && node --check web/js/*.js && python3 -W error::ResourceWarning -m unittest discover -s tests -v` on 2026-12-22 (16 baseline + 4 Phase 2 AT + 6 Phase 3 + 2 Phase 4 AT-02/AT-05) |
| `kyros-v1` baseline revision | `c02bc24f53b75ff835f72b6e306953e2c9f1b399` | baseline before v2 work |
| `kyros-android` revision | `ddbcc60a599e8a9ea7e4c9afb277912a65b80480` | `git log -1` |
| SQLite DB | baseline tables + v2 tables (cortex, memory graph, guardian, usage ledger, creator pipeline/sponsors/media, predict runs/plans) | `data/kyros_v1.db` |
| Documentation | `docs/PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DESIGN_SYSTEM.md`, `ROADMAP.md`, `DECISIONS.md`, `STATUS.md` | `docs/` |
| Phase 2 routes | `/api/cortex/tasks`, `/api/cortex/tasks/<id>`, `/api/cortex/events`, `/api/memory/entities|links|commitments|search|export|import`, `/api/guardian/status|quota|policies`; Guardian allowlist + INR 0 quota + `UNTRUSTED_DATA` tagging + CORTEX task logging on tool/chat; central config validation on `/api/settings` | `tests/test_backend.py` (`AT-06`, `AT-08`, `AT-15`, `AT-16`) |
| Phase 3 routes | `/api/creator/pipeline`, `/api/creator/sponsors`, `/api/creator/concepts/analyze`, `/api/creator/media/prep|jobs`, `/api/creator/plan`, `/api/predict/risk` behind auth + CSRF | `tests/test_backend.py` |
| Phase 4 routes | `/api/voice/dictionary` (+ `/preview`), `/api/voice/guard`, `/api/voice/metrics`, `/api/voice/live/status|probe`; guard enforced in `/api/tts`, `/api/voice/tts`, `/api/hud/ask`; Android guard bridge posts `X-Kyros-Native` JSON | `tests/test_backend.py` (AT-02, AT-05) |
| Phase 4 measurements | Gemini Live probe 2026-12-22: `gemini-2.5-flash-native-audio-latest` HTTP 101 / `setupComplete` 425.7 ms (handshake 255.5 ms), free quota **not assumed**; Piper on-device: cold 3.82 s, warm cache hit 0.003 s, new text 3.31 s (baseline 14.45 s) | one bounded read-only probe + `synthesize_piper_tts` timing |

## Known baseline issues

1. `grep` shell wrapper in this environment is broken (`-G: error while loading shared libraries`); use `rg` or Python for searching.
2. `sqlite3` CLI is not installed; use `python3 -c "import sqlite3..."`.
3. Piper TTS cold CLI spawn baseline was 14.45 s for 4 words — Phase 4 persistent worker + WAV cache reduced measured cold to 3.82 s and warm cache hit to 0.003 s (new uncached text 3.31 s); the single-shot Piper CLI still reloads the model per novel sentence.
4. Gemini Live handshake verified on 2026-12-22 (HTTP 101, `setupComplete`, 425.7 ms latency for `gemini-2.5-flash-native-audio-latest`); free-tier quota is **not assumed** and remains gated on probe + GUARDIAN; combined daemon RSS and live Hindi/Hinglish turn latency remain unmeasured.
5. Android build requires GitHub Actions (local Termux lacks Android SDK).
6. `ffmpeg` is not installed in this Termux environment; `creator_ops.media_prep` prepares non-destructive commands and reports `ffmpeg_available: false` until it is installed.

## Next actions

1. Phase 5: accessibility tree `Rect` bounds, annotation overlay, one-action-per-screen verify loop.
2. Keep pre-OAuth creator flow local (INR 0, strict `UNTRUSTED_DATA`); OAuth connectors arrive in Phase 8.
3. Verify Android `ActivityGuardObserver` compiles in GitHub Actions CI and measure combined daemon RSS + live Hindi/Hinglish turn latency.
