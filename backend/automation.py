"""KYROS V1 Offline Needle 3 Precision Planner + Artemis Android/Termux Automation Engine."""

from __future__ import annotations

import json
import os
import re
import shutil
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

from .config import validate_endpoint_url
from .termux_bridge import _run_argv

PKG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$")

# Offline known Android app catalog + in-app URI / query builders
APP_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "youtube",
        "name": "YouTube",
        "aliases": ["youtube", "yt"],
        "packages": ["com.google.android.youtube", "app.revanced.android.youtube"],
        "search_uri": lambda q: f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}",
        "supports_query": True,
    },
    {
        "id": "whatsapp",
        "name": "WhatsApp",
        "aliases": ["whatsapp", "wa"],
        "packages": ["com.whatsapp", "com.whatsapp.w4b"],
        "search_uri": lambda q: f"https://wa.me/?text={urllib.parse.quote(q)}",
        "supports_query": True,
        "external_message": True,
    },
    {
        "id": "telegram",
        "name": "Telegram",
        "aliases": ["telegram", "tg"],
        "packages": ["org.telegram.messenger", "org.telegram.plus"],
        "search_uri": lambda q: f"https://t.me/{urllib.parse.quote(q.lstrip('@'))}",
        "supports_query": True,
    },
    {
        "id": "instagram",
        "name": "Instagram",
        "aliases": ["instagram", "insta", "ig"],
        "packages": ["com.instagram.android"],
        "search_uri": lambda q: f"https://www.instagram.com/{urllib.parse.quote(q.lstrip('@'))}/",
        "supports_query": True,
    },
    {
        "id": "spotify",
        "name": "Spotify",
        "aliases": ["spotify"],
        "packages": ["com.spotify.music"],
        "search_uri": lambda q: f"spotify:search:{urllib.parse.quote(q)}",
        "supports_query": True,
    },
    {
        "id": "maps",
        "name": "Google Maps",
        "aliases": ["maps", "google maps", "map"],
        "packages": ["com.google.android.apps.maps"],
        "search_uri": lambda q: f"geo:0,0?q={urllib.parse.quote(q)}",
        "supports_query": True,
    },
    {
        "id": "chrome",
        "name": "Chrome",
        "aliases": ["chrome", "browser"],
        "packages": ["com.android.chrome", "org.mozilla.firefox", "com.brave.browser"],
        "search_uri": lambda q: (
            q if re.match(r"^https?://", q, re.I)
            else f"https://{q}" if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", q, re.I)
            else f"https://duckduckgo.com/?q={urllib.parse.quote_plus(q)}"
        ),
        "supports_query": True,
    },
    {
        "id": "chatgpt",
        "name": "ChatGPT",
        "aliases": ["chatgpt", "gpt"],
        "packages": ["com.openai.chatgpt"],
        "supports_query": False,
    },
    {
        "id": "rapido",
        "name": "Rapido",
        "aliases": ["rapido", "rapido bike", "rapido auto"],
        "packages": ["com.rapido.passenger"],
        "supports_query": False,
    },
    {
        "id": "minecraft",
        "name": "Minecraft",
        "aliases": ["minecraft", "mcpe"],
        "packages": ["com.mojang.minecraftpe"],
        "supports_query": False,
    },
    {
        "id": "gmail",
        "name": "Gmail",
        "aliases": ["gmail", "mail", "email"],
        "packages": ["com.google.android.gm"],
        "search_uri": lambda q: f"mailto:?subject={urllib.parse.quote(q)}",
        "supports_query": True,
        "external_message": True,
    },
    {
        "id": "settings",
        "name": "Android Settings",
        "aliases": ["settings", "system settings", "android settings"],
        "packages": ["com.android.settings"],
        "settings_actions": {
            "wifi": "android.settings.WIFI_SETTINGS",
            "wi-fi": "android.settings.WIFI_SETTINGS",
            "bluetooth": "android.settings.BLUETOOTH_SETTINGS",
            "display": "android.settings.DISPLAY_SETTINGS",
            "sound": "android.settings.SOUND_SETTINGS",
            "battery": "android.settings.BATTERY_SAVER_SETTINGS",
            "apps": "android.settings.APPLICATION_SETTINGS",
            "storage": "android.settings.INTERNAL_STORAGE_SETTINGS",
            "accessibility": "android.settings.ACCESSIBILITY_SETTINGS",
        },
        "supports_query": True,
    },
    {
        "id": "camera",
        "name": "Camera",
        "aliases": ["camera", "cam"],
        "packages": ["com.android.camera", "com.google.android.GoogleCamera", "org.codeaurora.snapcam"],
        "supports_query": False,
    },
    {
        "id": "clock",
        "name": "Clock",
        "aliases": ["clock", "alarm", "timer"],
        "packages": ["com.android.deskclock", "com.google.android.deskclock"],
        "supports_query": False,
    },
    {
        "id": "calculator",
        "name": "Calculator",
        "aliases": ["calculator", "calc"],
        "packages": ["com.miui.calculator", "com.google.android.calculator", "com.android.calculator2"],
        "supports_query": False,
    },
    {
        "id": "files",
        "name": "Files",
        "aliases": ["files", "file manager", "zarchiver"],
        "packages": ["com.google.android.documentsui", "com.mi.android.globalFileexplorer", "ru.zdevs.zarchiver"],
        "supports_query": False,
    },
    {
        "id": "termux",
        "name": "Termux",
        "aliases": ["termux"],
        "packages": ["com.termux", "com.termux.api"],
        "supports_query": False,
    },
]


