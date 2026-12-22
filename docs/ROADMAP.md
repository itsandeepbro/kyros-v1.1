# KYROS × ITACHI — Roadmap

**Baseline date:** 2026-12-21  
**Status vocabulary:** `Not Started`, `In Development`, `Prototype`, `Implemented`, `Functionally Verified`, `Blocked`, `Requires Authorization`.

## Baseline (verified 2026-12-21)

- `kyros-v1` @ `c02bc24` — 17,188 lines across backend/web/tests; `python3 -m unittest discover -s tests` → **Ran 16 tests in 20.983s, OK**.
- `kyros-android` @ `ddbcc60` — 5,923 lines Java; CI `.github/workflows/build-apk.yml` builds debug APK on GitHub Actions (local Termux has no Android SDK).
- Existing capabilities: pairing/CSRF auth, secret vault, multi-provider streaming (Gemini/Anthropic/OpenAI-compat), Needle 3 fast path, Termux/API + Artemis automation, Study Command Center, MCP client, projects/conversations, approvals, audit log, overlay HUD, accessibility service, shake detector, call observer, offline LFM2.5-230M, whisper-server, Piper TTS.

## Delivery phases

| Phase | Milestone | Status | Key deliverables |
| --- | --- | --- | --- |
| 0 | Audit & baseline | **Functionally Verified** | Environment snapshot, architecture audit, design direction, baseline tests. |
| 1 | Architecture & docs (Stop Gate) | **In Development** | `docs/` set, owner approval, git backup branch/tag. |
| 2 | Core backend: CORTEX + MEMORY + GUARDIAN | **Functionally Verified** | `cortex.py` task state machine (`cortex_tasks`, events, idempotency, fast/deep routing), `memory_graph.py` FTS5 entities/links/commitments/corrections + search/export/import, `guardian.py` (`UNTRUSTED_DATA`, policy allowlist, ₹0 quota ledger, scoped approvals, redacted audit), wired in `server.py` (`/api/cortex/*`, `/api/memory/*`, `/api/guardian/*`, guarded tool/chat execution, central config validation on `/api/settings`), SQLite `ResourceWarning`s fixed, AT-06/08/15/16 tests. |
| 3 | Creator ecosystem & predict (before OAuth) | **Functionally Verified** | `creator_ops.py` (11-stage pipeline linked to SQLite + MemoryGraph, sponsor deliverables separating invoiced/promised/expected from evidence-backed paid, concept analyzer with no guaranteed views, nondestructive ffmpeg media-prep wrapper), `predict.py` (workload/deadline risk, conflict detection for 13:00–15:00 personal window + 15:00 work block + `UPLOAD_CADENCE_DAYS`, measured duration learning, realistic daily plan), `/api/creator/*` + `/api/predict/risk` routes behind auth/CSRF, tests. |
| 4 | Voice + presence | **Functionally Verified** (backend; Android source pending CI build) | `live_voice.py` stdlib WS Gemini Live adapter (16 kHz up / 24 kHz down, barge-in, idle/goodbye auto-close, Guardian quota gate, fallback to local `whisper-server :8086` + Piper); empirical bounded probe on 2026-12-22: `gemini-2.5-flash-native-audio-latest` HTTP 101, `setupComplete` true, handshake 255.5 ms, setup latency 425.7 ms, free quota not assumed (`handshake_ok_quota_not_assumed`); `termux_bridge.py` persistent single Piper worker + sentence-chunk queue + memory/disk WAV cache + pronunciation/Hinglish normalization: measured on-device cold 3.82 s, warm cache hit 0.003 s, new text 3.31 s (baseline 14.45 s); `voice_ops.py` + `/api/voice/dictionary|guard|metrics|live/*` wired into `/api/tts`, `/api/voice/tts`, `/api/hud/ask`; `web/js/voice.js` barge-in stop (180 ms budget) + guard/telemetry hooks; Android `ActivityGuardObserver` (call/recording/DND/gaming, `MODE_IN_COMMUNICATION` excluded) wired into `CallStateObserver` + `KyrosOverlayService` + `KyrosRuntime`; AT-02/AT-05 tests (28 total OK, zero ResourceWarnings). |
| 5 | Vision & execution overlay | Not Started | Accessibility tree `Rect` bounds, `KyrosAnnotationOverlay` click-through cursor/arrows/numbered callouts, one-action-per-screen verify loop, opt-in `MediaProjection`, workflow learner. |
| 6 | Premium UI/UX + ITACHI mode | Not Started | Midnight Glass & Electric Cyan default, ITACHI Optical Mode, Sharingan → Mangekyo optical core morph, contextual modes, typed visual cards, soundscape, `sfx.js`. |
| 7 | Discipline + Android hardening | Not Started | `UsageStatsHelper.java`, `PermissionDashboardActivity.java`, `discipline.py`, schedule-aware interventions, MIUI autostart/battery onboarding, Foreground service types, EMERGENCY stop. |
| 8 | Integrations, cloud worker, PWA | Not Started | Free-tier OAuth2 connectors (Gmail read/draft, Calendar, Drive, Sheets, YouTube, GitHub) with honest status; `cloud_sync.py`; optional free scheduled worker; installable PWA manifest. |
| 9 | Hardening & acceptance | Not Started | `AT-01..AT-19` verification, security review, performance profiling, docs, `TEST_REPORT.md`. |

## Master brief → Android mapping (no requirement dropped)

| Master brief | Android-native realization |
| --- | --- |
| Windows desktop app (Sec 03/11) | Termux Python backend + native Android overlay + WebView UI; CI-built APK. |
| `GetForegroundWindow()` (Sec 10) | `UsageStatsManager` (`PACKAGE_USAGE_STATS`, owner-enabled) + media playback + `ActivityGuardObserver`. |
| Windows computer use (Sec 11) | Intents → `KyrosAccessibilityService` tree + `Rect` bounds + gesture dispatch → opt-in `MediaProjection` + OCR/Vision; `KyrosAnnotationOverlay` visual cursor/callouts; `FLAG_SECURE` respected. |
| Windows transparent composition (Sec 16) | `WindowManager` `TYPE_APPLICATION_OVERLAY` + translucent overlay layers (`mini`, `card`, `big`, `cursor`, `annotation`). |
| Desktop NLE/Remotion (Sec 12) | Termux `ffmpeg` nondestructive prep + Android SAF workspace + versioned semantic workflow macros. |
| Windows shutdown (Sec 28) | Safe Termux milestone + WAL checkpoint + `stop_kyros.sh` + `termux-wake-unlock`; hardware power-off not attempted. |

All new work is inside `kyros-v1` and `kyros-android` (plus `~/start_kyros.sh`, `~/stop_kyros.sh`, `~/kyros_live_wake.py` only when directly required).
