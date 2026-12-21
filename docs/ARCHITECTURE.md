# KYROS × ITACHI — Architecture

**Baseline date:** 2026-12-21  
**Baseline revisions:** `kyros-v1` @ `c02bc24f53b75ff835f72b6e306953e2c9f1b399` (`main`), `kyros-android` @ `ddbcc60a599e8a9ea7e4c9afb277912a65b80480` (`main`)

## 1. Deployment topology

```
┌───────────────────────────────────────────────────────────────────────┐
│  Android phone (Redmi Note 9 Pro Max · Android 12 / SDK 31 · MIUI)  │
│                                                                       │
│  kyros-android APK (com.sandeep.kyros, minSdk 24 / targetSdk 34)   │
│  ┌──────────────────────┐  ┌──────────────────────────┐             │
│  │ MainActivity          │  │ KyrosOverlayService      │            │
│  │ (WebView → :8765)    │  │ (overlay WebView + pill) │            │
│  └──────────┬───────────┘  └────────────┬─────────────┘             │
│             │ KyrosNative / KyrosWebBridge│                          │
│  ┌──────────▼─────────────────────────────▼─────────────┐           │
│  │ KyrosAccessibilityService · NeedleToolRouter ·       │           │
│  │ ConversationProviderRouter · CallStateObserver ·     │           │
│  │ ShakeDetector · WakeReceiver · BootReceiver          │           │
│  └──────────────────────────┬────────────────────────────┘           │
│                             │ 127.0.0.1:8765 (loopback HTTP)         │
│  Termux (Python 3 stdlib) ─▼─────────────────────────────────────┐   │
│  ┌─────────────────────────────────────────────────────────────┐   │   │
│  │ backend/server.py  (HTTP API + SSE + static web/)         │   │   │
│  │   ├── cortex.py      task state machine, events, routing  │   │   │
│  │   ├── guardian.py    policy, approvals, audit, ₹0 quotas  │   │   │
│  │   ├── memory_graph.py FTS5 entity graph, commitments      │   │   │
│  │   ├── providers.py   Gemini / Anthropic / OpenAI-compat    │   │   │
│  │   ├── agents_tools.py tool catalog + invoke_tool + classify│  │   │
│  │   ├── needle_router.py → 127.0.0.1:8085 (cactus-needle)  │   │   │
│  │   ├── termux_bridge.py → :8086 whisper-server, Piper,     │   │   │
│  │   │                       Termux:API, SoX SFX             │   │   │
│  │   ├── automation.py / device_tools.py  (am start, intents)│  │   │
│  │   ├── creator_ops.py / predict.py / discipline.py         │   │   │
│  │   ├── study_importer.py / repo_yt_tools.py / web_search.py│  │   │
│  │   └── live_voice.py  Gemini Live WS adapter (optional)    │   │   │
│  └─────────────────────────────────────────────────────────────┘   │   │
│  SQLite data/kyros_v1.db (WAL) · secrets.json (0600) · .bridge_token  │
│  llama-server :8080 (LFM2.5-230M-Q4_K_M, 144 MiB)               │   │
│  kyros_live_wake.py (openWakeWord kyros.onnx → wake)             │   │
└───────────────────────────────────────────────────────────────────────┘   │
        └──────────── optional free cloud worker / PWA (Phase 8) ──────────┘
```

## 2. Existing modules (audited)

### `kyros-v1/backend`

