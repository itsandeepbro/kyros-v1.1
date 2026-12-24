"""Offline Android device-control tools decorated with @needle.tool for Needle 3 + Termux:API."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# Ensure Termux binaries are reachable from both native Termux and proot-distro Ubuntu
_TERMUX_BIN_DIRS = (
    "/data/data/ai.antigem/files/usr/bin",
    "/data/user/0/ai.antigem/files/usr/bin",
    "/data/data/com.termux/files/usr/bin",
)


def ensure_termux_path() -> str:
    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(":") if p]
    for d in reversed(_TERMUX_BIN_DIRS):
        if os.path.isdir(d) and d not in parts:
            parts.insert(0, d)
    new_path = ":".join(parts)
    os.environ["PATH"] = new_path
    return new_path


ensure_termux_path()

try:
    import needle as _needle_pkg  # type: ignore

    needle_tool = _needle_pkg.tool
except Exception:  # pragma: no cover - fallback when imported outside needle venv
    def needle_tool(fn: Optional[Callable[..., Any]] = None, *, triggers: Optional[List[str]] = None) -> Callable[..., Any]:
        def _wrap(target: Callable[..., Any]) -> Callable[..., Any]:
            target._needle_tool = {
                "name": target.__name__,
                "description": (target.__doc__ or "").strip(),
                "triggers": list(triggers or []),
            }
            return target

        return _wrap(fn) if fn is not None else _wrap


_APP_PACKAGE_HINTS: Dict[str, str] = {
    "youtube": "com.google.android.youtube",
    "yt": "com.google.android.youtube",
    "whatsapp": "com.whatsapp",
    "chrome": "com.android.chrome",
    "browser": "com.android.chrome",
    "google": "com.android.chrome",
    "google chrome": "com.android.chrome",
    "telegram": "org.telegram.messenger",
    "instagram": "com.instagram.android",
    "spotify": "com.spotify.music",
    "maps": "com.google.android.apps.maps",
    "google maps": "com.google.android.apps.maps",
    "gmail": "com.google.android.gm",
    "camera": "com.android.camera",
    "settings": "com.android.settings",
    "calculator": "com.google.android.calculator",
    "clock": "com.google.android.deskclock",
    "play store": "com.android.vending",
    "termux": "com.termux",
    "antigem": "ai.antigem",
    "antiterm": "ai.antigem",
    "rapido": "com.rapido.passenger",
    "minecraft": "com.mojang.minecraftpe",
    "chatgpt": "com.openai.chatgpt",
    "gemini": "com.google.android.apps.bard",
    "files": "com.android.documentsui",
    "phone": "com.google.android.dialer",
    "dialer": "com.google.android.dialer",
    "messages": "com.google.android.apps.messaging",
    "contacts": "com.google.android.contacts",
}


def _resolve_bin(name: str) -> Optional[str]:
    ensure_termux_path()
    found = shutil.which(name)
    if found:
        return found
    for d in _TERMUX_BIN_DIRS:
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _run_cmd(argv: List[str], timeout: float = 12.0, stdin_text: Optional[str] = None) -> Dict[str, Any]:
    binary = _resolve_bin(argv[0]) or argv[0]
    cmd = [binary] + argv[1:]
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
            "command": " ".join(cmd),
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "returncode": 127,
            "stdout": "",
            "stderr": f"Binary not found: {argv[0]}",
            "command": " ".join(cmd),
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "returncode": 124,
            "stdout": "",
            "stderr": f"Command timed out after {timeout}s",
            "command": " ".join(cmd),
        }
    except Exception as exc:
        return {
            "ok": False,
            "returncode": 1,
            "stdout": "",
            "stderr": str(exc),
            "command": " ".join(cmd),
        }


def _parse_json_output(res: Dict[str, Any]) -> Dict[str, Any]:
    if not res.get("ok"):
        return res
    raw = res.get("stdout", "")
    if not raw:
        return {**res, "data": None}
    try:
        return {**res, "data": json.loads(raw)}
    except json.JSONDecodeError:
        return {**res, "data": raw}


# ---------------------------------------------------------------------------
# 1. Hardware & Sensors
# ---------------------------------------------------------------------------

@needle_tool(triggers=[r"\b(flashlight|torch)\b", r"\bturn\s+(on|off)\s+(the\s+)?(light|torch|flashlight)\b"])
def toggle_flashlight(state: str = "on") -> Dict[str, Any]:
    """Turn the Android device flashlight or torch on or off."""
    norm = str(state or "").strip().lower()
    val = "off" if norm in ("off", "false", "0", "disable", "disabled") else "on"
    res = _run_cmd(["termux-torch", val], timeout=8.0)
    return {"ok": res["ok"], "state": val, **res}


@needle_tool(triggers=[r"\bbrightness\b", r"\bscreen\s+(dim|bright|brightness)\b"])
def set_brightness(level_or_auto: str = "auto") -> Dict[str, Any]:
    """Set screen brightness to a number from 0 to 255, or 'auto' for automatic brightness."""
    raw = str(level_or_auto or "auto").strip().lower()
    if raw in ("auto", "automatic"):
        arg = "auto"
    else:
        digits = re.sub(r"[^0-9]", "", raw)
        lvl = max(0, min(255, int(digits))) if digits else 128
        arg = str(lvl)
    res = _run_cmd(["termux-brightness", arg], timeout=8.0)
    return {"ok": res["ok"], "brightness": arg, **res}


@needle_tool(triggers=[r"\bvolume\b", r"\bmute\b", r"\blouder\b", r"\bquieter\b"])
def set_volume(stream: str = "music", level: int = 8) -> Dict[str, Any]:
    """Set Android audio volume for a stream (alarm, call, music, notification, ring, system) to a level."""
    valid_streams = {"alarm", "call", "music", "notification", "ring", "system"}
    st = str(stream or "music").strip().lower()
    if st in ("media", "audio"):
        st = "music"
    if st not in valid_streams:
        st = "music"
    try:
        lvl = max(0, min(15, int(level)))
    except (TypeError, ValueError):
        lvl = 8
    res = _run_cmd(["termux-volume", st, str(lvl)], timeout=8.0)
    return {"ok": res["ok"], "stream": st, "level": lvl, **res}


@needle_tool(triggers=[r"\bvibrate\b", r"\bhaptic\b", r"\bbuzz\b"])
def vibrate_phone(duration_ms: int = 400) -> Dict[str, Any]:
    """Vibrate the phone for a given duration in milliseconds."""
    try:
        ms = max(50, min(10000, int(duration_ms)))
    except (TypeError, ValueError):
        ms = 400
    res = _run_cmd(["termux-vibrate", "-d", str(ms)], timeout=8.0)
    return {"ok": res["ok"], "duration_ms": ms, **res}


@needle_tool(triggers=[r"\bbattery\b", r"\bcharging\b", r"\bpower\s+level\b"])
def get_battery_status() -> Dict[str, Any]:
    """Get current Android battery percentage, charging state, plugged status, and temperature."""
    return _parse_json_output(_run_cmd(["termux-battery-status"], timeout=12.0))


@needle_tool(triggers=[r"\bsensor(s)?\b", r"\baccelerometer\b", r"\bgyroscope\b", r"\bmagnetometer\b", r"\blight\s+sensor\b"])
def read_sensors(sensor_names: str = "accelerometer") -> Dict[str, Any]:
    """Read one or more comma-separated Android hardware sensors (e.g. accelerometer, light, gyroscope)."""
    names = str(sensor_names or "accelerometer").strip()
    return _parse_json_output(_run_cmd(["termux-sensor", "-s", names, "-n", "1"], timeout=10.0))


@needle_tool(triggers=[r"\btake\s+(a\s+)?photo\b", r"\bcamera\b", r"\bpicture\b", r"\bsnap\b"])
def take_photo(camera_id: int = 0, output_path: str = "/sdcard/Download/kyros_photo.jpg") -> Dict[str, Any]:
    """Take a photo using Termux camera API and save it to output_path."""
    try:
        cid = max(0, int(camera_id))
    except (TypeError, ValueError):
        cid = 0
    out = str(output_path or "/sdcard/Download/kyros_photo.jpg").strip()
    res = _run_cmd(["termux-camera-photo", "-c", str(cid), out], timeout=15.0)
    return {"ok": res["ok"], "camera_id": cid, "output_path": out, **res}


# ---------------------------------------------------------------------------
# 2. Comms & System
# ---------------------------------------------------------------------------

@needle_tool(triggers=[r"\brecent\s+sms\b", r"\bread\s+(my\s+)?(sms|texts|messages)\b", r"\blast\s+\d*\s*(sms|messages)\b"])
def get_recent_sms(limit: int = 5) -> Dict[str, Any]:
    """Read recent incoming SMS text messages up to the requested limit."""
    try:
        lim = max(1, min(50, int(limit)))
    except (TypeError, ValueError):
        lim = 5
    return _parse_json_output(_run_cmd(["termux-sms-list", "-l", str(lim)], timeout=10.0))


@needle_tool(triggers=[r"\bsend\s+(an?\s+)?sms\b", r"\btext\s+\+?\d+\b", r"\bsend\s+text\s+message\b"])
def send_sms(phone_number: str, message: str) -> Dict[str, Any]:
    """Send an SMS text message to a phone number or saved contact name."""
    num = str(phone_number or "").strip()
    msg = str(message or "").strip()
    if not num or not msg:
        return {"ok": False, "error": "phone_number and message are required"}
    resolved_name = ""
    if len(re.sub(r"\D", "", num)) < 3:
        c_res = search_contacts(num)
        matches = c_res.get("data") if isinstance(c_res, dict) else None
        if isinstance(matches, list) and matches:
            first = matches[0]
            resolved_name = str(first.get("name") or num)
            num = re.sub(r"[^0-9+]", "", str(first.get("phone") or first.get("number") or ""))
        if len(re.sub(r"\D", "", num)) < 3:
            return {
                "ok": False,
                "needs_contact": True,
                "contact_query": phone_number,
                "error": f"No phone number saved for '{phone_number}'. Save the contact first or use full number.",
            }
    res = _run_cmd(["termux-sms-send", "-n", num, msg], timeout=12.0)
    return {"ok": res["ok"], "phone_number": num, "contact": resolved_name, **res}


@needle_tool(triggers=[r"\bcall\s+[a-z0-9+._\s-]+\b", r"\bmake\s+(?:a\s+)?(?:phone\s+)?call\b", r"\bdial\b", r"\bring\s+[a-z0-9+._\s-]+\b"])
def make_phone_call(phone_number: str = "", contact_name: str = "") -> Dict[str, Any]:
    """Initiate a phone call to a phone number or saved contact name."""
    raw_target = str(phone_number or contact_name or "").strip()
    if not raw_target:
        return {"ok": False, "error": "Please provide a phone number or contact name to call."}

    digits = re.sub(r"[^0-9+]", "", raw_target)
    resolved_name = ""
    # Treat non-numeric target or short word as a contact name lookup
    if len(re.sub(r"\D", "", digits)) < 3:
        c_res = search_contacts(raw_target)
        matches = c_res.get("data") if isinstance(c_res, dict) else None
        if isinstance(matches, list) and matches:
            first = matches[0]
            resolved_name = str(first.get("name") or raw_target)
            digits = re.sub(r"[^0-9+]", "", str(first.get("phone") or first.get("number") or ""))
        if len(re.sub(r"\D", "", digits)) < 3:
            return {
                "ok": False,
                "needs_contact": True,
                "contact_query": raw_target,
                "error": f"No phone number saved for '{raw_target}'. Say 'save contact {raw_target} <number>' or say the phone number digits.",
            }

    tel_uri = f"tel:{digits}"
    launch_intent_url = f"intent:{digits}#Intent;scheme=tel;action=android.intent.action.DIAL;end"

    res = _run_cmd(["termux-telephony-call", digits], timeout=10.0)
    if res.get("ok"):
        return {
            **res,
            "ok": True,
            "call_placed": True,
            "phone_number": digits,
            "contact_name": resolved_name,
            "method": "termux-telephony-call",
            "open_url": tel_uri,
            "launch_intent_url": launch_intent_url,
        }

    # Fallback: launch Android Dial activity (user must tap Call to place it)
    am_bin = "termux-am" if _resolve_bin("termux-am") else "am"
    am_res = _run_cmd([am_bin, "start", "--user", "0", "-a", "android.intent.action.DIAL", "-d", tel_uri], timeout=8.0)
    if am_res.get("ok"):
        return {
            **am_res,
            "ok": True,
            "call_placed": False,
            "phone_number": digits,
            "contact_name": resolved_name,
            "method": "android_dialer_fallback",
            "open_url": tel_uri,
            "launch_intent_url": launch_intent_url,
            "termux_error": res.get("stderr") or res.get("error") or "",
            "stdout": f"Dialer opened for {resolved_name or digits} ({digits}); press Call to place it.",
        }
    return {
        "ok": False,
        "call_placed": False,
        "phone_number": digits,
        "contact_name": resolved_name,
        "method": "failed",
        "open_url": tel_uri,
        "launch_intent_url": launch_intent_url,
        "error": (res.get("stderr") or res.get("error") or "Termux telephony call failed")
        + (f"; dialer fallback failed: {am_res.get('stderr') or am_res.get('error') or 'am start failed'}" if not am_res.get("ok") else ""),
        "stderr": am_res.get("stderr", ""),
    }


def _resolve_contact_or_number(raw_target: str) -> Dict[str, Any]:
    raw = str(raw_target or "").strip()
    if not raw:
        return {"ok": False, "error": "Contact name or phone number is required."}
    digits = re.sub(r"[^0-9+]", "", raw)
    resolved_name = ""
    if len(re.sub(r"\D", "", digits)) < 3:
        c_res = search_contacts(raw)
        matches = c_res.get("data") if isinstance(c_res, dict) else None
        if isinstance(matches, list) and matches:
            first = matches[0]
            resolved_name = str(first.get("name") or raw)
            digits = re.sub(r"[^0-9+]", "", str(first.get("phone") or first.get("number") or ""))
    if len(re.sub(r"\D", "", digits)) < 3:
        return {
            "ok": False,
            "needs_contact": True,
            "contact_query": raw,
            "error": f"No phone number saved for '{raw}'. Save the contact first or use full number.",
        }
    return {"ok": True, "phone_number": digits, "contact": resolved_name}


@needle_tool(triggers=[r"\bwhatsapp\b.*\b(message|send|text|draft)\b", r"\bsend\s+(?:a\s+)?whatsapp\b", r"\bmessage\s+.+\s+on\s+whatsapp\b"])
def send_whatsapp_message(contact_or_phone: str, message: str) -> Dict[str, Any]:
    """Open a prefilled WhatsApp chat draft to a contact/number. Send is never tapped automatically."""
    resolved = _resolve_contact_or_number(contact_or_phone)
    msg = str(message or "").strip()
    if not resolved.get("ok"):
        return {**resolved, "contact_or_phone": contact_or_phone}
    if not msg:
        return {"ok": False, "error": "WhatsApp message text is required.", "contact_or_phone": contact_or_phone}
    digits = str(resolved["phone_number"])
    who = str(resolved.get("contact") or digits)
    uri = f"https://wa.me/{re.sub(r'[^0-9]', '', digits)}?text={urllib.parse.quote(msg)}"
    am_bin = "termux-am" if _resolve_bin("termux-am") else "am"
    res = _run_cmd([
        am_bin, "start", "--user", "0", "-a", "android.intent.action.VIEW",
        "-d", uri, "-p", "com.whatsapp",
    ], timeout=8.0)
    if not res.get("ok"):
        # Try launching the WhatsApp package directly with the same VIEW intent (no -p).
        res2 = _run_cmd([
            am_bin, "start", "--user", "0", "-a", "android.intent.action.VIEW", "-d", uri,
        ], timeout=8.0)
        if res2.get("ok"):
            res = res2
    ok = bool(res.get("ok"))
    return {
        **res,
        "ok": ok,
        "draft_opened": ok,
        "contact_or_phone": contact_or_phone,
        "contact": who,
        "phone_number": digits,
        "message": msg,
        "open_url": uri,
        "sent": False,
        "note": "WhatsApp draft opened; press Send manually to deliver." if ok else (res.get("stderr") or "Could not open WhatsApp."),
        "error": "" if ok else (res.get("stderr") or res.get("error") or "Could not open WhatsApp intent."),
    }


def _kyros_db_path() -> Path:
    env_p = os.environ.get("KYROS_DB_PATH", "").strip()
    if env_p:
        return Path(env_p)
    return Path(__file__).resolve().parent.parent / "data" / "kyros_v1.db"


@needle_tool(triggers=[r"\b(?:save|add|store)\s+(?:new\s+)?(?:contact|number)\b"])
def save_contact(name: str, phone_number: str) -> Dict[str, Any]:
    """Save a contact name and phone number locally in KYROS SQLite contacts for voice calling."""
    try:
        from backend.database import KyrosDatabase
        db = KyrosDatabase(_kyros_db_path())
        rec = db.upsert_contact(name=name, phone=phone_number)
        return {"ok": True, "contact": rec, "stdout": f"Saved contact {rec['name']} -> {rec['phone']}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@needle_tool(triggers=[r"\bcontact(s)?\b", r"\bfind\s+number\b", r"\bphonebook\b"])
def search_contacts(query: str = "") -> Dict[str, Any]:
    """Search local KYROS contacts and Android Termux contacts by name or phone number."""
    q = str(query or "").strip()
    local_matches: List[Dict[str, Any]] = []
    try:
        from backend.database import KyrosDatabase
        db = KyrosDatabase(_kyros_db_path())
        for c in db.find_contacts(q):
            local_matches.append({"name": c["name"], "number": c["phone"], "phone": c["phone"], "source": "kyros_db"})
    except Exception:
        pass

    termux_matches: List[Dict[str, Any]] = []
    res = _parse_json_output(_run_cmd(["termux-contact-list"], timeout=6.0))
    contacts = res.get("data") if res.get("ok") else None
    low_q = q.lower()
    if isinstance(contacts, list):
        for c in contacts:
            if not isinstance(c, dict):
                continue
            if not low_q or low_q in str(c.get("name", "")).lower() or low_q in str(c.get("number", "")).lower():
                termux_matches.append({**c, "source": "termux-api"})

    combined = (local_matches + termux_matches)[:25]
    return {
        "ok": True,
        "data": combined,
        "total_matches": len(combined),
        "termux_contact_note": "" if res.get("ok") else (res.get("stderr") or res.get("stdout") or "Termux:ContactList unavailable"),
    }


@needle_tool(triggers=[r"\bgps\b", r"\blocation\b", r"\bwhere\s+am\s+i\b", r"\bcoordinates\b"])
def get_gps_location() -> Dict[str, Any]:
    """Get current GPS latitude, longitude, altitude, and accuracy."""
    return _parse_json_output(_run_cmd(["termux-location"], timeout=15.0))


@needle_tool(triggers=[r"\bspeak\b", r"\bsay\s+out\s+loud\b", r"\btts\b", r"\bread\s+aloud\b"])
def speak_tts(text: str) -> Dict[str, Any]:
    """Speak text aloud using Android Text-to-Speech (termux-tts-speak)."""
    msg = str(text or "").strip()
    if not msg:
        return {"ok": False, "error": "text is required"}
    res = _run_cmd(["termux-tts-speak", msg], timeout=20.0)
    return {"ok": res["ok"], "text": msg, **res}


@needle_tool(triggers=[r"\bclipboard\b", r"\bcopy\b", r"\bpaste\b"])
def get_set_clipboard(action: str = "get", text: str = "") -> Dict[str, Any]:
    """Read ('get') or write ('set') the Android clipboard text."""
    act = str(action or "get").strip().lower()
    if act == "set":
        res = _run_cmd(["termux-clipboard-set"], timeout=8.0, stdin_text=str(text or ""))
        return {"ok": res["ok"], "action": "set", "text": text, **res}
    res = _run_cmd(["termux-clipboard-get"], timeout=8.0)
    return {"ok": res["ok"], "action": "get", "text": res.get("stdout", ""), **res}


@needle_tool(triggers=[r"\bnotification\b", r"\bnotify\b", r"\balert\b"])
def send_notification(title: str = "KYROS", content: str = "") -> Dict[str, Any]:
    """Display an Android notification with a title and message content."""
    t = str(title or "KYROS").strip()
    c = str(content or "").strip()
    res = _run_cmd(["termux-notification", "-t", t, "-c", c], timeout=8.0)
    return {"ok": res["ok"], "title": t, "content": c, **res}


# ---------------------------------------------------------------------------
# 3. App & UI Bridge
# ---------------------------------------------------------------------------

def _resolve_package_name(package_or_app_name: str) -> Optional[str]:
    raw = str(package_or_app_name or "").strip()
    if not raw:
        return None
    if "." in raw and " " not in raw:
        return raw
    low = raw.lower()
    low_base = re.sub(r"\s+app$", "", low).strip()
    if low in _APP_PACKAGE_HINTS:
        return _APP_PACKAGE_HINTS[low]
    if low_base in _APP_PACKAGE_HINTS:
        return _APP_PACKAGE_HINTS[low_base]
    # Offline package scan via Android cmd package (with common label aliases)
    pkg_res = _run_cmd(["cmd", "package", "list", "packages"], timeout=8.0)
    if pkg_res.get("ok"):
        packages = [line.replace("package:", "").strip() for line in pkg_res.get("stdout", "").splitlines()]
        aliases = {
            "notepad": ["notepad", "notes", "note", "keep", "notebook"],
            "note": ["notes", "note", "keep", "notebook"],
            "notes": ["notes", "note", "keep", "notebook"],
            "voice recorder": ["recorder"],
            "recorder": ["recorder"],
            "google": ["chrome"],
            "browser": ["chrome", "firefox", "brave"],
            "chatgpt": ["chatgpt", "openai"],
            "gemini": ["bard", "gemini"],
        }
        tokens = aliases.get(low_base, [re.sub(r"[^a-z0-9]", "", low_base)])
        for token in tokens:
            if len(token) < 3:
                continue
            for pkg in packages:
                if token in pkg.lower().replace(".", ""):
                    return pkg
    return None


@needle_tool(triggers=[r"\bopen\s+[a-z0-9_.\s-]+\b", r"\blaunch\s+[a-z0-9_.\s-]+\b", r"\bstart\s+app\b", r"\bsearch\s+.+\s+on\s+[a-z0-9_.\s-]+\b"])
def open_android_app(app_name: str, query: str = "") -> Dict[str, Any]:
    """Open an installed Android app by name or package ID, with optional in-app search/task query."""
    pkg = _resolve_package_name(app_name)
    if not pkg:
        return {"ok": False, "error": f"Could not resolve app package for '{app_name}'"}

    clean_q = str(query or "").strip()
    low_name = str(app_name or "").strip().lower()
    open_url = ""
    launch_intent_url = f"intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package={pkg};end"
    settings_action = ""

    if clean_q:
        enc_q = urllib.parse.quote_plus(clean_q)
        if pkg == "com.google.android.youtube" or low_name in ("youtube", "yt"):
            open_url = f"https://www.youtube.com/results?search_query={enc_q}"
            launch_intent_url = f"intent://www.youtube.com/results?search_query={enc_q}#Intent;scheme=https;package={pkg};end"
        elif pkg == "com.whatsapp" or low_name == "whatsapp":
            open_url = f"https://wa.me/?text={urllib.parse.quote(clean_q)}"
            launch_intent_url = f"intent://send?text={urllib.parse.quote(clean_q)}#Intent;scheme=whatsapp;package={pkg};end"
        elif pkg == "com.google.android.apps.maps" or "maps" in low_name:
            launch_intent_url = f"intent:#Intent;action=android.intent.action.VIEW;data=geo%3A0%2C0%3Fq%3D{enc_q};package={pkg};end"
        elif pkg == "com.spotify.music" or low_name == "spotify":
            launch_intent_url = f"intent:#Intent;action=android.intent.action.VIEW;data=spotify%3Asearch%3A{enc_q};package={pkg};end"
        elif pkg == "com.android.vending" or "play store" in low_name:
            launch_intent_url = f"intent:#Intent;action=android.intent.action.VIEW;data=market%3A%2F%2Fsearch%3Fq%3D{enc_q};package={pkg};end"
        elif pkg == "com.android.chrome" or low_name in ("chrome", "browser", "google", "google chrome"):
            open_url = f"https://www.google.com/search?q={enc_q}"
            launch_intent_url = f"intent://www.google.com/search?q={enc_q}#Intent;scheme=https;package={pkg};end"
        elif pkg == "ai.antigem" or low_name in ("antigem", "antiterm"):
            launch_intent_url = f"intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package={pkg};S.kyros_task={urllib.parse.quote(clean_q)};end"
        elif pkg == "com.android.settings" or low_name in ("settings", "android settings"):
            settings_map = {
                "wifi": "android.settings.WIFI_SETTINGS",
                "wi-fi": "android.settings.WIFI_SETTINGS",
                "bluetooth": "android.settings.BLUETOOTH_SETTINGS",
                "display": "android.settings.DISPLAY_SETTINGS",
                "sound": "android.settings.SOUND_SETTINGS",
                "battery": "android.settings.BATTERY_SAVER_SETTINGS",
                "apps": "android.settings.APPLICATION_SETTINGS",
                "storage": "android.settings.INTERNAL_STORAGE_SETTINGS",
                "accessibility": "android.settings.ACCESSIBILITY_SETTINGS",
                "location": "android.settings.LOCATION_SOURCE_SETTINGS",
                "data": "android.settings.DATA_USAGE_SETTINGS",
                "hotspot": "android.settings.TETHER_SETTINGS",
            }
            settings_action = settings_map.get(clean_q.lower(), "")
            if settings_action:
                launch_intent_url = f"intent:#Intent;action={settings_action};package={pkg};end"

    # Resolve launcher component offline first
    comp = None
    res_act = _run_cmd(
        ["cmd", "package", "resolve-activity", "--brief", "--user", "0", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", pkg],
        timeout=6.0,
    )
    if res_act.get("ok"):
        for line in reversed(res_act.get("stdout", "").splitlines()):
            line = line.strip()
            if "/" in line and not line.startswith("priority="):
                comp = line
                break

    am_bin = "termux-am" if _resolve_bin("termux-am") else "am"
    if settings_action:
        argv = [am_bin, "start", "--user", "0", "-a", settings_action, "-p", pkg]
    elif clean_q and open_url:
        argv = [am_bin, "start", "--user", "0", "-a", "android.intent.action.VIEW", "-d", open_url, "-p", pkg]
    elif comp:
        argv = [am_bin, "start", "--user", "0", "-n", comp]
    else:
        argv = [am_bin, "start", "--user", "0", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", pkg]

    res = _run_cmd(argv, timeout=8.0)
    combined = f"{res.get('stdout', '')}\n{res.get('stderr', '')}".lower()
    bal_blocked = "background activity" in combined or "not allowed to start" in combined
    # Honest success: am start succeeded, or Android blocked a background launch but we
    # have a foreground browser URL the UI can open directly.
    ok = bool(res.get("ok")) or (bal_blocked and bool(open_url))
    out = {
        **res,
        "ok": ok,
        "app": app_name,
        "package": pkg,
        "query": clean_q,
        "component": comp,
        "settings_action": settings_action,
        "open_url": open_url,
        "launch_intent_url": launch_intent_url,
        "background_launch_blocked": bal_blocked,
    }
    if not ok:
        out["error"] = res.get("stderr") or res.get("error") or f"Could not launch {app_name} ({pkg})."
    return out


def _parse_timer_duration(duration_text: str, seconds: int = 0) -> int:
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        sec = 0
    if sec > 0:
        return min(sec, 86400)
    raw = str(duration_text or "").strip().lower()
    if not raw:
        return 0
    total = 0.0
    for num, unit in re.findall(
        r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
        raw,
    ):
        val = float(num)
        u = unit[0]
        if u == "h":
            total += val * 3600.0
        elif u == "m":
            total += val * 60.0
        else:
            total += val
    if total <= 0:
        m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", raw)
        if m:
            if m.group(3) is not None:
                total = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            else:
                total = int(m.group(1)) * 60 + int(m.group(2))
    return max(0, min(86400, int(round(total))))


@needle_tool(triggers=[r"\btimer\b"])
def set_device_timer(duration_text: str = "", seconds: int = 0, label: str = "") -> Dict[str, Any]:
    """Set an Android alarm timer via android.intent.action.SET_TIMER."""
    sec = _parse_timer_duration(duration_text, seconds)
    lab = str(label or "").strip()[:80]
    if sec <= 0:
        return {"ok": False, "error": "A positive timer duration is required (e.g. '10 min').", "seconds": 0}
    am_bin = "termux-am" if _resolve_bin("termux-am") else "am"
    argv = [
        am_bin,
        "start",
        "--user",
        "0",
        "-a",
        "android.intent.action.SET_TIMER",
        "--ei",
        "android.intent.extra.alarm.LENGTH",
        str(sec),
        "--ez",
        "android.intent.extra.alarm.SKIP_UI",
        "true",
    ]
    if lab:
        argv.extend(["--es", "android.intent.extra.alarm.MESSAGE", lab])
    res = _run_cmd(argv, timeout=8.0)
    launch_intent_url = (
        "intent:#Intent;action=android.intent.action.SET_TIMER;"
        f"i.android.intent.extra.alarm.LENGTH={sec};"
        "b.android.intent.extra.alarm.SKIP_UI=true;"
        + (f"S.android.intent.extra.alarm.MESSAGE={urllib.parse.quote(lab)};" if lab else "")
        + "end"
    )
    return {
        **res,
        "ok": bool(res.get("ok")),
        "seconds": sec,
        "duration_text": str(duration_text or "").strip(),
        "label": lab,
        "action": "android.intent.action.SET_TIMER",
        "launch_intent_url": launch_intent_url,
        **({"error": res.get("stderr") or res.get("error") or "Could not set timer."} if not res.get("ok") else {}),
    }


@needle_tool(triggers=[r"^\s*(?:antigem\s+command|git\s+(?:status|log|branch|diff)|workspace\s+ls)\b"])
def run_antigem_command(command: str) -> Dict[str, Any]:
    """Execute a safe allowlisted Termux/AntiGem workspace command via termux_bridge."""
    clean = str(command or "").strip()
    low = clean.lower()
    action_map = {
        "pwd": ("pwd", {}),
        "ls": ("ls_dir", {"path": "."}),
        "list files": ("ls_dir", {"path": "."}),
        "git status": ("git_status", {"path": "."}),
        "git log": ("git_log", {"path": ".", "limit": 6}),
        "git branch": ("git_branch", {"path": "."}),
        "git diff": ("git_diff_stat", {"path": "."}),
    }
    matched = action_map.get(low)
    if not matched:
        return {
            "ok": False,
            "error": "Command not in safe AntiGem allowlist (supported: pwd, ls, git status, git log, git branch, git diff).",
        }
    try:
        from backend.termux_bridge import execute_allowlisted_command
        roots = [Path(os.environ.get("KYROS_WORKSPACE", "/data/user/0/ai.antigem/files/home/kyros-v1"))]
        res = execute_allowlisted_command(matched[0], matched[1], roots)
        out_txt = (res.get("stdout") or res.get("stderr") or "").strip()[:1200]
        return {"ok": bool(res.get("ok")), "exit_code": res.get("exit_code", 0), "output": out_txt}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@needle_tool(triggers=[r"\b(tap|click|swipe|scroll|press|subscribe)\b.*\b(screen|button|on-screen|ui|channel)?\b", r"\baccessibility\b", r"\b(go home|go back|recent apps|take screenshot|read screen)\b"])
def forward_to_accessibility_service(instruction: str) -> Dict[str, Any]:
    """Forward on-screen UI taps, swipes, typing, scrolling, or navigation actions to the Kyros Android APK AccessibilityService and wait briefly for the real result."""
    clean = str(instruction or "").strip()
    if not clean:
        return {"ok": False, "error": "instruction is required"}
    import urllib.request
    payload = {"instruction": clean, "wait": True, "timeout": 6.0}
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8765/api/accessibility/queue",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:8765"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.5) as resp:
            queued = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "bridge": "kyros_apk_accessibility_service",
            "queued": False,
            "executed": False,
            "instruction": clean,
            "error": f"Kyros backend accessibility bridge unreachable: {exc}",
        }
    if not isinstance(queued, dict):
        return {"ok": False, "instruction": clean, "error": "Accessibility bridge returned no response."}
    action_id = str(queued.get("action_id") or "")
    connected = bool(queued.get("connected"))
    executed = bool(queued.get("executed"))
    result = queued.get("result") if isinstance(queued.get("result"), dict) else {}
    if executed and result:
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        ok = bool(result.get("ok"))
        out = {
            "ok": ok,
            "bridge": "kyros_apk_accessibility_service",
            "queued": False,
            "executed": True,
            "connected": True,
            "instruction": clean,
            "action_id": action_id,
            "action": (queued.get("item") or {}).get("action") if isinstance(queued.get("item"), dict) else "",
            "result": result,
            "data": data,
            "stdout": f"Accessibility completed '{clean}'." if ok else "",
            "error": "" if ok else str(result.get("error") or f"Accessibility action '{clean}' failed."),
        }
        if "text" in data:
            out["text"] = data.get("text")
        if "package" in data:
            out["package"] = data.get("package")
        return out
    timeout_hit = bool(queued.get("timeout"))
    return {
        "ok": True,
        "bridge": "kyros_apk_accessibility_service",
        "queued": True,
        "executed": False,
        "connected": connected,
        "timeout": timeout_hit,
        "timeout_seconds": queued.get("timeout_seconds"),
        "instruction": clean,
        "action_id": action_id,
        "item": queued.get("item") if isinstance(queued.get("item"), dict) else {},
        "note": (
            "Sent to AccessibilityService, but no confirmation arrived in time."
            if timeout_hit
            else "Queued; enable Kyros Accessibility Service in Android Settings to execute UI actions."
        ),
    }


ALL_DEVICE_TOOLS = [
    toggle_flashlight,
    set_brightness,
    set_volume,
    vibrate_phone,
    get_battery_status,
    read_sensors,
    take_photo,
    get_recent_sms,
    send_sms,
    send_whatsapp_message,
    make_phone_call,
    save_contact,
    search_contacts,
    get_gps_location,
    speak_tts,
    get_set_clipboard,
    send_notification,
    open_android_app,
    set_device_timer,
    run_antigem_command,
    forward_to_accessibility_service,
]

TOOL_MAP: Dict[str, Callable[..., Any]] = {fn.__name__: fn for fn in ALL_DEVICE_TOOLS}