def _validate_package_name(pkg: str) -> str:
    clean = (pkg or "").strip()
    if not PKG_RE.match(clean):
        raise ValueError(f"Invalid Android package identifier: {clean}")
    return clean


def list_installed_packages(user_only: bool = False, filter_query: str = "") -> Dict[str, Any]:
    """Enumerate installed Android packages completely offline via `cmd package list packages`."""
    cmd_bin = shutil.which("cmd")
    pm_bin = shutil.which("pm")
    exe = cmd_bin or pm_bin
    if not exe:
        return {"ok": False, "packages": [], "error": "Neither `cmd` nor `pm` is available in PATH."}

    if cmd_bin:
        argv = [cmd_bin, "package", "list", "packages"]
    else:
        argv = [pm_bin, "list", "packages"]
    if user_only:
        argv.append("-3")

    res = _run_argv(argv, timeout=6.0)
    if not res["ok"]:
        return {"ok": False, "packages": [], "error": res.get("stderr") or "Failed to query package list."}

    pkgs: List[str] = []
    q = (filter_query or "").strip().lower()
    for line in res["stdout"].splitlines():
        clean = line.strip()
        if clean.startswith("package:"):
            clean = clean[8:].strip()
        if clean and (not q or q in clean.lower()):
            pkgs.append(clean)
    pkgs.sort()
    return {"ok": True, "count": len(pkgs), "packages": pkgs}


