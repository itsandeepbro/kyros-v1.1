"""Inbuilt Git Repo & YouTube / Viral Clipper Management Tools for KYROS."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_REPO_ROOT = Path("/data/user/0/ai.antigem/files/home/kyros-v1")
FORBIDDEN_PATH_PARTS = ("projects", "kyros-liquid-glass", "kyros-neon-ui")
BLOCKED_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env(?:\..*)?|secrets\.json|\.bridge_token|.*\.(?:db|sqlite|sqlite3|key|pem|p12))$",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _closing_connection(db_path: Path):
    """Open a SQLite connection and always close it (avoids ResourceWarning leaks)."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.row_factory = sqlite3.Row
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _run_git(args: List[str], repo_root: Path, timeout: float = 15.0) -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": f"git {' '.join(args)} timed out."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": str(exc)}


def _validate_repo_root(repo_path: Optional[Path] = None) -> Path:
    root = (repo_path or DEFAULT_REPO_ROOT).resolve()
    low = str(root).lower()
    for bad in FORBIDDEN_PATH_PARTS:
        if f"/{bad}" in low:
            raise ValueError(f"Access to forbidden directory '{bad}' is blocked.")
    if not (root / ".git").exists():
        raise ValueError(f"Not a Git repository: {root}")
    return root


def is_safe_git_path(rel_path: str) -> bool:
    clean = str(rel_path or "").strip().strip('"')
    if not clean or ".." in Path(clean).parts:
        return False
    low = clean.lower()
    for bad in FORBIDDEN_PATH_PARTS:
        if low.startswith(f"{bad}/") or f"/{bad}/" in low:
            return False
    if BLOCKED_FILE_RE.search(clean):
        return False
    return True