| Module | Lines | Responsibility |
| --- | ---: | --- |
| `server.py` | 2432 | `ThreadingHTTPServer` on `127.0.0.1:8765`; `SessionManager` pairing/CSRF; `_dispatch` for `/api/*`; `_handle_chat_stream` SSE pipeline; `_execute_approved_record`; static `web/` + `/creations/`; HUD state; reminders |
| `database.py` | 1421 | `KyrosDatabase`, `connect()` context manager (WAL, `foreign_keys=ON`, `busy_timeout`), schema for 21 tables, settings, projects, conversations/messages, study, approvals, audit, providers/models, MCP, custom agents, contacts, backup |
| `config.py` | 294 | `PROJECT_ROOT`, `DATA_DIR`, `DB_PATH`, `SecretStore`, `redact_secrets`, `validate_endpoint_url`, `parse_workspace_roots`, `resolve_safe_path`, `RuntimeConfig` |
| `providers.py` | 793 | `optimize_prompt_and_route`, `stream_gemini_chat`, `stream_anthropic_chat`, `stream_openai_compat_chat`, `stream_provider_chat`, model fetch/readiness |
| `agents_tools.py` | 981 | Tool catalog (`device_telemetry`, `web_search`, `artemis_*`, `termux_*`, `workspace_ls`, `git_*`, `study_summary`, `run_tests`, `delete_file`…), `invoke_tool`, `classify_chat_command` |
| `needle_router.py` | 596 | Deterministic fast path + HTTP service on `127.0.0.1:8085` (LFM fallback `_query_lfm_fallback`) |
| `termux_bridge.py` | 1049 | Allowlisted Termux commands, `whisper-cli`/`whisper-server`, Piper TTS + SoX SFX (`wake`, `thinking`, `done`, `error`), Termux:API wrappers, device telemetry |
| `automation.py` | 841 | Installed apps, `am start`, deep links, UI hierarchy parsing, multi-app launch, Needle 3 route |
| `device_tools.py` | 594 | Flashlight, brightness, volume, vibrate, battery, sensors, photo, SMS, call, contacts, GPS, clipboard, notification, app open, Antigem command forwards |
| `multi_agent.py` | 181 | Bounded worker swarm |
| `mcp_client.py` | 410 | MCP over streamable HTTP, legacy SSE, raw HTTP/TCP, stdio |
| `repo_yt_tools.py` | 517 | Git status/commit/push and YouTube channel/video logging + public API fetch |
| `study_importer.py` | 428 | Read-only external `study.db` inspect/import |
| `web_search.py` | 277 | DuckDuckGo, Wikipedia, SearXNG, Brave, Tavily, Serper |
| `creations.py` | 124 | Saves AI-generated HTML into `/creations/` (sandboxed) |
| `gemini_client.py` | 55 | Model listing |

SQLite tables (live DB, 2026-12-21): `audit_logs` (191), `contacts` (1), `conversations` (105), `custom_agents` (1), `import_logs` (0), `mcp_servers` (0), `messages` (487), `pending_approvals` (23), `projects` (1), `provider_models` (33), `providers` (7), `settings` (18), `study_chapters` (81), `study_questions` (0), `study_reminders` (0), `study_subjects` (19), `study_tasks` (2), `study_tests` (3), `yt_channels` (0), `yt_videos` (0).

### `kyros-android/app/src/main/java/com/sandeep/kyros`

