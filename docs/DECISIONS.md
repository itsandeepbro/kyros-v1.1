# KYROS × ITACHI — Decision Log

| ID | Date | Decision | Reason | Rejected alternatives |
| --- | --- | --- | --- | --- |
| D-01 | 2026-12-21 | KYROS remains the primary product with 4 tabs (`Home`, `Chat`, `Study`, `More`); ITACHI is a switchable mode inside it. | Explicit owner product identity; preserves existing UI structure. | Separate ITACHI app; adding Activity Log/Files tabs. |
| D-02 | 2026-12-21 | Backend stays Python 3 stdlib (`http.server`, `sqlite3`, `urllib`) with zero pip dependencies. | Works in Termux today, tests run locally, minimal disk. | FastAPI/uvicorn (extra deps), Node server (no Node build needed). |
| D-03 | 2026-12-21 | Memory uses SQLite relational tables + FTS5 rather than a dedicated graph database. | Requirement says dedicated graph DB is optional; connected entities + reliable retrieval required; existing DB is SQLite. | Neo4j / external vector DB (RAM, cost, complexity). |
| D-04 | 2026-12-21 | `optimize_prompt_and_route`’s existing `DEEP_REASONING_RE` / `HEAVY_CREATION_RE` / long-message heuristic is the backend basis for `path = "deep"`; deterministic `classify_chat_command` / Needle fast path = `"fast"`. | Reuses current routing behavior so ITACHI optical mode reflects real routing. | Purely cosmetic toggle. |
| D-05 | 2026-12-21 | OFFLINE default LLM is `LFM2.5-230M-Q4_K_M.gguf`; `Spark-X2.6-4B` is excluded. | Measured 18.27 tok/s / 335 MB RSS vs 3.26 tok/s + swapping; Q4_K_M file corrupted. | Spark-4B default. |
| D-06 | 2026-12-21 | Gemini Live is gated behind empirical free-tier/quota/latency verification; local wake + whisper-server + Piper remains fallback. | INR 0 budget; unmeasured quotas; honest capability reporting. | Assuming free tier works. |
| D-07 | 2026-12-21 | `saadkamal/opensky` (MIT) patterns may be adapted; `KenKaiii/Roamies` (AGPL-3.0-only) is clean-room inspiration only; no code or `.pcm` assets copied. | License compliance verified in Phase 0. | Copying AGPL code. |
| D-08 | 2026-12-21 | `INR 0` spending limit enforced through a persistent quota ledger and provider gate; no silent overage. | Hard owner constraint; free tiers may exhaust. | Pay-as-you-go fallback. |
| D-09 | 2026-12-21 | Use `rg`/Python instead of `grep`/`sqlite3` CLI in this Termux environment. | Shell `grep` function fails with `-G: error while loading shared libraries`; no `sqlite3` binary. | — |
| D-10 | 2026-12-21 | Docs live in `kyros-v1/docs/` and are committed at phase boundaries. | Continuity across milestones; avoids repeating context. | Keeping plans chat-only. |