def get_repo_status(repo_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return current branch, short status, recent commits, and safe/blocked file breakdown."""
    try:
        root = _validate_repo_root(repo_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    br = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    st = _run_git(["status", "--short", "--branch"], root)
    porcelain = _run_git(["status", "--porcelain"], root)
    log = _run_git(["log", "-n6", "--oneline"], root)

    safe_files: List[str] = []
    blocked_files: List[str] = []
    for line in (porcelain.get("stdout") or "").splitlines():
        if len(line) < 4:
            continue
        rel = line[3:].split(" -> ")[-1].strip()
        if is_safe_git_path(rel):
            safe_files.append(rel)
        else:
            blocked_files.append(rel)

    return {
        "ok": st["ok"],
        "repo": str(root),
        "branch": br.get("stdout") or "unknown",
        "status": st.get("stdout") or "",
        "recent_commits": (log.get("stdout") or "").splitlines(),
        "safe_changed_files": safe_files,
        "blocked_files": blocked_files,
    }


def commit_and_push_repo(
    message: str = "",
    remotes: Optional[List[str]] = None,
    push: bool = False,
    repo_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Stage safe files (never .env/.db/tokens), commit, and optionally push to origin/adv."""
    try:
        root = _validate_repo_root(repo_path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    st = get_repo_status(root)
    if not st.get("ok"):
        return st

    safe_files = st.get("safe_changed_files") or []
    blocked_files = st.get("blocked_files") or []
    committed = False
    commit_out = ""

    if safe_files:
        add_res = _run_git(["add", "--", *safe_files], root)
        if not add_res["ok"]:
            return {"ok": False, "error": add_res.get("stderr") or "git add failed", "blocked_files": blocked_files}
        commit_msg = (message or "").strip() or f"KYROS auto-sync ({datetime.now().strftime('%Y-%m-%d %H:%M')})"
        c_res = _run_git(["commit", "-m", commit_msg], root)
        if c_res["ok"]:
            committed = True
            commit_out = c_res.get("stdout") or commit_msg
        elif "nothing to commit" not in (c_res.get("stdout", "") + c_res.get("stderr", "")).lower():
            return {"ok": False, "error": c_res.get("stderr") or c_res.get("stdout") or "git commit failed"}

    push_results: Dict[str, Any] = {}
    if push:
        allowed_remotes = {"origin", "adv"}
        target_remotes = [r for r in (remotes or ["origin", "adv"]) if r in allowed_remotes]
        branch = st.get("branch") or "main"
        for rem in target_remotes:
            p_res = _run_git(["push", rem, branch], root, timeout=25.0)
            push_results[rem] = {
                "ok": p_res["ok"],
                "detail": p_res.get("stdout") or p_res.get("stderr") or "pushed",
            }

    all_push_ok = all(v.get("ok") for v in push_results.values()) if push_results else True
    return {
        "ok": all_push_ok,
        "branch": st.get("branch"),
        "committed": committed,
        "commit_detail": commit_out or ("No safe changes to commit." if not safe_files else ""),
        "staged_files": safe_files,
        "blocked_files": blocked_files,
        "push_results": push_results,
    }


# ---------------------------------------------------------------------------
# YouTube & Viral Clipper Management (SQLite-backed)
# ---------------------------------------------------------------------------

def _ensure_yt_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS yt_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            handle TEXT NOT NULL DEFAULT '',
            niche TEXT NOT NULL DEFAULT '',
            subscribers INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS yt_videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_name TEXT NOT NULL,
            title TEXT NOT NULL,
            views INTEGER NOT NULL DEFAULT 0,
            impressions INTEGER NOT NULL DEFAULT 0,
            ctr_percent REAL NOT NULL DEFAULT 0.0,
            avg_retention_percent REAL NOT NULL DEFAULT 0.0,
            duration_sec INTEGER NOT NULL DEFAULT 60,
            notes TEXT NOT NULL DEFAULT '',
            logged_at TEXT NOT NULL
        );
        """
    )


def yt_upsert_channel(
    db_path: Path,
    name: str,
    handle: str = "",
    niche: str = "",
    subscribers: int = 0,
) -> Dict[str, Any]:
    clean = str(name or "").strip()
    if not clean:
        return {"ok": False, "error": "Channel name is required."}
    with _closing_connection(db_path) as conn:
        _ensure_yt_tables(conn)
        conn.execute(
            """
            INSERT INTO yt_channels(name, handle, niche, subscribers, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                handle = CASE WHEN excluded.handle != '' THEN excluded.handle ELSE yt_channels.handle END,
                niche = CASE WHEN excluded.niche != '' THEN excluded.niche ELSE yt_channels.niche END,
                subscribers = CASE WHEN excluded.subscribers > 0 THEN excluded.subscribers ELSE yt_channels.subscribers END,
                updated_at = excluded.updated_at
            """,
            (clean, handle.strip(), niche.strip(), max(0, int(subscribers)), _utc_now()),
        )
        row = conn.execute("SELECT * FROM yt_channels WHERE name = ?", (clean,)).fetchone()
    return {"ok": True, "channel": dict(row)}


def yt_log_video(
    db_path: Path,
    channel_name: str,
    title: str,
    views: int = 0,
    impressions: int = 0,
    ctr_percent: float = 0.0,
    avg_retention_percent: float = 0.0,
    duration_sec: int = 60,
    notes: str = "",
) -> Dict[str, Any]:
    ch = str(channel_name or "").strip() or "Main Channel"
    ttl = str(title or "").strip()
    if not ttl:
        return {"ok": False, "error": "Video title is required."}
    yt_upsert_channel(db_path, ch)
    with _closing_connection(db_path) as conn:
        _ensure_yt_tables(conn)
        cur = conn.execute(
            """
            INSERT INTO yt_videos(channel_name, title, views, impressions, ctr_percent, avg_retention_percent, duration_sec, notes, logged_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ch,
                ttl,
                max(0, int(views)),
                max(0, int(impressions)),
                max(0.0, float(ctr_percent)),
                max(0.0, float(avg_retention_percent)),
                max(1, int(duration_sec)),
                notes.strip(),
                _utc_now(),
            ),
        )
        row = conn.execute("SELECT * FROM yt_videos WHERE id = ?", (cur.lastrowid,)).fetchone()
    return {"ok": True, "video": dict(row)}


def yt_list_stats(db_path: Path, youtube_api_key: str = "") -> Dict[str, Any]:
    with _closing_connection(db_path) as conn:
        _ensure_yt_tables(conn)
        channels = [dict(r) for r in conn.execute("SELECT * FROM yt_channels ORDER BY updated_at DESC").fetchall()]
        videos = [dict(r) for r in conn.execute("SELECT * FROM yt_videos ORDER BY id DESC LIMIT 20").fetchall()]
    total_views = sum(v.get("views", 0) for v in videos)
    live_feeds: List[Dict[str, Any]] = []
    for ch in channels[:3]:
        handle = (ch.get("handle") or "").strip()
        if handle.startswith("@"):
            pub = yt_fetch_public_channel(handle, youtube_api_key=youtube_api_key)
            if pub.get("ok"):
                live_feeds.append(pub)
                if isinstance(pub.get("subscriber_count"), int):
                    yt_upsert_channel(db_path, ch["name"], handle=handle, subscribers=pub["subscriber_count"])
    return {
        "ok": True,
        "channels": channels,
        "videos": videos,
        "total_logged_views": total_views,
        "live_feeds": live_feeds,
    }


def yt_clear_data(db_path: Path) -> Dict[str, Any]:
    """Clear logged YouTube channels and video entries from SQLite."""
    with _closing_connection(db_path) as conn:
        _ensure_yt_tables(conn)
        ch_del = conn.execute("DELETE FROM yt_channels").rowcount
        v_del = conn.execute("DELETE FROM yt_videos").rowcount
    return {"ok": True, "deleted_channels": ch_del, "deleted_videos": v_del}


def _yt_api_get(path: str, params: Dict[str, str], api_key: str, timeout: float = 8.0) -> Dict[str, Any]:
    qs = urllib.parse.urlencode({**params, "key": api_key})
    url = f"https://www.googleapis.com/youtube/v3/{path}?{qs}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def yt_fetch_public_channel(
    handle_or_url: str,
    youtube_api_key: str = "",
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """Fetch YouTube channel stats & recent uploads via Data API v3 (if key set) or public RSS."""
    raw = str(handle_or_url or "").strip()
    if not raw:
        return {"ok": False, "error": "Channel handle or URL is required."}

    # Extract @handle or UC... channel_id from URL if needed
    handle_clean = ""
    channel_id = ""
    if raw.startswith("UC") and len(raw) >= 20 and " " not in raw:
        channel_id = raw
    elif "/channel/" in raw:
        m = re.search(r"/channel/(UC[0-9A-Za-z_-]{20,})", raw)
        if m:
            channel_id = m.group(1)
    elif "@" in raw:
        m = re.search(r"(@[A-Za-z0-9_.-]+)", raw)
        if m:
            handle_clean = m.group(1)
    elif not raw.startswith(("http://", "https://")):
        handle_clean = f"@{raw.lstrip('@')}"

    api_key = str(youtube_api_key or "").strip()
    if api_key and (handle_clean or channel_id):
        try:
            q_params: Dict[str, str] = {"part": "snippet,statistics,contentDetails"}
            if channel_id:
                q_params["id"] = channel_id
            else:
                q_params["forHandle"] = handle_clean
            data = _yt_api_get("channels", q_params, api_key, timeout=timeout)
            items = data.get("items") or []
            if items:
                item = items[0]
                snip = item.get("snippet") or {}
                stats = item.get("statistics") or {}
                uploads_pl = ((item.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads", "")
                cid = str(item.get("id") or channel_id)
                recent: List[Dict[str, Any]] = []
                if uploads_pl:
                    pl_data = _yt_api_get("playlistItems", {"part": "snippet,contentDetails", "playlistId": uploads_pl, "maxResults": "5"}, api_key, timeout=timeout)
                    vid_ids = [((it.get("contentDetails") or {}).get("videoId") or "") for it in (pl_data.get("items") or [])]
                    vid_ids = [v for v in vid_ids if v]
                    if vid_ids:
                        v_data = _yt_api_get("videos", {"part": "snippet,statistics", "id": ",".join(vid_ids)}, api_key, timeout=timeout)
                        for v in (v_data.get("items") or []):
                            vs = v.get("snippet") or {}
                            vst = v.get("statistics") or {}
                            recent.append({
                                "title": str(vs.get("title") or ""),
                                "video_id": str(v.get("id") or ""),
                                "published": str(vs.get("publishedAt") or "")[:10],
                                "views": int(vst.get("viewCount") or 0),
                                "likes": int(vst.get("likeCount") or 0),
                                "comments": int(vst.get("commentCount") or 0),
                            })
                return {
                    "ok": True,
                    "source": "youtube-data-api-v3",
                    "channel_title": str(snip.get("title") or handle_clean or cid),
                    "channel_id": cid,
                    "handle": handle_clean or str(snip.get("customUrl") or ""),
                    "subscriber_count": int(stats.get("subscriberCount") or 0),
                    "view_count": int(stats.get("viewCount") or 0),
                    "video_count": int(stats.get("videoCount") or 0),
                    "recent_videos": recent,
                }
        except Exception:
            pass  # Fall back gracefully to public RSS below

    if channel_id:
        target_url = f"https://www.youtube.com/channel/{channel_id}"
    elif raw.startswith(("http://", "https://")):
        target_url = raw
    else:
        target_url = f"https://www.youtube.com/{urllib.parse.quote(handle_clean or raw)}"

    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36"}
    try:
        if not channel_id:
            req = urllib.request.Request(target_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                html = resp.read(262144).decode("utf-8", "replace")
            m = re.search(r'"externalId"\s*:\s*"(UC[0-9A-Za-z_-]{20,})"', html) or re.search(
                r'channel_id=(UC[0-9A-Za-z_-]{20,})', html
            )
            if not m:
                return {"ok": False, "error": f"Could not resolve YouTube channel_id for {raw}."}
            channel_id = m.group(1)

        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={urllib.parse.quote(channel_id)}"
        rss_req = urllib.request.Request(rss_url, headers=headers)
        with urllib.request.urlopen(rss_req, timeout=timeout) as resp:
            xml_txt = resp.read(262144).decode("utf-8", "replace")
        root = ET.fromstring(xml_txt)
        ns = {
            "atom": "http://www.w3.org/2005/Atom",
            "media": "http://search.yahoo.com/mrss/",
            "yt": "http://www.youtube.com/xml/schemas/2015",
        }
        ch_title = (root.findtext("atom:title", default="", namespaces=ns) or raw).strip()
        entries: List[Dict[str, Any]] = []
        for ent in root.findall("atom:entry", ns)[:5]:
            title = (ent.findtext("atom:title", default="", namespaces=ns) or "").strip()
            pub = (ent.findtext("atom:published", default="", namespaces=ns) or "").strip()
            vid_id = (ent.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
            views_el = ent.find(".//media:statistics", ns)
            views = int(views_el.attrib.get("views", "0")) if views_el is not None and views_el.attrib.get("views", "").isdigit() else 0
            entries.append({"title": title, "video_id": vid_id, "published": pub[:10], "views": views})
        return {"ok": True, "source": "public-rss", "channel_title": ch_title, "channel_id": channel_id, "recent_videos": entries}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Live YouTube lookup unavailable ({exc})."}


def yt_diagnose_stall(db_path: Path, channel_name: str = "") -> Dict[str, Any]:
    """Diagnose why YouTube views stopped ('kyu views ruka') using logged CTR, retention, and impressions."""
    with _closing_connection(db_path) as conn:
        _ensure_yt_tables(conn)
        if channel_name.strip():
            rows = conn.execute(
                "SELECT * FROM yt_videos WHERE lower(channel_name) = lower(?) ORDER BY id DESC LIMIT 10",
                (channel_name.strip(),),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM yt_videos ORDER BY id DESC LIMIT 10").fetchall()
    videos = [dict(r) for r in rows]

    if not videos:
        return {
            "ok": True,
            "videos_analyzed": 0,
            "reasons": [
                "No video metrics logged yet in KYROS DB.",
                "Common stall triggers: (1) Shorts swipe-away in first 2s (retention < 65%), (2) Long-form CTR < 4.5% (weak thumbnail/title), (3) Sudden topic/audience mismatch or irregular upload gap.",
            ],
            "actions": [
                "Log a video's views, CTR%, and retention% (e.g. 'log yt video Title | views 450 | ctr 3.2 | retention 38') for exact diagnosis.",
                "Test a stronger 2-second visual hook + tighter first 15s cut.",
            ],
        }

    avg_ctr = sum(v["ctr_percent"] for v in videos) / len(videos)
    avg_ret = sum(v["avg_retention_percent"] for v in videos) / len(videos)
    avg_imp = sum(v["impressions"] for v in videos) / len(videos)
    avg_views = sum(v["views"] for v in videos) / len(videos)
    is_shorts_heavy = sum(1 for v in videos if v["duration_sec"] <= 65) >= (len(videos) / 2)

    reasons: List[str] = []
    actions: List[str] = []

    if avg_ctr > 0 and avg_ctr < 4.5:
        reasons.append(f"Low CTR ({avg_ctr:.1f}% < 4.5%): thumbnail/title isn't winning the browse click.")
        actions.append("Swap to a high-contrast thumbnail + curiosity-gap title (3-6 words max on thumbnail).")
    if is_shorts_heavy and avg_ret > 0 and avg_ret < 70.0:
        reasons.append(f"Shorts Retention Drop ({avg_ret:.1f}% < 70%): viewers are swiping away in the first 3 seconds.")
        actions.append("Cut dead intro air, add kinetic captions in frame 1, and loop the ending back to the hook.")
    elif not is_shorts_heavy and avg_ret > 0 and avg_ret < 42.0:
        reasons.append(f"Long-Form Retention Drop ({avg_ret:.1f}% < 42%): pacing dips after the hook.")
        actions.append("Add pattern interrupts every 12-18s and deliver the core payoff earlier.")
    if avg_imp > 0 and avg_imp < 500:
        reasons.append(f"Low Impressions ({avg_imp:.0f} avg): algorithm test batch stayed small.")
        actions.append("Focus on one tight niche topic for 3-5 consecutive uploads so YT maps your seed audience.")
    if not reasons:
        reasons.append(f"Metrics look healthy (CTR {avg_ctr:.1f}%, Retention {avg_ret:.1f}%, Avg views {avg_views:.0f}). Stall is likely seasonal or topic-ceiling.")
        actions.append("Double down on the highest-retention angle from your top clip and post a follow-up Part 2.")

    return {
        "ok": True,
        "videos_analyzed": len(videos),
        "avg_ctr_percent": round(avg_ctr, 2),
        "avg_retention_percent": round(avg_ret, 2),
        "avg_views": round(avg_views, 1),
        "reasons": reasons,
        "actions": actions,
    }


def yt_generate_viral_clips(
    topic_or_source: str,
    source_file: str = "input.mp4",
    start: str = "00:00:15",
    end: str = "00:00:45",
) -> Dict[str, Any]:
    """Generate viral clip hooks and ready-to-run vertical 9:16 FFmpeg commands."""
    topic = str(topic_or_source or "").strip() or "your topic"
    hooks = [
        f"Stop scrolling — 90% of people get {topic} completely wrong (here's the fix in 15s).",
        f"Nobody talks about this hidden trick behind {topic}...",
        f"I tested {topic} so you don't have to — watch what happened at the end.",
    ]
    safe_in = re.sub(r"[^A-Za-z0-9_./-]", "_", source_file.strip() or "input.mp4")
    ffmpeg_cmd = (
        f'ffmpeg -ss {start} -to {end} -i "{safe_in}" '
        f'-vf "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,eq=contrast=1.05:saturation=1.08" '
        f'-af "loudnorm=I=-14:TP=-1.5:LRA=11" -c:v libx264 -preset fast -crf 21 -c:a aac -b:a 128k clip_9x16.mp4'
    )
    return {
        "ok": True,
        "topic": topic,
        "hooks": hooks,
        "ffmpeg_vertical_clip_cmd": ffmpeg_cmd,
        "pacing_checklist": [
            "0-2s: Visual pattern interrupt + bold 3-word caption",
            "2-18s: Fast cuts every 2-3s, zero filler breaths",
            "18-30s: Payoff + seamless loop into frame 1",
        ],
    }