| Class | Lines | Responsibility | Gap |
| --- | ---: | --- | --- |
| `KyrosOverlayService.java` | 1119 | Foreground service (`specialUse`), overlay `WebView` card (`kyros_popup.html`), pill, neon border, drag, shake, call pause, HUD poll, `OverlayBridge` JS interface | No dedicated annotation layer; no usage-stats/recording/DND observers |
| `KyrosAccessibilityService.java` | 740 | Polls `/api/accessibility/pending`, executes click/type/swipe/scroll/macro, WhatsApp call flows, posts `/api/accessibility/context` and `/result` | No visual annotation/cursor overlay; no `Rect` bounds in context |
| `NeedleToolRouter.java` | 1186 | Native hybrid tool routing (direct device actions + provider) | — |
| `ConversationProviderRouter.java` | 549 | Online/offline provider conversation routing | — |
| `MainActivity.java` | 462 | WebView of `http://127.0.0.1:8765/`, runtime permissions, `KyrosNativeBridge` | — |
| `KyrosPopupActivity.java` | 379 | Translucent fallback popup WebView | — |
| `CallDispatcher.java` | 324 | Call intents | — |
| `KyrosWebBridge.java` | 183 | Injected JS bridge for HUD card (`KyrosNativeResult`, confirm bar) | — |
| `CallStateObserver.java` | 179 | Telephony call state + `MODE_IN_CALL`/`MODE_RINGTONE` (ignores `MODE_IN_COMMUNICATION`) | No recording/DND/game detection |
| `KyrosPrefs.java` | 147 | SharedPreferences for provider routing, endpoints, confirmation gates | Does not mirror Full config |
| `ShakeDetector.java` | 131 | Accelerometer shake emergency trigger | — |
| `ContactResolver.java` | 132 | Contact lookup | — |
| `KyrosRuntime.java` | 87 | Process-wide flags + `OrbState` listeners | — |
| `WakeReceiver.java` | 93 | `com.sandeep.kyros.WAKE` broadcast | — |
| `KyrosHttp.java` | 136 | Loopback HTTP helper | — |
| `OrbState.java` | 40 | `IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `EXECUTING` | — |
| `BootReceiver.java` | 36 | `BOOT_COMPLETED`, `QUICKBOOT_POWERON`, `MY_PACKAGE_REPLACED` | — |

Manifest permissions today: `INTERNET`, `ACCESS_NETWORK_STATE`, `RECORD_AUDIO`, `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_SPECIAL_USE`, `RECEIVE_BOOT_COMPLETED`, `SYSTEM_ALERT_WINDOW`, `POST_NOTIFICATIONS`, `WAKE_LOCK`, `CALL_PHONE`, `READ_CONTACTS`, `READ_PHONE_STATE`, `VIBRATE`, `MODIFY_AUDIO_SETTINGS`, `HIGH_SAMPLING_RATE_SENSORS`.

### `kyros-v1/web`

`index.html` (421) 4-tab shell (`Home`, `Chat`, `Study`, `More`) with sheets (`unlockSheet`, `approvalSheet`, `historySheet`, `inspectorSheet`); `mini.html` (786) overlay HUD; `css/liquid-glass.css` (400); JS modules `api.js`, `approval.js`, `chat.js`, `main.js`, `more.js`, `nav.js`, `orb.js`, `study.js`, `voice.js`.

## 3. Target module architecture (new)

```
kyros-v1/backend/
  config.py           + SettingsSchema (typed defaults/validation for all central config keys)
  guardian.py         NEW  UNTRUSTED_DATA wrappers, server-side policy engine, quota ledger, approval scopes, audit helpers
  cortex.py           NEW  CortexEngine: cortex_tasks state machine, events, debounce, fast/deep routing, TaskRecord
  memory_graph.py     NEW  memory_entities / memory_links / memory_commitments / memory_corrections + FTS5 + import/export
  creator_ops.py      NEW  11-stage creator pipeline, sponsors, invoices vs payments, planner
  predict.py          NEW  deadline risk, workload estimation, alternative schedules
  discipline.py       NEW  schedule-aware focus evaluation + reversible intervention decisions
  live_voice.py       NEW  Gemini Live BidiGenerateContent WS adapter (only if free tier verified)
  cloud_sync.py       NEW  encrypted idempotent sync for optional cloud worker
  server.py           + /api/cortex/*, /api/memory/*, /api/guardian/*, /api/creator/*, /api/discipline/*
kyros-android/app/src/main/java/com/sandeep/kyros/
  UsageStatsHelper.java          NEW  PACKAGE_USAGE_STATS foreground app checks
  ActivityGuardObserver.java     NEW  AudioRecordingCallback + DND + UsageStats → Recording/Meeting/Gaming/Call
  KyrosAnnotationOverlay.java    NEW  click-through Canvas overlay: cursor ring, arrows, numbered callouts, boxes
  PermissionDashboardActivity.java NEW owner-enabled permission dashboard with one-tap Pause / E-Stop
  KyrosAccessibilityService.java + Rect bounds in tree, per-step re-observe
  KyrosOverlayService.java       + foreground service types, overlay layer coordination
```

## 4. Request / task data flow

```
User input (Web UI / Overlay / Voice / Event)
  → server.py ──► cortex.create_task(objective, trigger, path)
  → guardian.classify_route() → "fast" if classify_chat_command / needle fast path matches, else "deep"
  → FAST: invoke_tool (deterministic) → cortex record evidence → SUCCEEDED
  → DEEP: providers.stream_provider_chat (Gemini / Anthropic / OpenAI-compat / local LFM)
            with guardian.quota check and UNTRUSTED_DATA wrapping of tool/web content
  → approval needed? → pending_approvals (scoped token) → WAITING_FOR_APPROVAL
  → tool results → cortex.verify() → SUCCEEDED | FAILED | BLOCKED
  → audit_logs (category, action, target, status, detail, created_at)
  → Android bridge: SSE events + /api/accessibility/pending + /api/hud/state
```

## 5. Bridge protocol (`127.0.0.1:8765`)

- **Auth:** `/api/auth/status`, `/api/auth/pair` (pairing code → cookie + CSRF token), `/api/auth/logout`; or `Authorization: Bearer <data/.bridge_token>`.
- **Existing endpoints:** `/api/health`, `/api/device`, `/api/briefing`, `/api/settings`, `/api/secrets/status`, `/api/secrets`, `/api/backup`, `/api/projects`, `/api/conversations`, `/api/chat/stream` (SSE), `/api/providers`, `/api/search`, `/api/voice/status`, `/api/voice/stt`, `/api/stt`, `/api/tts`, `/api/tts/stop`, `/api/voice/tts`, `/api/automation/apps`, `/api/automation/hierarchy`, `/api/device-action`, `/api/mcp`, `/api/agents`, `/api/models`, `/api/tools`, `/api/tools/run`, `/api/termux/exec`, `/api/study/*`, `/api/audit`, `/api/sfx`, `/api/hud/state`, `/api/hud/toggle`, `/api/hud/ask`, `/api/accessibility/pending`, `/api/accessibility/context`, `/api/accessibility/result`, `/api/accessibility/queue`.
- **Planned endpoints:** `/api/cortex/tasks`, `/api/cortex/tasks/<id>`, `/api/cortex/events`, `/api/memory/entities`, `/api/memory/links`, `/api/memory/commitments`, `/api/memory/search`, `/api/memory/export`, `/api/memory/import`, `/api/guardian/status`, `/api/guardian/quota`, `/api/guardian/policies`, `/api/creator/pipeline`, `/api/creator/sponsors`, `/api/creator/plan`, `/api/predict/risk`, `/api/discipline/status`, `/api/discipline/evaluate`, `/api/design/tokens`.
- **SSE events:** `meta`, `delta`, `tool`, `approval`, `done` (existing); planned `task` (`TaskRecord`); `orb` (`OrbState`, optical mode); `cursor` (annotation target); `alert`.
- **Security:** loopback-only; `Origin`/`Host` checks; `X-KYROS-CSRF` on mutating calls; CSP + no-store headers; `/creations/` sandboxed static serving; secrets never in responses.

## 6. Technology decisions

| Area | Choice | Reason |
| --- | --- | --- |
| Backend | Python 3 stdlib `http.server` + `sqlite3` | Already working, zero pip dependencies in Termux, easy testing. |
| Storage | SQLite (WAL) + FTS5 | Existing DB, offline, supports FTS5 hybrid search; no external graph DB needed. |
| Web UI | Vanilla ES modules + Canvas + CSS | Existing, lightweight on 6 GB phone, no Node build required. |
| Android | Java 17, `compileSdk/targetSdk 34`, `minSdk 24`, only `appcompat:1.6.1` | Existing Gradle project; CI builds APK because local Termux lacks Android SDK. |
| Offline LLM | `LFM2.5-230M-Q4_K_M.gguf` via `llama-server :8080` | Measured `pp128 = 63.53 tok/s`, `tg32 = 18.27 tok/s`, peak RSS 335.4 MB. `Spark-X2.6-4B-Q4_0` measured 3.26 tok/s and swaps; `Spark-X2.6-4B-Q4_K_M` corrupted. |
| STT | `whisper-server :8086` (`ggml-tiny.en-q5_1.bin`) | 2.06 s cold / 120.8 MB RSS with `whisper-cli`; resident server avoids reload. |
| Wake word | `openWakeWord` (`kyros.onnx`, 0.4 MB) | 1,239 ms init, 6.2 ms per 80 ms frame, 104.4 MB RSS. |
| TTS | Piper (`en_GB-alan-medium.onnx`) | Cold CLI spawn measured **14.45 s** for 4 words — to be fixed by persistent worker / pre-cached WAVs. |
| Device control | Deterministic classifier → Needle 3 (:8085) → Android Intents → Accessibility → Vision | Matches priority cascade in master brief. |
| Skills | `saadkamal/opensky` MIT patterns only; `KenKaiii/Roamies` AGPLv3 clean-room ideas only | License compliance register. |

## 7. Security & privacy boundaries

- **Secrets:** `SecretStore` allowed keys only (`gemini_api_key`, `openai_api_key`, `search_api_key`, `youtube_api_key`, `provider:*`, `mcp:*`); status returns configured/source/last-4 hint only.
- **Untrusted data:** all web search, email, document, OCR, MCP outputs wrapped as data in prompts; tool allowlists enforced in `guardian.py` independent of model output.
- **Budget:** every provider call checked against the quota ledger; exhausted quota degrades gracefully (local LFM or clear notice) with zero silent spend.
- **Approvals:** scoped, parameter-bound; sensitive params change invalidates approval.
- **Audit:** every tool action, approval decision, and provider call is written to `audit_logs`.
- **Android:** runtime permissions requested only in context; `PACKAGE_USAGE_STATS` and Accessibility are owner-enabled via system settings; `MediaProjection` opt-in only; `FLAG_SECURE` respected; emergency stop via shake or overlay button independent of cloud inference.
