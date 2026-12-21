# KYROS × ITACHI — Project Specification

**Version:** 2.0 (Android + Termux)  
**Baseline date:** 2026-12-21  
**Baseline spec:** `/data/user/0/ai.antigem/files/home/.antigem/uploads/7f96412e76b848a8/MASTER_PROMPT_Professional.txt` (read-only, Sections 01–29)  
**Requirement matrix:** `/data/user/0/ai.antigem/files/home/.gemini/antigravity-cli/brain/81ba2734-9879-4c9e-bfd3-d4722f52282c/requirement_implementation_matrix.md`

---

## 1. Product identity

- **KYROS** is the primary product, app identity, launcher, and 4-tab primary navigation: `Home`, `Chat`, `Study`, `More`. Never add `Activity Log` or `Files` as bottom tabs.
- **ITACHI** is an advanced, switchable **Intelligence, Visual & Execution Mode** inside KYROS. It activates only on genuine Deep Path reasoning or multi-system execution, never as a cosmetic toggle.
- Primary runtime: Termux on the owner's Android phone (`Redmi Note 9 Pro Max`, Android 12 / SDK 31, MIUI V140, `arm64-v8a`, ~5.45 GiB RAM, ~1.65 GiB `MemAvailable`, 4 GiB swap, 4.58 GB free in `/home`).
- The desktop Windows form of the master brief maps to Android-native equivalents; nothing is silently dropped (see `ROADMAP.md` mapping table).

## 2. Hard constraints

| Constraint | Value | Enforcement |
| --- | --- | --- |
| Additional spending | `INR 0` | `backend/guardian.py` quota ledger + provider gate; no paid APIs, VPS, tiers, TTS/STT, or billing |
| Bind address | `127.0.0.1` | `backend/config.py::BIND_HOST`; server never binds `0.0.0.0` |
| Auth | Pairing code → `HttpOnly; SameSite=Strict` cookie + `X-KYROS-CSRF`, or `Bearer` token from `data/.bridge_token` | `backend/server.py::SessionManager` |
| Secrets | Backend-only `data/secrets.json` (`0600`) or env; never in JS, SharedPreferences via JS bridge, logs, backups, screenshots, Git | `config.py::SecretStore`, `redact_secrets`, `SENSITIVE_NAME_RE` |
| Allowed repos | `~/kyros-v1`, `~/kyros-android` (plus `~/start_kyros.sh`, `~/stop_kyros.sh`, `~/kyros_live_wake.py` only when directly required) | Directory boundary rule |
| Forbidden targets | `auto-shorts`, `~/projects`, `kyros-neon-ui`, `~/kyros.onnx`, `~/kyros_commands.json`, `~/board_command_center/tracker.py`, `~/board_command_center/boards.db` | Directory boundary rule |
| Privilege | No `su`, `adb`, or `rish` without explicit owner command | Runtime rule |
| Shell access | Allowlisted commands, `shell=False`, resolved inside approved workspace roots | `config.py::resolve_safe_path`, `termux_bridge.py::inspect_command_plan` |
| Approvals | Explicit modal for destructive/mutating actions; invalidated when parameters change; already-covered approvals are not re-asked | `database.py::create_approval` / `consume_approval`, `server.py` |
| Untrusted data | Mail, web, documents, OCR, MCP output, AI exports cannot grant permissions or change budget | `backend/guardian.py` `UNTRUSTED_DATA` boundary |

## 3. Central validated configuration

Stored in `settings` (SQLite `data/kyros_v1.db`) with typed validation in `backend/config.py` (`RuntimeConfig` / `SettingsSchema`) and mirrored where needed in `KyrosPrefs.java`.

| Key | Default |
| --- | --- |
| `OWNER_TIMEZONE` | `Asia/Kolkata` |
| `PERSONAL_TIME` | `13:00-15:00` |
| `WORK_PREPARATION_TIME` | `14:50` |
| `WORK_START` | `15:00` |
| `FOCUS_REVIEW_TIME` | `15:10` |
| `UPLOAD_CADENCE_DAYS` | `3` |
| `ADDITIONAL_SPENDING_LIMIT` | `INR 0` |
| `AUTONOMY_MODE` | `Observer` \| `Balanced` \| `Autonomous` |
| `DISCIPLINE_MODE` | `Disabled` \| `Gentle` \| `Contextual` \| `Authorized Enforcement` |
| `RESOURCE_PROFILE` | `Eco` \| `Balanced` \| `Performance` \| `Gaming` \| `Recording` |
| `EXECUTION_PROFILE` | `Interactive` \| `Overnight` |

## 4. Operating loop

