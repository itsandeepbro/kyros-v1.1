# KYROS × ITACHI — Status

**As of:** 2026-12-24

## Current state

- Phase: **Phase 4 — Voice + Presence + real device tool calling** (backend verified; Android CI build pending)
- Branch: `feat/kyros-itachi-v2`
- Next: GitHub Actions APK build/install verification, then Phase 5 (Vision & execution overlay)

## Verified baseline

| Item | Result | Evidence |
| --- | --- | --- |
| `kyros-v1` tests | **OK** — `Ran 31 tests in 45.745s`, zero errors, zero `ResourceWarning`s | `python3 -m py_compile backend/*.py && node --check web/js/*.js && python3 -W error::ResourceWarning -m unittest discover -s tests -v` on 2026-12-22 (16 baseline + 4 Phase 2 AT + 6 Phase 3 + 2 Phase 4 AT-02/AT-05 + 3 Phase 4 follow-up fixes) |
| `kyros-v1` baseline revision | `c02bc24f53b75ff835f72b6e306953e2c9f1b399` | baseline before v2 work |
| `kyros-android` revision | `ddbcc60a599e8a9ea7e4c9afb277912a65b80480` | `git log -1` |
| SQLite DB | baseline tables + v2 tables (cortex, memory graph, guardian, usage ledger, creator pipeline/sponsors/media, predict runs/plans) | `data/kyros_v1.db` |
| Documentation | `docs/PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DESIGN_SYSTEM.md`, `ROADMAP.md`, `DECISIONS.md`, `STATUS.md` | `docs/` |
| Phase 2 routes | `/api/cortex/tasks`, `/api/cortex/tasks/<id>`, `/api/cortex/events`, `/api/memory/entities|links|commitments|search|export|import`, `/api/guardian/status|quota|policies`; Guardian allowlist + INR 0 quota + `UNTRUSTED_DATA` tagging + CORTEX task logging on tool/chat; central config validation on `/api/settings` | `tests/test_backend.py` (`AT-06`, `AT-08`, `AT-15`, `AT-16`) |
| Phase 3 routes | `/api/creator/pipeline`, `/api/creator/sponsors`, `/api/creator/concepts/analyze`, `/api/creator/media/prep|jobs`, `/api/creator/plan`, `/api/predict/risk` behind auth + CSRF | `tests/test_backend.py` |
| Phase 4 routes | `/api/voice/dictionary` (+ `/preview`), `/api/voice/guard`, `/api/voice/metrics`, `/api/voice/live/status|probe|turn`; guard enforced in `/api/tts`, `/api/voice/tts`, `/api/voice/live/turn`, `/api/hud/ask`; Android guard bridge posts `X-Kyros-Native` JSON | `tests/test_backend.py` (AT-02, AT-05) |
| Phase 4 follow-up fixes | Android compile fixes: `registerAudioRecordingCallback(callback, mainHandler)`, `AppOpsManager` usage-stats check (API 29+ `unsafeCheckOpNoThrow`), accessibility `openApp` with launch-intent success/failure; STT: anti-aliased 16 kHz WAV + DC/peak-RMS normalization, 350 ms pre-roll, zero-gain feedback path, no bare `/api/stt` auto-retry, Whisper prompt `Kyros.` with `-bs 2 -bo 2` + optional bounded `vosk-model-small-en-in-0.4` fallback; Gemini Live mode toggle + `/api/voice/live/turn` with 16 kHz PCM→24 kHz WAV, SQLite history, guard/quota, and local Whisper+LFM+Piper fallback; Needle 3 timer tool (`SET_TIMER`), deterministic timer/compound/`type ... in app` routing, human-readable non-JSON tool replies, anti-fabrication prompt rule | `tests/test_backend.py` (`test_phase4_fix_*`), `docs/STATUS.md` |
| Phase 4 device tool calling | **OK** — 34 backend tests pass (`test_hud_screen_read_and_chat_to_notes_chain_honest`, `test_realtime_accessibility_queue_context_parse_and_wait_roundtrip`, `test_deterministic_device_tools_messaging_results_and_formatters`, plus existing 31) | Accessibility queue now waits for structured Android results; live screen nodes refreshed and injected as UNTRUSTED SCREEN DATA for read/summarize/build flows; screen-to-notes chains `openAppLabel` + `typeText`; Needle parser covers calls/SMS/WhatsApp draft/open-app/search/type/find-scroll-click/global actions/compounds; formatters report executed/queued/timeout/failed honestly; native router maps backend tool calls and routes screen-context prompts to backend HUD; native Java compile sanity checked via `javac` (no Android SDK locally); GitHub Actions APK build run `51650286885` succeeded on Android commit `9526087` and APK copied to `/data/user/0/ai.antigem/files/home/kyros-debug.apk` + `/storage/emulated/0/Download/Kyros V1.apk` |
| Phase 4 measurements | Gemini Live probe 2026-12-22: `gemini-2.5-flash-native-audio-latest` HTTP 101 / `setupComplete` 425.7 ms (handshake 255.5 ms), free quota **not assumed**; Piper on-device: cold 3.82 s, warm cache hit 0.003 s, new text 3.31 s (baseline 14.45 s) | one bounded read-only probe + `synthesize_piper_tts` timing |

## Known baseline issues

1. `grep` shell wrapper in this environment is broken (`-G: error while loading shared libraries`); use `rg` or Python for searching.
2. `sqlite3` CLI is not installed; use `python3 -c "import sqlite3..."`.
3. Piper TTS cold CLI spawn baseline was 14.45 s for 4 words — Phase 4 persistent worker + WAV cache reduced measured cold to 3.82 s and warm cache hit to 0.003 s (new uncached text 3.31 s); the single-shot Piper CLI still reloads the model per novel sentence.
4. Gemini Live handshake verified on 2026-12-22 (HTTP 101, `setupComplete`, 425.7 ms latency for `gemini-2.5-flash-native-audio-latest`); free-tier quota is **not assumed** and remains gated on probe + GUARDIAN; `/api/voice/live/turn` falls back to local Whisper + LFM + Piper whenever Live is unavailable/deferred. Combined daemon RSS and live Hindi/Hinglish turn latency remain unmeasured (unit tests use a mocked Live session and mocked local fallback).
5. Android build requires GitHub Actions (local Termux lacks Android SDK).
6. `ffmpeg` is not installed in this Termux environment; `creator_ops.media_prep` prepares non-destructive commands and reports `ffmpeg_available: false` until it is installed.

## Next actions

1. Phase 5: accessibility tree `Rect` bounds, annotation overlay, one-action-per-screen verify loop.
2. Keep pre-OAuth creator flow local (INR 0, strict `UNTRUSTED_DATA`); OAuth connectors arrive in Phase 8.
3. Verify Android `ActivityGuardObserver` compiles in GitHub Actions CI and measure combined daemon RSS + live Hindi/Hinglish turn latency.
