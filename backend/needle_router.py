"""Lightweight Needle 3 offline device-action router & HTTP microservice for KYROS."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

# Must sanitize Android env and disable telemetry BEFORE importing needle
os.environ.pop("ANDROID_ROOT", None)
os.environ.pop("ANDROID_DATA", None)
os.environ["NEEDLE_TELEMETRY"] = "0"
os.environ["DO_NOT_TRACK"] = "1"

# Ensure backend package is importable if run directly as a script
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_THIS_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from backend.automation import plan_ui_steps  # noqa: E402
from backend.device_tools import ALL_DEVICE_TOOLS, TOOL_MAP, ensure_termux_path  # noqa: E402

ensure_termux_path()

try:
    import needle  # type: ignore  # noqa: E402
except Exception:  # pragma: no cover - proot needle venv only
    needle = None  # type: ignore

DEFAULT_HOST = os.environ.get("NEEDLE_ROUTER_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("NEEDLE_ROUTER_PORT", "8085"))
DEFAULT_CONFIDENCE_THRESHOLD = float(os.environ.get("NEEDLE_CONFIDENCE_THRESHOLD", "0.45"))
LFM_FALLBACK_URL = os.environ.get("KYROS_LFM_BASE_URL", "http://127.0.0.1:8080/v1")

# Semantic relevance guard prevents cactus_needle from forcing casual queries like "how" -> get_gps_location
_TOOL_DOMAIN_PATTERNS: Dict[str, re.Pattern[str]] = {
    "toggle_flashlight": re.compile(r"\b(flashlight|torch|flash\s*light)\b", re.I),
    "set_brightness": re.compile(r"\b(brightness|dim\s+screen|brighten\s+screen|auto\s+brightness)\b", re.I),
    "set_volume": re.compile(r"\b(volume|mute|unmute|louder|quieter|ring\s*volume|media\s*volume)\b", re.I),
    "vibrate_phone": re.compile(r"\b(vibrate|vibration|haptic|buzz)\b", re.I),
    "get_battery_status": re.compile(r"\b(battery|charging|charge\s*level|power\s*status)\b", re.I),
    "read_sensors": re.compile(r"\b(sensor|sensors|accelerometer|gyroscope|magnetometer|light\s*sensor)\b", re.I),
    "take_photo": re.compile(r"\b(take\s+(?:a\s+)?(?:photo|picture|pic|selfie)|snap\s+photo|capture\s+photo)\b", re.I),
    "get_recent_sms": re.compile(r"\b(sms|text\s*messages?|inbox|recent\s*messages?|unread\s*messages?)\b", re.I),
    "send_sms": re.compile(r"\b(send\s+(?:an?\s+)?sms|send\s+(?:a\s+)?text|message\s+to\s+\+?\d+)\b", re.I),
    "send_whatsapp_message": re.compile(r"\bwhatsapp\b.*\b(?:message|send|text|draft)\b|\bsend\s+(?:a\s+)?whatsapp\b", re.I),
    "make_phone_call": re.compile(r"\b(call|dial|phone|ring)\b", re.I),
    "search_contacts": re.compile(r"\b(contact|contacts|phonebook|find\s+number|save\s+contact|add\s+contact)\b", re.I),
    "save_contact": re.compile(r"\b(?:save|add|store)\s+(?:new\s+)?(?:contact|number)\b", re.I),
    "get_gps_location": re.compile(r"\b(gps|location|where\s+am\s+i|coordinates|latitude|longitude)\b", re.I),
    "speak_tts": re.compile(r"\b(speak\s+aloud|say\s+out\s+loud|read\s+aloud|tts)\b", re.I),
    "get_set_clipboard": re.compile(r"\b(clipboard|copied\s+text|paste\s+board)\b", re.I),
    "send_notification": re.compile(r"\b(send\s+(?:a\s+)?notification|notify\s+me|create\s+alert)\b", re.I),
    "open_android_app": re.compile(r"\b(open|launch|start|search\s+.+\s+on|play\s+.+\s+on)\b", re.I),
    "set_device_timer": re.compile(r"\b(timer|set\s+(?:a\s+)?timer|\d+\s*(?:min|minute|minutes|sec|second|seconds|hour|hr|hrs)\s+timer)\b", re.I),
    "run_antigem_command": re.compile(r"\b(git\s+(?:status|log|branch|diff)|antigem\s+command|workspace\s+ls|list\s+files)\b", re.I),
    "forward_to_accessibility_service": re.compile(
        r"\b(tap|click|swipe|scroll|press|subscribe|go\s+home|go\s+back|recent\s+apps|take\s+screenshot|read\s+(?:the\s+)?screen|lock\s+screen|type|accessibility)\b",
        re.I,
    ),
}

_PURE_CHAT_PREFIX_RE = re.compile(
    r"^(?:how|why|what|who|when|where\s+is\s+(?!my\s+location|my\s+phone)|hi|hello|hey|thanks|thank\s+you|ok|okay|explain|define|write|make|build|create)\b",
    re.I,
)


def _is_tool_relevant(prompt: str, tool_name: str) -> bool:
    clean = " ".join((prompt or "").split()).strip()
    if len(clean) < 3:
        return False
    pat = _TOOL_DOMAIN_PATTERNS.get(tool_name)
    if pat is not None:
        return bool(pat.search(clean))
    return not bool(_PURE_CHAT_PREFIX_RE.match(clean))


def _norm_prompt(prompt: str) -> str:
    clean = " ".join((prompt or "").split()).strip().strip(" .!?")
    clean = re.sub(r"^(?:hey\s+kyros|kyros|please|can\s+you|could\s+you)\s+", "", clean, flags=re.I).strip()
    return clean


def _percent_to_brightness(raw: str) -> str:
    val = str(raw or "").strip().lower().rstrip("%")
    if val in ("auto", "automatic"):
        return "auto"
    if val in ("max", "maximum", "full", "brightest"):
        return "255"
    if val in ("min", "minimum", "lowest", "dim"):
        return "0"
    m = re.search(r"\d+", val)
    if not m:
        return "128"
    num = int(m.group(0))
    if "%" in str(raw) or num <= 100:
        num = round(max(0, min(100, num)) * 255 / 100)
    return str(max(0, min(255, num)))


def _percent_to_volume(raw: str) -> int:
    val = str(raw or "").strip().lower().rstrip("%")
    if val in ("max", "maximum", "full"):
        return 15
    if val in ("min", "minimum"):
        return 0
    m = re.search(r"\d+", val)
    if not m:
        return 8
    num = int(m.group(0))
    if "%" in str(raw) or num > 15:
        return round(max(0, min(100, num)) * 15 / 100)
    return max(0, min(15, num))


_DURATION_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.I,
)


def _parse_duration_seconds(text: str) -> int:
    raw = str(text or "").strip().lower()
    if not raw:
        return 0
    total = 0.0
    for num, unit in _DURATION_UNIT_RE.findall(raw):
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


def _fast_single_deterministic(cleaned: str) -> Optional[List[Dict[str, Any]]]:
    lower = cleaned.lower()
    if not cleaned:
        return None

    # Timers ("set timer for 10 min", "10 minute timer", optional label)
    m_timer = re.match(
        r"^(?:set|start|create)\s+(?:a\s+|an\s+)?timer(?:\s+(?:for|of))?\s+(.+?)(?:\s+(?:called|labeled|labelled|named|for)\s+(.+))?$",
        cleaned,
        re.I,
    )
    if not m_timer:
        m_timer = re.match(
            r"^(.+?)\s+timer(?:\s+(?:called|labeled|labelled|named|for)\s+(.+))?$",
            cleaned,
            re.I,
        )
    if m_timer and "set_device_timer" in TOOL_MAP:
        duration_text = m_timer.group(1).strip()
        label = (m_timer.group(2) or "").strip()
        secs = _parse_duration_seconds(duration_text)
        if secs > 0:
            return [{
                "name": "set_device_timer",
                "arguments": {"duration_text": duration_text, "seconds": secs, "label": label},
            }]

    # "type/append <text> in <app>" -> open app + accessibility typing
    m_type_in = re.match(r"^(type|write|append)\s+(.+?)\s+(?:in|into)\s+([a-zA-Z0-9 ._:-]+)$", cleaned, re.I)
    if m_type_in and "open_android_app" in TOOL_MAP and "forward_to_accessibility_service" in TOOL_MAP:
        verb = m_type_in.group(1).lower()
        typed_text = m_type_in.group(2).strip().strip('"\'')
        app_name = m_type_in.group(3).strip()
        if typed_text and app_name:
            prefix = "append " if verb == "append" else "type "
            return [
                {"name": "open_android_app", "arguments": {"app_name": app_name, "query": ""}},
                {"name": "forward_to_accessibility_service", "arguments": {"instruction": prefix + typed_text}},
            ]

    # Save contact ("save contact Mom 9876543210")
    m_save = re.match(
        r"^(?:save|add|store)\s+(?:new\s+)?(?:contact|number)\s+([A-Za-z][A-Za-z0-9 ._'-]{1,40}?)\s+(\+?[0-9][0-9\s-]{4,18})$",
        cleaned,
        re.I,
    )
    if m_save and "save_contact" in TOOL_MAP:
        return [{"name": "save_contact", "arguments": {"name": m_save.group(1).strip(), "phone_number": m_save.group(2).strip()}}]

    # WhatsApp draft message ("whatsapp Mom hi", "send whatsapp message to Mom saying hi", "message Mom on whatsapp saying hi")
    if re.search(r"\b(?:whatsapp|wa)\b", cleaned, re.I) and "send_whatsapp_message" in TOOL_MAP:
        m_wa = re.match(
            r"^(?:send\s+)?whatsapp\s+(?:message\s+)?(?:to\s+)?(.+?)(?:\s+(?:saying|that|message)\s+|\s*:\s*)(.+)$",
            cleaned,
            re.I,
        )
        if not m_wa:
            m_wa = re.match(
                r"^(?:message|text)\s+(.+?)\s+on\s+whatsapp(?:\s+(?:saying|that)\s+|\s*:\s*)(.+)$",
                cleaned,
                re.I,
            )
        if not m_wa:
            m_wa = re.match(
                r"^(?:send\s+)?(?:a\s+)?(?:whatsapp\s+)?(?:message|text)\s+(?:to\s+)?(.+?)(?:\s*:\s*|\s+(?:saying|that)\s+)(.+)$",
                cleaned,
                re.I,
            )
        if not m_wa and re.match(r"^(?:send\s+)?whatsapp\s+(?!call\b)", cleaned, re.I):
            m_wa = re.match(
                r"^(?:send\s+)?whatsapp\s+(?:message\s+)?(?:to\s+)?"
                r"(\+?[0-9][0-9\s-]{4,18}|[A-Za-z][A-Za-z0-9._'-]{0,30})\s+(.+)$",
                cleaned,
                re.I,
            )
        if m_wa:
            who = re.sub(r"\s+(?:on|via)\s+(?:whatsapp|wa)$", "", m_wa.group(1).strip(), flags=re.I).strip()
            return [{"name": "send_whatsapp_message", "arguments": {
                "contact_or_phone": who,
                "message": m_wa.group(2).strip(),
            }}]

    # Send SMS / text (number or saved contact name)
    m_sms = re.match(
        r"^(?:send\s+)?(?:an?\s+)?(?:sms|text|message)\s+(?:message\s+)?(?:to\s+)?(.+?)\s+(?:saying|that|:|-)\s*(.+)$",
        cleaned,
        re.I,
    )
    if m_sms and "send_sms" in TOOL_MAP:
        target = m_sms.group(1).strip()
        if target.lower() not in ("me", "this", "it"):
            return [{"name": "send_sms", "arguments": {"phone_number": target, "message": m_sms.group(2).strip()}}]
    m_sms_num = re.match(
        r"^(?:send\s+)?(?:an?\s+)?(?:sms|text)\s+(?:message\s+)?(?:to\s+)?(\+?[0-9][0-9\s-]{4,18}?)\s+(?:saying|that|:|-)?\s*(.+)$",
        cleaned,
        re.I,
    )
    if m_sms_num and "send_sms" in TOOL_MAP:
        return [{"name": "send_sms", "arguments": {"phone_number": re.sub(r"[^0-9+]", "", m_sms_num.group(1)), "message": m_sms_num.group(2).strip()}}]

    # Call or dial contact / number
    m_call = re.match(
        r"^(?:(?:make|place)\s+(?:a\s+)?(?:phone\s+)?call\s+(?:to\s+)?|(?:call|dial|ring)\s+)"
        r"([+0-9A-Za-z][+0-9A-Za-z\s._'-]{1,40})$",
        cleaned,
        re.I,
    )
    if m_call:
        target = m_call.group(1).strip()
        if target.lower() not in ("me", "back", "it", "this", "that") and "make_phone_call" in TOOL_MAP:
            # If target is a name and we have a contact for it, supply both fields
            args: Dict[str, Any] = {"phone_number": target, "contact_name": target if not re.search(r"\d", target) else ""}
            return [{"name": "make_phone_call", "arguments": args}]

    # Flashlight / torch
    m_torch = re.match(
        r"^(?:(?:turn|switch)\s+(on|off)\s+(?:the\s+)?(?:flashlight|torch)|(?:turn\s+)?(?:the\s+)?(?:flashlight|torch)\s+(on|off)|(flashlight|torch)\s+(on|off))$",
        cleaned,
        re.I,
    )
    if m_torch and "toggle_flashlight" in TOOL_MAP:
        state = next((g for g in m_torch.groups() if g and g.lower() in ("on", "off")), "on")
        return [{"name": "toggle_flashlight", "arguments": {"state": state.lower()}}]

    # Brightness
    m_bright = re.match(
        r"^(?:set|change|adjust|make|put)\s+(?:the\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(auto|automatic|max(?:imum)?|min(?:imum)?|full|brightest|dim|\d+\s*%?)$",
        cleaned,
        re.I,
    )
    if not m_bright:
        m_bright = re.match(r"^(?:screen\s+)?brightness\s+(?:to\s+)?(auto|automatic|max(?:imum)?|min(?:imum)?|\d+\s*%?)$", cleaned, re.I)
    if m_bright and "set_brightness" in TOOL_MAP:
        return [{"name": "set_brightness", "arguments": {"level_or_auto": _percent_to_brightness(m_bright.group(1))}}]
    if re.match(r"^(?:dim|brighten)\s+(?:the\s+)?screen$", lower, re.I) and "set_brightness" in TOOL_MAP:
        return [{"name": "set_brightness", "arguments": {"level_or_auto": "0" if lower.startswith("dim") else "255"}}]

    # Volume: mute/unmute/set percentage
    if re.match(r"^(?:mute|silence)\s*(?:the\s+)?(?:media\s+|music\s+)?(?:volume|sound|audio)?$|^(?:set\s+)?(?:media\s+|music\s+)?volume\s+(?:to\s+)?(?:0|zero|mute)$", lower):
        if "set_volume" in TOOL_MAP:
            return [{"name": "set_volume", "arguments": {"stream": "music", "level": 0}}]
    if re.match(r"^(?:unmute|restore)\s*(?:the\s+)?(?:media\s+|music\s+)?(?:volume|sound|audio)?$", lower) and "set_volume" in TOOL_MAP:
        return [{"name": "set_volume", "arguments": {"stream": "music", "level": 8}}]
    m_vol = re.match(
        r"^(?:set|change|adjust|turn|put)\s+(?:the\s+)?(?:media\s+|music\s+)?volume\s+(?:(up|down)\s*)?(?:to\s+)?(\d+\s*%?|max(?:imum)?|min(?:imum)?|full)$",
        cleaned,
        re.I,
    )
    if not m_vol:
        m_vol = re.match(
            r"^(?:set\s+)?(?:media\s+|music\s+)?volume\s+(?:to\s+)?(\d+\s*%?|max(?:imum)?|min(?:imum)?|full)$",
            cleaned,
            re.I,
        )
    if m_vol and "set_volume" in TOOL_MAP:
        level_raw = m_vol.group(m_vol.lastindex or 1)
        return [{"name": "set_volume", "arguments": {"stream": "music", "level": _percent_to_volume(level_raw)}}]
    m_vol_up = re.match(r"^(?:turn\s+)?(?:volume|sound)\s+(up|down)$|^(increase|decrease|raise|lower)\s+(?:the\s+)?volume$", lower)
    if m_vol_up and "set_volume" in TOOL_MAP:
        up = any(g in ("up", "increase", "raise") for g in m_vol_up.groups() if g)
        return [{"name": "set_volume", "arguments": {"stream": "music", "level": 12 if up else 4}}]

    # Vibrate
    m_vib = re.match(r"^(?:vibrate|buzz)(?:\s+(?:the\s+|my\s+)?phone)?(?:\s+(?:for\s+)?(\d+)\s*(?:ms|milliseconds?)?)?$", cleaned, re.I)
    if m_vib and "vibrate_phone" in TOOL_MAP:
        dur = int(m_vib.group(1)) if m_vib.group(1) else 400
        return [{"name": "vibrate_phone", "arguments": {"duration_ms": dur}}]

    # Battery
    if re.match(r"^(?:check|show|tell\s+me|get|what(?:'s|\s+is))?\s*(?:the\s+|my\s+)?(?:battery(?:\s+(?:status|level|percentage))?|charging\s+status)$", lower) and "get_battery_status" in TOOL_MAP:
        return [{"name": "get_battery_status", "arguments": {}}]

    # Sensors
    m_sensor = re.match(r"^(?:read|check|show|get)?\s*(?:the\s+|my\s+)?(sensors?|accelerometer|gyroscope|magnetometer|light\s+sensor)$", lower)
    if m_sensor and "read_sensors" in TOOL_MAP:
        return [{"name": "read_sensors", "arguments": {"sensor_names": m_sensor.group(1)}}]

    # Photo
    if re.match(r"^(?:take|capture|snap)\s+(?:a\s+)?(?:photo|picture|pic|selfie)$", lower) and "take_photo" in TOOL_MAP:
        return [{"name": "take_photo", "arguments": {}}]

    # Recent SMS
    if re.match(r"^(?:read|check|show|get|list)\s+(?:my\s+)?(?:recent\s+)?(?:sms|texts?|text\s+messages?|messages?)$", lower) and "get_recent_sms" in TOOL_MAP:
        return [{"name": "get_recent_sms", "arguments": {"limit": 5}}]

    # Contacts
    m_contact = re.match(r"^(?:search|find|show|check|look\s*up)\s+(?:my\s+)?contacts?(?:\s+(?:for\s+)?(.+))?$", cleaned, re.I)
    if m_contact and "search_contacts" in TOOL_MAP:
        return [{"name": "search_contacts", "arguments": {"query": (m_contact.group(1) or "").strip()}}]

    # GPS / location
    if re.match(r"^(?:where\s+am\s+i|get\s+(?:my\s+)?(?:location|gps)|check\s+(?:my\s+)?(?:location|gps)|gps)$", lower) and "get_gps_location" in TOOL_MAP:
        return [{"name": "get_gps_location", "arguments": {}}]

    # Clipboard
    if re.match(r"^(?:get|show|read|paste)\s+(?:the\s+)?clipboard$", lower) and "get_set_clipboard" in TOOL_MAP:
        return [{"name": "get_set_clipboard", "arguments": {"action": "get"}}]
    m_clip = re.match(r"^(?:set|write|copy)\s+(?:to\s+)?clipboard\s+(.+)$", cleaned, re.I)
    if m_clip and "get_set_clipboard" in TOOL_MAP:
        return [{"name": "get_set_clipboard", "arguments": {"action": "set", "text": m_clip.group(1).strip()}}]

    # Notification
    m_notif = re.match(r"^(?:send|show|create)\s+(?:a\s+)?notification(?:\s+(?:saying|that|:)?\s*(.+))?$", cleaned, re.I)
    if m_notif and "send_notification" in TOOL_MAP:
        return [{"name": "send_notification", "arguments": {"title": "KYROS", "content": (m_notif.group(1) or "Notification").strip()}}]

    # Speak aloud
    m_say = re.match(r"^(?:say|speak|read\s+aloud)\s+(.+)$", cleaned, re.I)
    if m_say and "speak_tts" in TOOL_MAP and not re.match(r"^(?:hi|hello|hey)$", m_say.group(1).strip(), re.I):
        return [{"name": "speak_tts", "arguments": {"text": m_say.group(1).strip()}}]

    # Compound open app + in-app query ("open youtube and search lofi")
    m_compound = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?([a-z0-9 ._:-]+?)\s+(?:app\s+)?(?:and\s+(?:then\s+)?)?(?:search|find|look\s*up|play|watch)\s+(.+)$",
        cleaned,
        re.I,
    )
    if m_compound and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {"app_name": m_compound.group(1).strip(), "query": m_compound.group(2).strip()}}]

    # In-app search/play ("search lofi on youtube", "play song on spotify")
    m_on = re.match(r"^(?:search|find|look\s*up|play|watch)\s+(.+?)\s+(?:on|in)\s+([a-z0-9 ._:-]+)$", cleaned, re.I)
    if m_on and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {"app_name": m_on.group(2).strip(), "query": m_on.group(1).strip()}}]

    # Navigation / maps
    m_nav = re.match(r"^(?:navigate\s+to|directions\s+to|maps\s+search)\s+(.+)$", cleaned, re.I)
    if m_nav and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {"app_name": "maps", "query": m_nav.group(1).strip()}}]

    # Accessibility / on-screen UI actions
    if re.match(r"^(?:go\s+home|press\s+home|home\s+screen)$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "go home"}}]
    if re.match(r"^(?:go\s+back|press\s+back|navigate\s+back)$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "go back"}}]
    if re.match(r"^(?:show\s+)?recent\s+apps$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "recent apps"}}]
    if re.match(r"^(?:take\s+)?(?:a\s+)?screenshot$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "screenshot"}}]
    if re.match(r"^(?:lock\s+(?:the\s+)?screen|lock\s+phone)$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "lock screen"}}]
    if re.match(
        r"^(?:read|show|get|scan|dump|inspect)\s+(?:the\s+|my\s+|this\s+)?(?:screen(?:\s+(?:text|content|nodes))?|ui\s+hierarchy|"
        r"chatgpt(?:\s+(?:chat|conversation|screen))?|(?:this|current)\s+(?:chat|conversation|screen|page))$",
        lower,
    ) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "read screen"}}]
    if re.match(r"^(?:what(?:'s|\s+is)\s+on\s+(?:my|the)\s+screen|read\s+(?:my|the)\s+chat)$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": "read screen"}}]
    m_find_click = re.match(r"^(?:find|locate|scroll\s+to)\s+(.+?)\s+and\s+(?:tap|click|press)(?:\s+(?:on\s+)?(.+))?$", cleaned, re.I)
    if m_find_click and "forward_to_accessibility_service" in TOOL_MAP:
        second = (m_find_click.group(2) or "").strip()
        target = m_find_click.group(1).strip() if second.lower() in ("", "it", "that", "this", "the button") else second
        return [{"name": "forward_to_accessibility_service", "arguments": {
            "instruction": f"find {target} and click",
        }}]
    if re.match(r"^append\s+.+$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": cleaned}}]
    if re.match(r"^scroll\s+(?:down|up)$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": cleaned}}]
    if re.match(r"^(?:tap|click|press|swipe|scroll|type|write)\s+.+$", lower) and "forward_to_accessibility_service" in TOOL_MAP:
        return [{"name": "forward_to_accessibility_service", "arguments": {"instruction": cleaned}}]

    # Wi-Fi / Bluetooth toggle requests -> open matching Android Settings panel honestly
    m_toggle = re.match(r"^(?:turn|switch)\s+(?:on|off)\s+(wi-?fi|wifi|bluetooth)$", lower)
    if m_toggle and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {
            "app_name": "settings",
            "query": "bluetooth" if "bluetooth" in m_toggle.group(1) else "wifi",
        }}]

    # Open settings panel ("open settings wifi")
    m_set = re.match(r"^(?:open\s+)?(?:android\s+)?settings\s+([a-z-]+)$", lower)
    if m_set and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {"app_name": "settings", "query": m_set.group(1).strip()}}]

    # Website / URL
    m_url = re.match(r"^(?:open\s+(?:url|website|site|link)|browse|visit|go\s+to)\s+([^\s]+)$", cleaned, re.I)
    if m_url and "open_android_app" in TOOL_MAP:
        return [{"name": "open_android_app", "arguments": {"app_name": "browser", "query": m_url.group(1).strip()}}]

    # Open / launch app or domain
    m_open = re.match(r"^(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._:/-]{2,64}?)(?:\s+app)?$", cleaned, re.I)
    if m_open and "open_android_app" in TOOL_MAP:
        target = m_open.group(1).strip()
        if re.match(r"^https?://", target, re.I) or (
            "." in target
            and not target.startswith(("com.", "org.", "in.", "net.", "ru.", "io.", "me."))
            and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", target, re.I)
        ):
            return [{"name": "open_android_app", "arguments": {"app_name": "browser", "query": target}}]
        return [{"name": "open_android_app", "arguments": {"app_name": target, "query": ""}}]

    return None


def _fast_deterministic_calls(prompt: str) -> Optional[List[Dict[str, Any]]]:
    """Fast offline NLU fallback so Needle 3 automation works even when the tiny model
    under-confidently routes common device/UI commands."""
    clean = _norm_prompt(prompt)
    if not clean:
        return None

    # Multi-action device commands ("set timer for 10 min and open yt", "open clock and ...").
    # Split first when every clause resolves independently; otherwise try single-command patterns
    # such as "open youtube and search lofi".
    if re.search(r"\s+(?:and\s+then|then|and)\s+", clean, re.I) and not re.match(
        r"^(?:call|dial|ring|send|save|add|store)\b", clean, re.I
    ):
        parts = [p.strip() for p in re.split(r"\s+(?:and\s+then|then|and)\s+", clean, flags=re.I) if p.strip()]
        if 2 <= len(parts) <= 4:
            combined: List[Dict[str, Any]] = []
            all_ok = True
            for part in parts:
                one = _fast_single_deterministic(part)
                if not one:
                    all_ok = False
                    break
                combined.extend(one)
            if all_ok and combined:
                return combined

    return _fast_single_deterministic(clean)


_ENGINE_LOCK = threading.Lock()
_ENGINE_INSTANCE: Optional[needle.Needle] = None
_ENGINE_GEN: Optional[int] = None
_ENGINE_ERROR: Optional[str] = None


def get_needle_engine() -> Any:
    global _ENGINE_INSTANCE, _ENGINE_GEN, _ENGINE_ERROR
    if needle is None:
        raise RuntimeError("cactus-needle package is only installed inside Ubuntu /root/needle-venv.")
    with _ENGINE_LOCK:
        if _ENGINE_INSTANCE is not None:
            return _ENGINE_INSTANCE
        preferred = int(os.environ.get("NEEDLE_GENERATION", "3"))
        gens = [preferred] + ([2] if preferred != 2 else [])
        last_exc: Optional[Exception] = None
        for gen in gens:
            try:
                _ENGINE_INSTANCE = needle.Needle(
                    tools=ALL_DEVICE_TOOLS,
                    generation=gen,
                    stateless=True,
                )
                _ENGINE_GEN = gen
                _ENGINE_ERROR = None
                return _ENGINE_INSTANCE
            except Exception as exc:
                last_exc = exc
                _ENGINE_ERROR = f"gen={gen}: {exc}"
        raise RuntimeError(f"Failed to initialize Needle engine: {last_exc}")


def _query_lfm_fallback(prompt: str, timeout: float = 20.0) -> Dict[str, Any]:
    url = f"{LFM_FALLBACK_URL.rstrip('/')}/chat/completions"
    payload = {
        "model": "LFM2.5-230M-Q4_K_M.gguf",
        "messages": [
            {"role": "system", "content": "You are KYROS (Kairos), an offline-capable J.A.R.V.I.S.-style personal AI assistant created by Mr. Sandeep Kumar. Be calm, concise, loyal, and context-aware."},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 256,
        "temperature": 0.4,
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
            choices = body.get("choices") or []
            text = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                text = str(msg.get("content") or "").strip()
            return {"ok": True, "endpoint": url, "text": text, "raw": body}
    except Exception as exc:
        return {"ok": False, "endpoint": url, "error": str(exc)}


def route_and_execute(
    prompt: str,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    execute: bool = True,
    auto_fallback: bool = False,
    protected_tools: Optional[List[str]] = None,
) -> Dict[str, Any]:
    clean = str(prompt or "").strip()
    if not clean:
        return {"ok": False, "error": "prompt is required"}

    fast_calls = _fast_deterministic_calls(clean)
    if fast_calls:
        calls = fast_calls
        conf: Optional[float] = 1.0
        conf_ok = True
        raw: Dict[str, Any] = {}
    else:
        engine = get_needle_engine()
        with _ENGINE_LOCK:
            raw = engine.complete(clean)

        raw_calls: List[Dict[str, Any]] = list(raw.get("function_calls") or [])
        calls = [c for c in raw_calls if _is_tool_relevant(clean, str(c.get("name") or ""))]
        conf = raw.get("confidence")
        # Small models often emit the right tool with modest confidence. If every
        # returned call passes the semantic domain guard, accept down to a lower bound.
        accept_floor = min(float(confidence_threshold), 0.18)
        conf_ok = True if conf is None else float(conf) >= accept_floor
        if calls and str(raw.get("type") or "call") == "call":
            conf_ok = True if conf is None else float(conf) >= accept_floor
        elif not calls:
            conf_ok = False

    if calls and conf_ok:
        protected = set(protected_tools or [])
        blocked_calls = [c for c in calls if str(c.get("name") or "") in protected]
        if execute and blocked_calls:
            return {
                "ok": True,
                "routed": "needle",
                "requires_approval": True,
                "generation": _ENGINE_GEN,
                "confidence": conf,
                "threshold": confidence_threshold,
                "function_calls": calls,
                "blocked_tools": [str(c.get("name") or "") for c in blocked_calls],
                "results": [],
            }
        results: List[Dict[str, Any]] = []
        if execute:
            prev_name = ""
            for call in calls:
                name = str(call.get("name") or "")
                args = call.get("arguments") or {}
                if prev_name == "open_android_app" and name == "forward_to_accessibility_service":
                    # Let the newly launched app surface its window before UI automation runs.
                    time.sleep(0.9)
                fn = TOOL_MAP.get(name)
                if fn is None:
                    results.append({"tool": name, "ok": False, "error": f"Unknown tool: {name}"})
                    continue
                try:
                    out = fn(**args) if isinstance(args, dict) else fn()
                    results.append({"tool": name, "arguments": args, "output": out})
                except Exception as exc:
                    results.append({"tool": name, "arguments": args, "ok": False, "error": str(exc)})
                prev_name = name
        return {
            "ok": True,
            "routed": "needle",
            "dry_run": not execute,
            "generation": _ENGINE_GEN,
            "confidence": conf,
            "threshold": confidence_threshold,
            "function_calls": calls,
            "results": results,
            "metrics": {
                "prefill_tps": raw.get("prefill_tps"),
                "decode_tps": raw.get("decode_tps"),
                "peak_ram_mb": raw.get("peak_ram_mb"),
            },
        }

    out: Dict[str, Any] = {
        "ok": True,
        "routed": "fallback",
        "generation": _ENGINE_GEN,
        "confidence": conf,
        "threshold": confidence_threshold,
        "function_calls": calls,
        "fallback_endpoint": LFM_FALLBACK_URL,
    }
    if auto_fallback:
        out["fallback_response"] = _query_lfm_fallback(clean)
    return out


class NeedleRouterHandler(BaseHTTPRequestHandler):
    server_version = "KyrosNeedleRouter/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            try:
                get_needle_engine()
                self._send_json({
                    "ok": True,
                    "service": "needle-router",
                    "generation": _ENGINE_GEN,
                    "tool_count": len(ALL_DEVICE_TOOLS),
                    "fallback_endpoint": LFM_FALLBACK_URL,
                })
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return

        if self.path == "/tools":
            tools = [getattr(fn, "_needle_tool", {"name": fn.__name__}) for fn in ALL_DEVICE_TOOLS]
            self._send_json({"ok": True, "tools": tools})
            return

        self._send_json({"ok": False, "error": "Not found"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/device-action":
            self._send_json({"ok": False, "error": "Not found"}, status=404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=400)
            return

        prompt = str(body.get("prompt") or "").strip()
        execute = bool(body.get("execute", True))
        auto_fallback = bool(body.get("auto_fallback", False))
        threshold = float(body.get("confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD))
        protected_tools = body.get("protected_tools")
        if not isinstance(protected_tools, list):
            protected_tools = None
        try:
            res = route_and_execute(
                prompt=prompt,
                confidence_threshold=threshold,
                execute=execute,
                auto_fallback=auto_fallback,
                protected_tools=[str(x) for x in protected_tools] if protected_tools else None,
            )
            self._send_json(res, status=200 if res.get("ok") else 400)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=500)


def main() -> None:
    parser = argparse.ArgumentParser(description="KYROS Needle 3 offline device-action router")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--self-test", action="store_true", help="Run offline self-test and exit")
    args = parser.parse_args()

    if args.self_test:
        from backend.device_tools import get_battery_status

        battery = get_battery_status()
        dry = route_and_execute("check battery and turn on flashlight", execute=False)
        print(json.dumps({"battery_direct": battery, "dry_run_route": dry}, indent=2, default=str))
        return

    # Warm up engine on startup so first request is instant
    get_needle_engine()
    srv = ThreadingHTTPServer((args.host, args.port), NeedleRouterHandler)
    print(f"Needle router listening on http://{args.host}:{args.port} (gen={_ENGINE_GEN}, tools={len(ALL_DEVICE_TOOLS)})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