`OBSERVE -> UNDERSTAND -> PREDICT -> PLAN -> AUTHORIZE -> ACT -> VERIFY -> LEARN`

Task lifecycle (persisted in `cortex_tasks`):

`QUEUED -> PLANNED -> WAITING_FOR_APPROVAL -> RUNNING -> VERIFYING -> SUCCEEDED`  
plus terminal/exception states: `BLOCKED`, `FAILED`, `CANCELLED`.

Every task record carries: `task_id`, `correlation_id`, `objective`, `trigger`, `owner`, `priority`, `path` (`fast` \| `deep`), `inputs` (source, freshness, confidence), `preconditions`, `allowed_tools`, `data_scope`, `requires_approval`, `idempotency_key`, `timeout_sec`, `retry_limit`, `cost_estimate_inr`, `verification_method`, `evidence`, `cancellation_state`, `result`, `errors`, `recovery`, `next_steps`.

## 5. Functional scope

1. **CORTEX** (`backend/cortex.py`) — task engine, event bus with debounce, fast/deep routing, deadlines/reminders, config.
2. **MEMORY** (`backend/memory_graph.py`, `database.py`) — relational entities/links/commitments/corrections + SQLite FTS5 hybrid retrieval; metadata `source`, `timestamp`, `timezone`, `confidence`, `confirmation_status` (`confirmed` \| `extracted_suggestion` \| `estimate`), `supersedes_id`; inspect/edit/delete/export; honest ChatGPT/Claude export importer.
3. **GUARDIAN** (`backend/guardian.py`) — `UNTRUSTED_DATA` isolation, tool/parameter allowlists server-side, scoped reusable approvals, audit ledger, INR 0 quota ledger, emergency stop.
4. **Bridge** — authenticated loopback HTTP/event channel on `127.0.0.1:8765` pushing `TaskRecord`, `OrbState`, cursor/annotation targets, alerts, audio state, approvals to `kyros-android`.
5. **Native Android** (`kyros-android`) — MIUI lifecycle hardening (`KyrosOverlayService`, `BootReceiver`), owner-enabled permission dashboard, call/recording/DND/game protection, native `WindowManager` overlays, annotation overlay, Gradle CI APK.
6. **Design system** — Midnight Glass & Electric Cyan default; switchable ITACHI Optical Mode (ice-white/graphite + Sharingan crimson `#E11D48`); restrained motion; optical core 3-tomoe Sharingan → Itachi 3-blade Mangekyo only on genuine deep path.
7. **Contextual modes** — `Ambient`, `Conversation`, `Knowledge`, `Execution`, `Mission`, `Focus`, `Research`, `Control Center`; schema-validated visual cards; AI-generated HTML sandboxed under `/creations/`.
8. **Voice** — Gemini Live (if free tier verified) + local `openWakeWord` (`kyros.onnx`), `whisper-server :8086`, Piper TTS optimized beyond the measured 14.45 s cold spawn; Hinglish pronunciation dictionary; p50/p95 per-stage telemetry.
9. **Vision & Verification** — Intents/APIs → `KyrosAccessibilityService` tree + `Rect` → opt-in `MediaProjection` + OCR/vision; one action per observation; `KyrosAnnotationOverlay` visual cursor/callouts; `FLAG_SECURE` respected.
10. **Creator ecosystem** (`backend/creator_ops.py`, `backend/predict.py`, built before OAuth) — 11-stage pipeline, sponsor/invoice-vs-payment ledger, daily planner, delay risk, cross-niche concept analysis, nondestructive ffmpeg prep.
11. **Study intelligence** — existing Study DB (`chapters`, `tasks`, `revisions`, `tests`) + planner + local indexed file retrieval.
12. **Discipline** (`UsageStatsHelper.java`, `backend/discipline.py`) — `13:00–15:00` protection, `14:50` prep, `15:00` briefing, `15:10` distraction evaluation; modes `Disabled`/`Gentle`/`Contextual`/`Authorized Enforcement`; recording/call protection; instant override.
13. **Integrations** (after Creator DB) — Gmail (read + draft only), Calendar, Drive, Sheets, YouTube Data v3 + Analytics, GitHub; free-tier OAuth2 with honest status/scope/quota; optional free cloud worker + `cloud_sync.py` + PWA `manifest.json`/service worker.

## 6. Acceptance

The `AT-01 .. AT-19` matrix from the master brief is maintained as executable checks in `TEST_REPORT.md`. A feature is **DONE** only when implemented, integrated, tested in the target environment, permission-checked, recoverable, acceptably performant, and documented with limitations. Mock responses, static screenshots, and unexecuted tests never establish completion.
