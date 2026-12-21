"""Multi-Agent Working Team & Parallel Task Orchestrator for KYROS."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SecretStore
from .database import KyrosDatabase
from .providers import provider_readiness, stream_provider_chat
from .repo_yt_tools import get_repo_status, yt_list_stats
from .termux_bridge import get_device_telemetry
from .web_search import run_web_search


def _collect_agent_grounding(
    goal: str,
    db: KyrosDatabase,
    secrets: SecretStore,
    roots: List[Path],
) -> Dict[str, Any]:
    """Run read-only helper checks in parallel when relevant to the user's goal."""
    low = (goal or "").lower()
    tasks: Dict[str, Any] = {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {}
        if any(k in low for k in ("device", "ram", "storage", "battery", "phone", "system", "health")):
            futs["device"] = pool.submit(get_device_telemetry, roots[0] if roots else None)
        if any(k in low for k in ("study", "exam", "revision", "chapter", "syllabus", "task")):
            futs["study"] = pool.submit(db.get_study_overview, str(db.get_all_settings().get("study_class") or "10"))
        if any(k in low for k in ("git", "repo", "code", "commit", "kyros", "project", "file")):
            futs["repo"] = pool.submit(get_repo_status)
        if any(k in low for k in ("yt", "youtube", "channel", "views", "viral", "clip")):
            futs["youtube"] = pool.submit(yt_list_stats, db.db_path, secrets.get_key("youtube_api_key"))
        if any(k in low for k in ("latest", "news", "search", "web", "online", "2026", "compare", "research")):
            futs["web"] = pool.submit(run_web_search, goal, "auto", "", secrets.get_key("search_api_key"), 3)

        for name, fut in futs.items():
            try:
                tasks[name] = fut.result(timeout=10.0)
            except Exception as exc:  # noqa: BLE001
                tasks[name] = {"error": str(exc)}
    return tasks


def _select_ready_provider(db: KyrosDatabase, secrets: SecretStore) -> Optional[Dict[str, Any]]:
    settings = db.get_all_settings()
    active_pid = str(settings.get("active_provider") or "gemini")
    candidates = [db.get_provider(active_pid), db.get_provider("gemini"), db.get_provider("local-lfm")]
    seen = set()
    for p in candidates:
        if not p or p["id"] in seen:
            continue
        seen.add(p["id"])
        ok, _ = provider_readiness(p, secrets)
        if ok:
            return {
                "provider": p,
                "api_key": secrets.get_provider_key(p["id"]),
                "model": str(settings.get("active_model") or "LFM2.5-230M-Q4_K_M.gguf")
                if p["id"] == active_pid
                else ("gemini-3.5-flash-lite" if p["id"] == "gemini" else "LFM2.5-230M-Q4_K_M.gguf"),
            }
    return None


def _run_worker_llm(
    worker: Dict[str, str],
    goal: str,
    context_summary: str,
    prov_info: Dict[str, Any],
) -> Dict[str, str]:
    sys_msg = (
        f"You are {worker['name']} ({worker['role']}), part of KYROS's multi-agent team working for Mr. Sandeep Kumar. "
        f"{worker['instruction']} Be ultra-concise (max 4 bullet points or short paragraphs)."
    )
    user_msg = f"Goal: {goal}\n\nShared Live Context:\n{context_summary}" if context_summary else f"Goal: {goal}"
    chunks: List[str] = []
    err = ""
    for ev in stream_provider_chat(
        provider=prov_info["provider"],
        api_key=prov_info["api_key"],
        model=prov_info["model"],
        messages=[{"role": "user", "content": user_msg}],
        system_instruction=sys_msg,
        research=False,
    ):
        if ev.get("type") == "delta":
            chunks.append(ev.get("text", ""))
        elif ev.get("type") == "error":
            err = str(ev.get("error") or "")
            break
    out = "".join(chunks).strip() or (f"Unavailable: {err}" if err else "No output.")
    return {"name": worker["name"], "role": worker["role"], "output": out}


def run_multi_agent_work(
    goal: str,
    db: KyrosDatabase,
    secrets: SecretStore,
    roots: List[Path],
    worker_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Execute multiple specialized working agents concurrently and combine their results."""
    clean_goal = str(goal or "").strip()
    if not clean_goal:
        return {"ok": False, "error": "Goal/task is required for multi-agent work."}

    grounding = _collect_agent_grounding(clean_goal, db, secrets, roots)
    ctx_lines: List[str] = []
    for k, v in grounding.items():
        if isinstance(v, dict):
            summary = str(v)[:420]
            ctx_lines.append(f"- {k}: {summary}")
    ctx_text = "\n".join(ctx_lines)

    custom_workers = [
        {
            "id": a["id"],
            "name": a["name"],
            "role": a["role"],
            "instruction": a.get("system_prompt") or f"Contribute as {a['role']}.",
        }
        for a in db.list_custom_agents()
        if a.get("enabled", 1)
    ]

    builtin_workers = [
        {
            "id": "planner",
            "name": "Planner Agent",
            "role": "Strategy & Action Steps",
            "instruction": "Break the goal into 3 crisp, actionable steps.",
        },
        {
            "id": "builder",
            "name": "Builder Agent",
            "role": "Execution & Technical Output",
            "instruction": "Provide concrete commands, structure, code, or execution plan for the goal.",
        },
        {
            "id": "reviewer",
            "name": "Reviewer Agent",
            "role": "Risks, Edge Cases & Checks",
            "instruction": "Identify pitfalls, constraints, and verification steps.",
        },
    ]

    pool_workers: List[Dict[str, str]] = []
    if worker_ids:
        id_set = set(worker_ids)
        pool_workers = [w for w in (custom_workers + builtin_workers) if w["id"] in id_set]
    if not pool_workers:
        # Include up to 2 user-created custom agents + fill to 3 with built-in specialists
        pool_workers = (custom_workers[:2] + builtin_workers)[:3]

    prov_info = _select_ready_provider(db, secrets)
    worker_results: List[Dict[str, str]] = []

    if prov_info:
        with ThreadPoolExecutor(max_workers=len(pool_workers)) as pool:
            futs = [pool.submit(_run_worker_llm, w, clean_goal, ctx_text, prov_info) for w in pool_workers]
            for f in futs:
                worker_results.append(f.result(timeout=45.0))
    else:
        for w in pool_workers:
            worker_results.append({
                "name": w["name"],
                "role": w["role"],
                "output": f"No AI provider ready (add Gemini key or start LFM2.5). Grounding keys gathered: {list(grounding.keys())}",
            })

    return {
        "ok": True,
        "goal": clean_goal,
        "model_used": prov_info["model"] if prov_info else "none",
        "grounding_keys": list(grounding.keys()),
        "workers": worker_results,
    }