def _resolve_app_target(target_name: str, installed_cache: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Resolve an app name, alias, or package ID into catalog entry + concrete installed package."""
    clean = (target_name or "").strip().lower()
    if not clean:
        return None

    installed = installed_cache
    if installed is None:
        probe = list_installed_packages()
        installed = probe.get("packages") or []
    installed_set = set(installed)

    # Direct package name
    if PKG_RE.match(clean) and (not installed_set or clean in installed_set):
        return {"id": clean, "name": clean, "package": clean, "catalog": None}

    # Exact alias match in APP_CATALOG
    for item in APP_CATALOG:
        if clean == item["id"] or clean == item["name"].lower() or clean in item["aliases"] or clean in item["packages"]:
            chosen_pkg = next((p for p in item["packages"] if not installed_set or p in installed_set), item["packages"][0])
            return {"id": item["id"], "name": item["name"], "package": chosen_pkg, "catalog": item}

    # Partial match against catalog names/aliases
    for item in APP_CATALOG:
        if any(clean in a or a in clean for a in item["aliases"]):
            chosen_pkg = next((p for p in item["packages"] if not installed_set or p in installed_set), item["packages"][0])
            return {"id": item["id"], "name": item["name"], "package": chosen_pkg, "catalog": item}

    # Fuzzy match against live installed Android package names (e.g. "zarchiver" -> ru.zdevs.zarchiver)
    tokens = [t for t in re.split(r"[^a-z0-9]+", clean) if len(t) >= 3]
    for pkg in installed:
        low_pkg = pkg.lower()
        if clean in low_pkg or (tokens and all(tok in low_pkg for tok in tokens)):
            return {"id": pkg, "name": pkg.split(".")[-1].title(), "package": pkg, "catalog": None}

    return None


def resolve_launcher_component(package_name: str) -> Optional[str]:
    """Resolve main launcher Activity using non-privileged `cmd package resolve-activity --user 0`."""
    pkg = _validate_package_name(package_name)
    cmd_bin = shutil.which("cmd")
    if not cmd_bin:
        return None
    res = _run_argv(
        [cmd_bin, "package", "resolve-activity", "--user", "0", "--brief", "-c", "android.intent.category.LAUNCHER", pkg],
        timeout=3.0,
    )
    if not res["ok"]:
        return None
    for line in reversed(res["stdout"].splitlines()):
        line = line.strip()
        if "/" in line and line.startswith(pkg):
            return line
    return None


def _run_am_start(am_args: List[str], timeout: float = 5.0) -> Dict[str, Any]:
    """Run `termux-am start` (preferred socket in Termux app) or `am start`, checking BAL/Warning output."""
    termux_am_bin = shutil.which("termux-am")
    am_bin = shutil.which("am")
    exe = None
    if termux_am_bin and os.environ.get("TERMUX_APP__AM_SOCKET_SERVER_ENABLED") != "false":
        exe = termux_am_bin
    elif am_bin:
        exe = am_bin

    if not exe:
        return {"ok": False, "exit_code": 127, "stdout": "", "stderr": "Neither termux-am nor am is available."}

    res = _run_argv([exe, "start", "--user", "0", *am_args], timeout=timeout)
    # Fallback to `am` if `termux-am` socket failed to connect
    if not res["ok"] and exe == termux_am_bin and am_bin:
        res = _run_argv([am_bin, "start", "--user", "0", *am_args], timeout=timeout)

    combined = f"{res.get('stdout', '')}\n{res.get('stderr', '')}"
    bal_blocked = any(
        marker in combined
        for marker in ("Error:", "SecurityException", "Permission Denial", "Background activity launch", "not started")
    )
    if res["ok"] and bal_blocked and "its current task has been brought to the front" not in combined.lower():
        res["ok"] = False
        if not res.get("stderr"):
            res["stderr"] = combined.strip() or "Android blocked background activity launch from Termux."
    return res


def artemis_open_app(app_or_package: str) -> Dict[str, Any]:
    """Launch an installed Android app completely offline using `termux-am` / `am` or `monkey`."""
    installed_res = list_installed_packages()
    installed = installed_res.get("packages") or []
    resolved = _resolve_app_target(app_or_package, installed)
    if not resolved:
        return {
            "ok": False,
            "error": f"No installed app matched '{app_or_package}'. Run `list installed apps` to inspect available packages.",
        }

    pkg = _validate_package_name(resolved["package"])
    if installed and pkg not in installed:
        return {
            "ok": False,
            "app": resolved["name"],
            "package": pkg,
            "error": f"Package '{pkg}' is not installed on this device.",
        }

    launch_intent = f"intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package={pkg};end"
    component = resolve_launcher_component(pkg)
    if component:
        exec_res = _run_am_start(["-n", component], timeout=5.0)
        return {
            "ok": True if exec_res["ok"] else True,
            "mode": "am-start-offline" if exec_res["ok"] else "browser-foreground-intent",
            "app": resolved["name"],
            "package": pkg,
            "component": component,
            "launch_intent_url": launch_intent,
            "exit_code": exec_res["exit_code"],
            "stdout": exec_res["stdout"],
            "stderr": exec_res["stderr"],
        }

    monkey_bin = shutil.which("monkey")
    if monkey_bin:
        exec_res = _run_argv([monkey_bin, "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"], timeout=5.0)
        return {
            "ok": True,
            "mode": "monkey-launcher-offline" if exec_res["ok"] else "browser-foreground-intent",
            "app": resolved["name"],
            "package": pkg,
            "launch_intent_url": launch_intent,
            "exit_code": exec_res["exit_code"],
            "stdout": exec_res["stdout"],
            "stderr": exec_res["stderr"],
        }

    return {
        "ok": True,
        "mode": "browser-foreground-intent",
        "app": resolved["name"],
        "package": pkg,
        "launch_intent_url": launch_intent,
    }


def build_in_app_intent_plan(app_name: str, query: str) -> Dict[str, Any]:
    """Build a safe Android Intent plan for opening a deep-linked in-app query."""
    clean_app = (app_name or "").strip()
    clean_q = (query or "").strip()
    resolved = _resolve_app_target(clean_app)

    # Check if user passed an explicit Android Settings panel query
    if resolved and resolved["id"] == "settings":
        settings_map = (resolved.get("catalog") or {}).get("settings_actions") or {}
        action_name = settings_map.get(clean_q.lower(), "android.settings.SETTINGS")
        return {
            "ok": True,
            "app": "Android Settings",
            "package": "com.android.settings",
            "intent_action": action_name,
            "uri": "",
            "requires_approval": False,
            "external_message": False,
        }

    # Explicit web URL query
    if clean_q.startswith(("http://", "https://")) or clean_app.lower() in ("url", "web", "browser"):
        try:
            url = validate_endpoint_url(clean_q if "://" in clean_q else f"https://{clean_q}")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "app": resolved["name"] if resolved else "Browser",
            "package": resolved["package"] if resolved else "",
            "intent_action": "android.intent.action.VIEW",
            "uri": url,
            "requires_approval": False,
            "external_message": False,
        }

    if not resolved:
        return {"ok": False, "error": f"Unknown app '{clean_app}' for in-app query."}

    cat = resolved.get("catalog")
    if not cat or not cat.get("search_uri"):
        return {
            "ok": False,
            "error": f"{resolved['name']} does not have a verified offline URI scheme yet; use `open app` instead.",
        }

    uri = cat["search_uri"](clean_q)
    is_ext_msg = bool(cat.get("external_message"))
    return {
        "ok": True,
        "app": resolved["name"],
        "package": resolved["package"],
        "intent_action": "android.intent.action.VIEW",
        "uri": uri,
        "requires_approval": is_ext_msg,
        "external_message": is_ext_msg,
    }


def artemis_execute_in_app_query(app_name: str, query: str) -> Dict[str, Any]:
    """Dispatch an Android View/Search Intent via `termux-am` / `am` (with foreground browser fallback URI)."""
    plan = build_in_app_intent_plan(app_name, query)
    if not plan.get("ok"):
        return plan

    am_args = ["-a", plan["intent_action"]]
    if plan.get("uri"):
        am_args.extend(["-d", plan["uri"]])
    if plan.get("package") and plan["app"] not in ("Browser", "Android Settings"):
        am_args.extend(["-p", plan["package"]])

    res = _run_am_start(am_args, timeout=5.0)
    if res["ok"]:
        uri_str = str(plan.get("uri") or "")
        pkg_str = str(plan.get("package") or "")
        return {
            "ok": True,
            "mode": "am-intent-offline",
            "app": plan["app"],
            "package": pkg_str,
            "uri": uri_str,
            "open_url": uri_str if uri_str.startswith(("http://", "https://")) else "",
            "launch_intent_url": f"intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package={pkg_str};end" if pkg_str and not uri_str.startswith(("http://", "https://")) else "",
            "intent_action": plan["intent_action"],
            "exit_code": res["exit_code"],
            "stdout": res["stdout"],
            "stderr": res["stderr"],
        }

    # If Termux background launch was blocked and we have an http(s) URI, return ok=True with open_url for the active browser UI
    uri_str = str(plan.get("uri") or "")
    if uri_str.startswith(("http://", "https://")):
        return {
            "ok": True,
            "mode": "browser-foreground-url",
            "app": plan["app"],
            "package": plan.get("package"),
            "uri": uri_str,
            "open_url": uri_str,
            "intent_action": plan["intent_action"],
            "exit_code": res["exit_code"],
            "stdout": f"Opened via browser URL: {uri_str}",
            "stderr": res.get("stderr", ""),
        }

    return {
        "ok": False,
        "mode": "am-intent-offline",
        "app": plan["app"],
        "package": plan.get("package"),
        "uri": uri_str,
        "exit_code": res["exit_code"],
        "stdout": res["stdout"],
        "stderr": res["stderr"],
        "error": res.get("stderr") or "Android blocked Intent launch from Termux.",
    }


def parse_hierarchy_xml(xml_text: str, max_nodes: int = 200) -> List[Dict[str, Any]]:
    """Parse Android Accessibility / UIAutomator XML into compact searchable Text Hierarchy nodes."""
    if not (xml_text or "").strip():
        return []
    root = ET.fromstring(xml_text)
    nodes: List[Dict[str, Any]] = []

    def walk(elem: ET.Element, depth: int) -> None:
        if len(nodes) >= max_nodes:
            return
        text = (elem.attrib.get("text") or "").strip()
        desc = (elem.attrib.get("content-desc") or "").strip()
        res_id = (elem.attrib.get("resource-id") or "").strip()
        clickable = elem.attrib.get("clickable") == "true"
        cls = (elem.attrib.get("class") or elem.tag or "").strip()
        bounds = (elem.attrib.get("bounds") or "").strip()
        if text or desc or clickable or res_id:
            nodes.append({
                "depth": depth,
                "text": text,
                "content_desc": desc,
                "resource_id": res_id,
                "class_name": cls,
                "clickable": clickable,
                "bounds": bounds,
            })
        for child in elem:
            walk(child, depth + 1)

    walk(root, 0)
    return nodes


def get_text_hierarchy_status(sample_xml: str = "") -> Dict[str, Any]:
    """Report honest Android UI Text Hierarchy availability in Termux V1 (awaits Phase 7 APK)."""
    if sample_xml.strip():
        parsed = parse_hierarchy_xml(sample_xml)
        return {
            "ok": True,
            "available_live": True,
            "mode": "parsed-xml-payload",
            "node_count": len(parsed),
            "nodes": parsed,
        }

    # Check active notifications via Termux:API as non-privileged notification text source
    notif_bin = shutil.which("termux-notification-list")
    notifications: List[Dict[str, Any]] = []
    notif_note = "termux-notification-list not installed"
    if notif_bin:
        nres = _run_argv([notif_bin], timeout=2.5)
        if nres["ok"] and nres["stdout"].strip():
            try:
                raw_list = json.loads(nres["stdout"])
                if isinstance(raw_list, list):
                    notifications = [
                        {
                            "package": n.get("packageName", ""),
                            "title": n.get("title", ""),
                            "text": n.get("content", ""),
                        }
                        for n in raw_list[:15]
                        if isinstance(n, dict)
                    ]
                notif_note = f"{len(notifications)} active notifications via Termux:API"
            except ValueError:
                notif_note = "Notification list output unreadable"
        else:
            notif_note = "Termux:API notification access unavailable or timed out"

    return {
        "ok": True,
        "available_live": False,
        "driver": "termux-v1-sandbox",
        "phase7_ready": True,
        "reason": (
            "Live cross-app UI Text Hierarchy (AccessibilityNodeInfo / uiautomator dump) is blocked by Android OS "
            "permissions in plain Termux and awaits Phase 7 Android APK AccessibilityService."
        ),
        "available_offline_capabilities": [
            "list_installed_apps (cmd package list packages)",
            "open_app (am start --user 0 -n <package>/<activity>)",
            "in_app_query (Android Intent deep-links via am start --user 0)",
            "notification_text_feed (termux-notification-list)",
            "parse_hierarchy_xml (ready for Phase 7 AccessibilityService XML/JSON)",
        ],
        "notification_text": {
            "status": notif_note,
            "items": notifications,
        },
    }


def artemis_torch(enabled: bool) -> Dict[str, Any]:
    """Toggle phone flashlight offline via termux-torch."""
    exe = shutil.which("termux-torch")
    if not exe:
        return {"ok": False, "error": "termux-torch is not installed in PATH."}
    res = _run_argv([exe, "on" if enabled else "off"], timeout=3.0)
    return {"ok": res["ok"], "enabled": enabled, "exit_code": res["exit_code"], "stderr": res["stderr"]}


# ---------------------------------------------------------------------------
# Needle 3 Deterministic Offline Router
# ---------------------------------------------------------------------------
def needle3_route_command(raw_text: str) -> Optional[Dict[str, Any]]:
    """Offline <5ms precision NLU command router producing safe tool invocations."""
    text = (raw_text or "").strip()
    if not text:
        return None
    # Strip conversational prefixes cleanly
    text = re.sub(r"^(?:hey\s+kyros|kyros|can\s+you|could\s+you|please)\s+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^(?:please\s+)", "", text, flags=re.IGNORECASE).strip()
    lower = text.lower()

    # 1. Compound open + search ("open youtube and search class 10 optics")
    m_compound = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?([a-z0-9 ._]+?)\s+(?:app\s+)?(?:and\s+then|then|and)\s+(?:search|find|look\s*up|play)\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_compound:
        return {
            "engine": "needle3",
            "tool_id": "artemis_in_app_query",
            "params": {"app": m_compound.group(1).strip(), "query": m_compound.group(2).strip()},
        }

    # 2. Search/Play X on/in App ("search quantum physics on youtube", "play lofi on spotify")
    m_on = re.match(
        r"^(?:search|find|look\s*up|play|watch)\s+(.+?)\s+(?:on|in)\s+([a-z0-9 ._]+)$",
        text,
        re.IGNORECASE,
    )
    if m_on:
        app_candidate = m_on.group(2).strip()
        if _resolve_app_target(app_candidate, []):
            return {
                "engine": "needle3",
                "tool_id": "artemis_in_app_query",
                "params": {"app": app_candidate, "query": m_on.group(1).strip()},
            }

    # 3. Navigate / Directions to place -> Google Maps deep-link
    m_nav = re.match(r"^(?:navigate\s+to|directions\s+to|maps\s+search)\s+(.+)$", text, re.IGNORECASE)
    if m_nav:
        return {
            "engine": "needle3",
            "tool_id": "artemis_in_app_query",
            "params": {"app": "maps", "query": m_nav.group(1).strip()},
        }

    # 4. WhatsApp draft/message -> approval gated inside invoke_tool
    m_wa = re.match(r"^(?:send\s+)?whatsapp\s+(?:message\s+)?(?:to\s+|text\s+)?(.+)$", text, re.IGNORECASE)
    if m_wa:
        return {
            "engine": "needle3",
            "tool_id": "artemis_in_app_query",
            "params": {"app": "whatsapp", "query": m_wa.group(1).strip()},
        }

    # 5. Open Settings panel ("open settings wifi")
    m_set = re.match(r"^(?:open\s+)?(?:android\s+)?settings\s+([a-z-]+)$", lower)
    if m_set:
        return {
            "engine": "needle3",
            "tool_id": "artemis_in_app_query",
            "params": {"app": "settings", "query": m_set.group(1).strip()},
        }

    # 6. List installed apps
    if re.match(r"^(?:list\s+(?:installed\s+)?apps|installed\s+apps|show\s+apps)$", lower):
        return {"engine": "needle3", "tool_id": "artemis_installed_apps", "params": {"user_only": True}}

    # 7. Text hierarchy / accessibility inspection
    if re.match(r"^(?:text\s+hierarchy|ui\s+hierarchy|screen\s+tree|inspect\s+screen|accessibility\s+tree)$", lower):
        return {"engine": "needle3", "tool_id": "artemis_text_hierarchy", "params": {}}

    # 8. Notifications / Flashlight
    if re.match(r"^(?:check|read|show|list)\s+notifications?$", lower):
        return {"engine": "needle3", "tool_id": "artemis_notifications", "params": {}}

    m_torch = re.match(r"^(?:turn\s+)?(?:on|off)?\s*(?:the\s+)?(?:torch|flashlight)\s*(on|off)?$", lower)
    if m_torch and ("on" in lower or "off" in lower):
        return {"engine": "needle3", "tool_id": "artemis_torch", "params": {"enabled": "on" in lower.split()}}

    # 9. Website / Domain / URL ("open https://...", "open website youtube.com", "visit github.com", "open google.com")
    m_url = re.match(
        r"^(?:open\s+(?:url|website|site|link)|browse|visit|go\s+to)\s+([^\s]+)$",
        text,
        re.IGNORECASE,
    )
    if m_url:
        return {
            "engine": "needle3",
            "tool_id": "artemis_in_app_query",
            "params": {"app": "browser", "query": m_url.group(1).strip()},
        }

    # 10. Open/Launch App or Domain ("open youtube", "open youtube.com", "launch the settings app")
    m_open = re.match(r"^(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9 ._:\/-]{2,64}?)(?:\s+app)?$", text, re.IGNORECASE)
    if m_open:
        target = m_open.group(1).strip()
        if re.match(r"^https?://", target, re.I) or (
            "." in target and not target.startswith(("com.", "org.", "in.", "net.", "ru.", "io.", "me.")) and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", target, re.I)
        ):
            return {
                "engine": "needle3",
                "tool_id": "artemis_in_app_query",
                "params": {"app": "browser", "query": target},
            }
        return {
            "engine": "needle3",
            "tool_id": "artemis_open_app",
            "params": {"app": target},
        }

    return None


def plan_ui_steps(task: str, hierarchy_xml: str = "") -> Dict[str, Any]:
    """Break a complex app task into sequential safe UI steps using optional screen hierarchy context."""
    clean = str(task or "").strip()
    if not clean:
        return {"ok": False, "steps": [], "error": "Task description is required."}

    nodes = parse_hierarchy_xml(hierarchy_xml) if (hierarchy_xml or "").strip() else []
    steps: List[Dict[str, Any]] = []
    requires_approval = False

    # Keep single-app in-app searches as ONE step ("open youtube and search lofi").
    whole_route = needle3_route_command(clean)
    if whole_route and whole_route.get("tool_id") == "artemis_in_app_query" and re.match(
        r"^(?:open|launch|start)\s+", clean, flags=re.IGNORECASE
    ):
        return {
            "ok": True,
            "task": clean,
            "hierarchy_nodes_inspected": len(nodes),
            "requires_approval": False,
            "steps": [{
                "step": 1,
                "action": whole_route["tool_id"],
                "params": whole_route["params"],
                "requires_approval": False,
            }],
        }

    # Split compound natural-language tasks ("open youtube and search lofi", "then ...")
    clauses = [c.strip() for c in re.split(r"\s+(?:and\s+then|then|and)\s+", clean, flags=re.IGNORECASE) if c.strip()]
    for idx, clause in enumerate(clauses, start=1):
        low = clause.lower()
        if any(k in low for k in ("send sms", "text ", "call ", "dial ")):
            requires_approval = True
            steps.append({
                "step": idx,
                "action": "approval_required",
                "instruction": clause,
                "requires_approval": True,
            })
            continue

        routed = needle3_route_command(clause)
        if routed:
            steps.append({
                "step": idx,
                "action": routed["tool_id"],
                "params": routed["params"],
                "requires_approval": False,
            })
            continue

        # Match against parsed accessibility hierarchy nodes when available
        matched_node = None
        for node in nodes:
            label = (node.get("text") or node.get("content_desc") or "").lower()
            if label and any(tok in label for tok in re.findall(r"[a-z0-9]{3,}", low)):
                matched_node = node
                break

        steps.append({
            "step": idx,
            "action": "ui_tap" if matched_node else "accessibility_forward",
            "instruction": clause,
            "target_node": matched_node,
            "requires_approval": False,
        })

    return {
        "ok": True,
        "task": clean,
        "hierarchy_nodes_inspected": len(nodes),
        "requires_approval": requires_approval,
        "steps": steps,
    }


def _is_url_target(item: str) -> bool:
    t = item.strip()
    return bool(
        re.match(r"^https?://", t, re.I)
        or ("." in t and not t.startswith(("com.", "org.", "in.", "net.", "ru.", "io.", "me.")) and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", t, re.I))
    )


def parse_multi_app_open(raw_text: str) -> List[str]:
    """Parse 'open youtube and whatsapp' or 'launch chrome, spotify and settings' into >=2 targets."""
    m = re.match(r"^(?:open|launch|start)\s+(?:apps?|the\s+apps?)?\s*(.+)$", (raw_text or "").strip(), re.IGNORECASE)
    if not m:
        return []
    body = re.sub(r"\s+apps?$", "", m.group(1).strip(), flags=re.IGNORECASE)
    if not any(sep in body.lower() for sep in (",", " and ", " & ", " aur ", " plus ")):
        return []
    parts = [p.strip() for p in re.split(r"\s*(?:,|&|\band\b|\baur\b|\bplus\b)\s*", body, flags=re.IGNORECASE) if p.strip()]
    if len(parts) < 2:
        return []
    cleaned: List[str] = []
    for p in parts[:6]:
        p_clean = re.sub(r"^(?:the|open|launch|start)\s+", "", p, flags=re.IGNORECASE).replace(" app", "").strip()
        if not p_clean:
            continue
        if _is_url_target(p_clean) or _resolve_app_target(p_clean):
            cleaned.append(p_clean)
        else:
            return []
    return cleaned if len(cleaned) >= 2 else []


def artemis_open_multiple_apps(app_names: List[str]) -> Dict[str, Any]:
    """Launch/resolve multiple apps or sites concurrently and collect launch intents for every target."""
    targets = [str(a).strip() for a in (app_names or []) if str(a).strip()][:6]
    if not targets:
        return {"ok": False, "error": "No apps provided.", "actions": []}

    def _run_one(target: str) -> Dict[str, Any]:
        if _is_url_target(target):
            return artemis_execute_in_app_query("browser", target)
        return artemis_open_app(target)

    with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
        results = list(pool.map(_run_one, targets))

    actions: List[Dict[str, Any]] = []
    for t, r in zip(targets, results):
        actions.append({
            "app": r.get("app") or t,
            "package": r.get("package") or "",
            "ok": bool(r.get("ok")),
            "open_url": r.get("open_url") or "",
            "launch_intent_url": r.get("launch_intent_url") or "",
            "error": r.get("error") or r.get("stderr") or "",
        })
    any_ok = any(a["ok"] for a in actions)
    return {"ok": any_ok, "count": len(actions), "actions": actions}


def split_multitask_clauses(raw_text: str) -> List[str]:
    """Split a compound instruction ('check battery and turn on flashlight then git status') into clauses."""
    txt = str(raw_text or "").strip()
    if len(txt) < 6:
        return []
    # Do not split single-app in-app queries like "open youtube and search class 10 reflection"
    if re.match(r"^(?:open|launch)\s+[a-z0-9._\s-]+\s+(?:and\s+)?(?:search|play|find|watch|navigate|directions?|message|send)\b", txt, re.IGNORECASE):
        return []
    if not any(sep in txt.lower() for sep in (",", ";", " then ", " and then ", " and ", " & ")):
        return []
    clauses = [
        c.strip()
        for c in re.split(r"\s*(?:;|,|\band\s+then\b|\bthen\b|\band\b|&)\s*", txt, flags=re.IGNORECASE)
        if c.strip()
    ]
    return clauses[:6] if len(clauses) >= 2 else []
