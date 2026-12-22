/** More tab: Device Telemetry, Multi-Provider & Custom APIs, Model Fetcher, MCP Servers, Agents, Artemis & Voice Settings. */

import { apiJson } from "./api.js";
import { applyReducedBlur, onTabChange, toast } from "./nav.js";
import { syncChatSettings } from "./chat.js";
import {
  configureVoice,
  isWakeActive,
  refreshVoiceIndicators,
  startWakeWord,
  stopLiveTalk,
  stopWakeWord,
  toggleLiveTalk,
} from "./voice.js";

let currentSettings = {};

function formatBytes(b) {
  if (typeof b !== "number" || Number.isNaN(b)) return null;
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`;
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${Math.round(b / 1024)} KB`;
}

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "textContent" || k === "className" || k === "value" || k === "disabled" || k === "checked") {
      node[k] = v;
    } else if (k === "style" && typeof v === "object") {
      Object.assign(node.style, v);
    } else if (v !== false && v !== null && v !== undefined) {
      node.setAttribute(k, v);
    }
  }
  for (const c of Array.isArray(children) ? children : [children]) {
    if (c !== null && c !== undefined) node.append(c);
  }
  return node;
}

function makeField(labelText, inputEl) {
  return el("div", { className: "field" }, [el("label", { textContent: labelText }), inputEl]);
}

export function openInspector(title, buildFn) {
  document.getElementById("inspTitle").textContent = title;
  const body = document.getElementById("inspBody");
  body.innerHTML = "";
  buildFn(body);
  document.getElementById("inspectorSheet").classList.add("open");
}

function closeInspector() {
  document.getElementById("inspectorSheet").classList.remove("open");
}

export async function refreshDeviceTelemetry() {
  try {
    const d = await apiJson("/api/device");
    const ram = d.ram || {};
    const st = d.storage || {};
    const dev = d.device || {};
    const bat = d.battery || {};

    if (typeof ram.total_bytes === "number") {
      document.getElementById("devRamMain").textContent = `${formatBytes(ram.available_bytes)} / ${formatBytes(ram.total_bytes)}`;
      document.getElementById("devRamBar").style.width = `${Math.min(100, ram.percent_used || 0)}%`;
      document.getElementById("devRamSub").textContent = `${ram.percent_used ?? "?"}% used · /proc/meminfo`;
    } else {
      document.getElementById("devRamMain").textContent = "Unavailable";
      document.getElementById("devRamBar").style.width = "0%";
      document.getElementById("devRamSub").textContent = "RAM details unavailable";
    }

    if (typeof st.total_bytes === "number") {
      document.getElementById("devStoreMain").textContent = `${formatBytes(st.available_bytes)} free / ${formatBytes(st.total_bytes)}`;
      document.getElementById("devStoreBar").style.width = `${Math.min(100, st.percent_used || 0)}%`;
      document.getElementById("devStoreSub").textContent = `${st.percent_used ?? "?"}% used · ${st.mount || "/data"}`;
    } else {
      document.getElementById("devStoreMain").textContent = "Unavailable";
      document.getElementById("devStoreBar").style.width = "0%";
      document.getElementById("devStoreSub").textContent = "Storage unavailable";
    }

    document.getElementById("devModelMain").textContent = dev.model || dev.platform || "Unavailable";
    document.getElementById("devAndroidSub").textContent = dev.android_version
      ? `Android ${dev.android_version} (SDK ${dev.sdk || "?"}) · ${dev.arch || ""}`
      : `${dev.arch || "Unknown arch"} · Python ${dev.python_version || ""}`;

    if (bat.available && typeof bat.percentage === "number") {
      document.getElementById("devBatteryMain").textContent = `${bat.percentage}%`;
      document.getElementById("devBatteryBar").style.width = `${Math.min(100, bat.percentage)}%`;
      document.getElementById("devBatterySub").textContent = `${bat.status || "OK"}${bat.temperature ? ` · ${bat.temperature}°C` : ""} · Termux:API`;
    } else if (navigator.getBattery) {
      try {
        const b = await navigator.getBattery();
        const pct = Math.round(b.level * 100);
        document.getElementById("devBatteryMain").textContent = `${pct}%`;
        document.getElementById("devBatteryBar").style.width = `${pct}%`;
        document.getElementById("devBatterySub").textContent = `${b.charging ? "Charging" : "Discharging"} · Browser API`;
      } catch {
        document.getElementById("devBatteryMain").textContent = "Unavailable";
        document.getElementById("devBatterySub").textContent = bat.reason || "Termux:API unavailable";
      }
    } else {
      document.getElementById("devBatteryMain").textContent = "Unavailable";
      document.getElementById("devBatteryBar").style.width = "0%";
      document.getElementById("devBatterySub").textContent = bat.reason || "Battery API unavailable";
    }
    return d;
  } catch (err) {
    document.getElementById("devRamMain").textContent = "Offline";
    document.getElementById("devStoreMain").textContent = "Offline";
    document.getElementById("devRamSub").textContent = err.message;
    document.getElementById("devStoreSub").textContent = "Connect Termux backend";
    return null;
  }
}

export async function refreshModels() {
  const res = await apiJson("/api/models");
  const models = res.models || [];
  const menu = document.getElementById("modelMenu");
  const activeId = res.active_model || "gemini-3.5-flash-lite";
  const activeProv = res.active_provider || "gemini";
  const activeObj = models.find((m) => m.id === activeId && m.provider === activeProv)
    || models.find((m) => m.id === activeId)
    || models[0];

  if (activeObj) {
    document.getElementById("modelValue").textContent = `${activeObj.provider_name || activeObj.provider}: ${activeObj.label}`;
    const badge = document.getElementById("modelStatusBadge");
    badge.textContent = activeObj.available ? "Ready" : "Setup needed";
    badge.className = `badge-mini ${activeObj.available ? "ok" : "warn"}`;
  }

  menu.innerHTML = "";
  let lastGroup = "";
  models.forEach((m) => {
    const grp = m.provider_name || m.provider;
    if (grp !== lastGroup) {
      lastGroup = grp;
      menu.appendChild(el("div", { className: "select-group-title", textContent: `${grp} · ${m.status_text}` }));
    }
    const isSelected = m.id === activeId && m.provider === activeProv;
    const btn = el("button", { role: "option", "aria-checked": String(isSelected) }, [
      el("span", { className: "grow", textContent: m.label }),
      el("span", { className: "small muted", textContent: m.source === "api" ? "API" : "" }),
      el("span", { className: "tick", textContent: "✓" }),
    ]);
    btn.addEventListener("click", async () => {
      menu.hidden = true;
      document.getElementById("modelBtn").setAttribute("aria-expanded", "false");
      const updated = await apiJson("/api/settings", {
        method: "PUT",
        body: { active_model: m.id, active_provider: m.provider },
      });
      currentSettings = updated.settings;
      syncChatSettings(currentSettings);
      await refreshModels();
      toast(`Model: ${m.label}`);
    });
    menu.appendChild(btn);
  });
}

export async function refreshMcpServers() {
  const res = await apiJson("/api/mcp");
  const servers = res.servers || [];
  const wrap = document.getElementById("mcpServersList");
  wrap.innerHTML = "";

  if (!servers.length) {
    wrap.appendChild(
      el("div", { className: "list-row" }, [
        el("span", { className: "ic", textContent: "MC" }),
        el("div", { className: "grow" }, [
          el("b", { textContent: "No custom MCP servers connected" }),
          el("span", { textContent: "Tap + Connect MCP above to add HTTP, SSE, or Raw JSON-RPC/Stdio tools." }),
        ]),
      ]),
    );
    return;
  }

  servers.forEach((srv) => {
    const row = el("div", { className: "tool-row" });
    const badgeCls = srv.last_status === "connected" ? "ok" : srv.last_status === "error" ? "bad" : "warn";
    const info = el("div", { className: "grow" }, [
      el("b", { textContent: `${srv.name} `, style: { fontSize: "14px" } }),
      el("span", { className: `badge-mini ${badgeCls}`, textContent: `${srv.transport} · ${srv.last_status}` }),
      el("span", {
        className: "small muted",
        style: { display: "block", marginTop: "2px", wordBreak: "break-all" },
        textContent: `${srv.tools?.length || 0} tools · ${srv.endpoint}${srv.last_error ? ` · ${srv.last_error}` : ""}`,
      }),
    ]);

    const syncBtn = el("button", { className: "btn-soft", textContent: "Sync" });
    syncBtn.addEventListener("click", async () => {
      syncBtn.disabled = true;
      try {
        const sres = await apiJson(`/api/mcp/${encodeURIComponent(srv.id)}/sync`, { method: "POST" });
        toast(`Synced ${sres.server?.tools?.length || 0} tools from ${srv.name}`);
      } catch (err) {
        toast(err.message);
      }
      await Promise.all([refreshMcpServers(), refreshAgentsAndTools()]);
    });

    const delBtn = el("button", { className: "icon-btn", textContent: "✕", style: { width: "32px", height: "32px" } });
    delBtn.addEventListener("click", async () => {
      const dres = await apiJson(`/api/mcp/${encodeURIComponent(srv.id)}`, { method: "DELETE" });
      if (dres.requires_approval) {
        await handleServerApproval(dres.approval, async () => {
          await Promise.all([refreshMcpServers(), refreshAgentsAndTools()]);
          toast("MCP server removed");
        });
      }
    });

    row.append(info, syncBtn, delBtn);
    wrap.appendChild(row);
  });
}

function openAddMcpInspector() {
  openInspector("Connect Custom MCP Server", (body) => {
    body.appendChild(el("p", {
      className: "small muted",
      textContent: "Connect any external MCP tool server via Streamable HTTP, Legacy HTTP+SSE, Raw JSON-RPC (HTTP or loopback tcp://), or Local Stdio (requires confirmation).",
    }));

    const nameInp = el("input", { className: "text-input", type: "text", placeholder: "e.g. Local Dev MCP" });
    const trSel = el("select", { className: "text-input" }, [
      el("option", { value: "http", textContent: "Streamable HTTP (MCP URL)" }),
      el("option", { value: "sse", textContent: "HTTP + SSE (Legacy MCP URL)" }),
      el("option", { value: "raw_http", textContent: "Raw JSON-RPC (HTTP URL or tcp://127.0.0.1:port)" }),
      el("option", { value: "raw_stdio", textContent: "Raw JSON-RPC (Local Stdio Command · Approval Required)" }),
    ]);
    const epInp = el("input", { className: "text-input", type: "text", placeholder: "http://127.0.0.1:8080/mcp" });
    const tokInp = el("input", { className: "text-input", type: "password", placeholder: "Optional Bearer token (backend secrets only)" });

    trSel.addEventListener("change", () => {
      if (trSel.value === "raw_stdio") epInp.placeholder = "python3 /path/to/mcp_server.py";
      else if (trSel.value === "raw_http") epInp.placeholder = "http://127.0.0.1:9000/rpc or tcp://127.0.0.1:9000";
      else if (trSel.value === "sse") epInp.placeholder = "http://127.0.0.1:8080/sse";
      else epInp.placeholder = "http://127.0.0.1:8080/mcp";
    });

    const go = el("button", { className: "btn-primary", textContent: "Connect & Sync Tools" });
    go.addEventListener("click", async () => {
      const payload = {
        name: nameInp.value.trim(),
        transport: trSel.value,
        endpoint: epInp.value.trim(),
        token: tokInp.value.trim(),
      };
      if (!payload.name || !payload.endpoint) return toast("Enter server name and endpoint");
      try {
        const res = await apiJson("/api/mcp", { method: "POST", body: payload });
        closeInspector();
        if (res.requires_approval) {
          await handleServerApproval(res.approval, async () => {
            await Promise.all([refreshMcpServers(), refreshAgentsAndTools()]);
            toast("Local Stdio MCP connected");
          });
          return;
        }
        await Promise.all([refreshMcpServers(), refreshAgentsAndTools()]);
        toast(res.sync?.ok ? `Connected (${res.server?.tools?.length || 0} tools)` : `Saved (sync warning: ${res.sync?.error || "error"})`);
      } catch (err) {
        toast(err.message);
      }
    });

    body.append(
      makeField("Server name", nameInp),
      makeField("Transport (HTTP / SSE / Raw JSON-RPC)", trSel),
      makeField("Endpoint URL or Stdio Command", epInp),
      makeField("Optional Auth Token", tokInp),
      go,
    );
  });
}

async function openProvidersAndSearchInspector() {
  const [{ providers }, { settings }] = await Promise.all([apiJson("/api/providers"), apiJson("/api/settings")]);
  currentSettings = settings || currentSettings;
  const secStatus = (await apiJson("/api/secrets/status")).secrets || {};

  openInspector("Providers, Custom APIs & Web Search", (body) => {
    body.appendChild(el("p", {
      className: "small muted",
      textContent: "Configure Gemini, OpenAI, Anthropic, OpenRouter, Groq, Ollama, or your own custom API endpoints. Fetch live models directly from each API.",
    }));

    const listWrap = el("div", { className: "list-card glass" });
    (providers || []).forEach((p) => {
      const row = el("div", { className: "tool-row" });
      const info = el("div", { className: "grow" }, [
        el("b", { textContent: `${p.name} ` }),
        el("span", { className: `badge-mini ${p.ready ? "ok" : "warn"}`, textContent: p.ready ? "Ready" : p.status_text }),
        el("span", {
          className: "small muted",
          style: { display: "block", marginTop: "2px", wordBreak: "break-all" },
          textContent: `${p.kind} · ${p.base_url} · ${p.model_count || 0} models${p.key_configured ? ` · key ${p.key_hint}` : ""}`,
        }),
      ]);

      const keyBtn = el("button", { className: "btn-soft", textContent: "Edit" });
      keyBtn.addEventListener("click", () => openEditProviderModal(p));

      const fetchBtn = el("button", { className: "btn-soft", textContent: "Fetch" });
      fetchBtn.addEventListener("click", async () => {
        fetchBtn.disabled = true;
        try {
          const fres = await apiJson(`/api/providers/${encodeURIComponent(p.id)}/fetch-models`, { method: "POST" });
          toast(`Fetched ${fres.fetched_count || 0} models from ${p.name}`);
          await Promise.all([refreshModels(), refreshAgentsAndTools()]);
          openProvidersAndSearchInspector();
        } catch (err) {
          toast(err.message);
          fetchBtn.disabled = false;
        }
      });

      row.append(info, keyBtn, fetchBtn);
      if (!p.is_builtin) {
        const delBtn = el("button", { className: "icon-btn", textContent: "✕", style: { width: "30px", height: "30px" } });
        delBtn.addEventListener("click", async () => {
          const dres = await apiJson(`/api/providers/${encodeURIComponent(p.id)}`, { method: "DELETE" });
          if (dres.requires_approval) {
            closeInspector();
            await handleServerApproval(dres.approval, async () => {
              await Promise.all([refreshModels(), refreshAgentsAndTools()]);
              toast("Custom provider removed");
            });
          }
        });
        row.appendChild(delBtn);
      }
      listWrap.appendChild(row);
    });
    body.appendChild(listWrap);

    // Add Custom Provider
    body.appendChild(el("div", { className: "section-title", textContent: "Add Custom Provider" }));
    const cName = el("input", { className: "text-input", type: "text", placeholder: "e.g. DeepSeek / Local vLLM" });
    const cKind = el("select", { className: "text-input" }, [
      el("option", { value: "openai_compat", textContent: "OpenAI-Compatible (/chat/completions + /models)" }),
      el("option", { value: "gemini", textContent: "Gemini-Compatible (/models + :streamGenerateContent)" }),
      el("option", { value: "anthropic", textContent: "Anthropic-Compatible (/messages + /models)" }),
    ]);
    const cUrl = el("input", { className: "text-input", type: "url", placeholder: "https://api.example.com/v1 or http://127.0.0.1:8000/v1" });
    const cKey = el("input", { className: "text-input", type: "password", placeholder: "API Key (optional for localhost)" });
    const cMod = el("input", { className: "text-input", type: "text", placeholder: "Starter model ID (optional)" });

    const addProvBtn = el("button", { className: "btn-primary", textContent: "Add Custom Provider & Fetch Models" });
    addProvBtn.addEventListener("click", async () => {
      if (!cName.value.trim() || !cUrl.value.trim()) return toast("Name and Base URL required");
      try {
        const created = await apiJson("/api/providers", {
          method: "POST",
          body: {
            name: cName.value.trim(),
            kind: cKind.value,
            base_url: cUrl.value.trim(),
            api_key: cKey.value.trim(),
            initial_model: cMod.value.trim(),
          },
        });
        const pid = created.provider.id;
        try {
          const fres = await apiJson(`/api/providers/${encodeURIComponent(pid)}/fetch-models`, { method: "POST" });
          toast(`Added ${cName.value.trim()} (${fres.fetched_count || 0} models fetched)`);
        } catch {
          toast(`Added ${cName.value.trim()} (saved; check key/URL to fetch models)`);
        }
        await Promise.all([refreshModels(), refreshAgentsAndTools()]);
        openProvidersAndSearchInspector();
      } catch (err) {
        toast(err.message);
      }
    });

    body.append(
      makeField("Custom Provider Name", cName),
      makeField("Protocol Compatibility", cKind),
      makeField("Base URL", cUrl),
      makeField("API Key (backend secrets.json only)", cKey),
      makeField("Starter Model ID (optional)", cMod),
      addProvBtn,
    );

    // Web Search Settings
    body.appendChild(el("div", { className: "section-title", textContent: "Web Search Engine" }));
    const sProv = el("select", { className: "text-input" }, [
      el("option", { value: "auto", textContent: "Auto (Gemini Native / Free DuckDuckGo + Wikipedia)" }),
      el("option", { value: "duckduckgo", textContent: "DuckDuckGo (Zero-key)" }),
      el("option", { value: "wikipedia", textContent: "Wikipedia (Zero-key)" }),
      el("option", { value: "searxng", textContent: "Custom SearXNG Instance" }),
      el("option", { value: "brave", textContent: "Brave Search API" }),
      el("option", { value: "tavily", textContent: "Tavily Search API" }),
      el("option", { value: "serper", textContent: "Serper Google Search API" }),
    ]);
    sProv.value = currentSettings.search_provider || "auto";
    const sUrl = el("input", { className: "text-input", type: "url", value: currentSettings.search_base_url || "", placeholder: "SearXNG URL (if selected)" });
    const sKey = el("input", {
      className: "text-input",
      type: "password",
      placeholder: secStatus.search_api_key?.configured ? `Configured (${secStatus.search_api_key.hint}) — blank to keep` : "Optional Search API key",
    });
    const ytKey = el("input", {
      className: "text-input",
      type: "password",
      placeholder: secStatus.youtube_api_key?.configured ? `Configured (${secStatus.youtube_api_key.hint}) — blank to keep` : "Optional YouTube Data API v3 key",
    });

    const saveSearchBtn = el("button", { className: "btn-soft", style: { marginTop: "12px", width: "100%" }, textContent: "Save Web Search & YouTube Keys" });
    saveSearchBtn.addEventListener("click", async () => {
      const secPayload = {};
      if (sKey.value.trim()) secPayload.search_api_key = sKey.value.trim();
      if (ytKey.value.trim()) secPayload.youtube_api_key = ytKey.value.trim();
      if (Object.keys(secPayload).length) {
        await apiJson("/api/secrets", { method: "PUT", body: secPayload });
      }
      const upd = await apiJson("/api/settings", {
        method: "PUT",
        body: { search_provider: sProv.value, search_base_url: sUrl.value.trim() },
      });
      currentSettings = upd.settings;
      toast("Web search & YouTube settings saved");
      openProvidersAndSearchInspector();
    });

    body.append(
      makeField("Search Backend", sProv),
      makeField("SearXNG Base URL (optional)", sUrl),
      makeField("Search API Key (optional)", sKey),
      makeField("YouTube Data API v3 Key (optional)", ytKey),
      saveSearchBtn,
    );
  });
}

function openEditProviderModal(p) {
  openInspector(`Edit · ${p.name}`, (body) => {
    const urlInp = el("input", { className: "text-input", type: "url", value: p.base_url });
    const keyInp = el("input", {
      className: "text-input",
      type: "password",
      placeholder: p.key_configured ? `Key configured (${p.key_hint}) — enter new key to replace` : "Paste API key",
    });
    const saveBtn = el("button", { className: "btn-primary", textContent: "Save & Fetch Models" });
    saveBtn.addEventListener("click", async () => {
      const patch = { base_url: urlInp.value.trim() };
      if (keyInp.value.trim()) patch.api_key = keyInp.value.trim();
      await apiJson(`/api/providers/${encodeURIComponent(p.id)}`, { method: "PATCH", body: patch });
      try {
        const fres = await apiJson(`/api/providers/${encodeURIComponent(p.id)}/fetch-models`, { method: "POST" });
        toast(`Saved & fetched ${fres.fetched_count || 0} models`);
      } catch (err) {
        toast(`Key saved (fetch notice: ${err.message})`);
      }
      await Promise.all([refreshModels(), refreshAgentsAndTools()]);
      openProvidersAndSearchInspector();
    });

    const clrBtn = el("button", { className: "btn-soft", style: { marginTop: "10px", width: "100%" }, textContent: "Clear Stored API Key" });
    clrBtn.addEventListener("click", async () => {
      await apiJson(`/api/providers/${encodeURIComponent(p.id)}`, { method: "PATCH", body: { api_key: "" } });
      await Promise.all([refreshModels(), refreshAgentsAndTools()]);
      toast("Key cleared");
      openProvidersAndSearchInspector();
    });

    body.append(makeField("Endpoint Base URL", urlInp), makeField("API Key", keyInp), saveBtn, clrBtn);
  });
}

async function openVoiceSettingsInspector() {
  const st = await apiJson("/api/voice/status");
  openInspector("Live Talk & Offline Termux Voice", (body) => {
    body.appendChild(el("p", {
      className: "small muted",
      textContent: "In Auto mode, Live Talk uses Browser Voice while online and switches to Termux Speech (`termux-speech-to-text`) + Termux TTS (`termux-tts-speak`) ONLY when offline.",
    }));

    const modeSel = el("select", { className: "text-input" }, [
      el("option", { value: "auto", textContent: "Auto: Browser online / Termux Speech+TTS offline only" }),
      el("option", { value: "gemini_live", textContent: "Gemini Live (Real-time Audio · Local Fallback)" }),
      el("option", { value: "force_termux", textContent: "Force Termux Speech & TTS (even online)" }),
      el("option", { value: "browser_only", textContent: "Browser Web Speech only" }),
    ]);
    modeSel.value = currentSettings.voice_engine_mode || "auto";

    const engSel = el("select", { className: "text-input" }, [
      el("option", { value: "", textContent: "System Default Offline TTS Engine" }),
      ...(st.tts_engines || []).map((e) => el("option", { value: e.name || "", textContent: `${e.label || e.name}` })),
    ]);
    engSel.value = currentSettings.tts_engine || "";

    const stCard = el("div", { className: "tool-output" });
    stCard.textContent = JSON.stringify({
      termux_speech_to_text: st.termux_stt_available,
      termux_tts_speak: st.termux_tts_available,
      offline_detected_now: !navigator.onLine,
      engines_found: (st.tts_engines || []).length,
    }, null, 2);

    const saveBtn = el("button", { className: "btn-primary", textContent: "Save Voice Settings" });
    saveBtn.addEventListener("click", async () => {
      const upd = await apiJson("/api/settings", {
        method: "PUT",
        body: { voice_engine_mode: modeSel.value, tts_engine: engSel.value },
      });
      currentSettings = upd.settings;
      syncChatSettings(currentSettings);
      refreshVoiceIndicators();
      if (typeof window !== "undefined" && window.KyrosRefreshVoiceEngine) window.KyrosRefreshVoiceEngine();
      closeInspector();
      toast("Voice engine settings updated");
    });

    body.append(makeField("Voice Routing Mode", modeSel), makeField("Termux Offline TTS Engine", engSel), stCard, saveBtn);
  });
}

async function openArtemisInspector() {
  const [hier, apps] = await Promise.all([
    apiJson("/api/automation/hierarchy"),
    apiJson("/api/automation/apps?user=1"),
  ]);
  openInspector("Artemis Apps & Text Hierarchy", (body) => {
    body.appendChild(el("p", {
      className: "small muted",
      textContent: hier.reason || "",
    }));

    const qInp = el("input", { className: "text-input", type: "text", placeholder: "Type package filter or app name (e.g. youtube)…" });
    const appList = el("div", { className: "list-card glass" });
    const renderApps = (pkgs) => {
      appList.innerHTML = "";
      (pkgs || []).slice(0, 30).forEach((pkg) => {
        const btn = el("button", { className: "btn-soft", textContent: "Open" });
        btn.addEventListener("click", () => {
          closeInspector();
          runTool("artemis_open_app", { app: pkg });
        });
        appList.appendChild(el("div", { className: "tool-row" }, [
          el("div", { className: "grow" }, [
            el("b", { textContent: pkg.split(".").pop() || pkg }),
            el("span", { className: "small muted", style: { display: "block" }, textContent: pkg }),
          ]),
          btn,
        ]));
      });
    };
    renderApps(apps.packages || []);

    qInp.addEventListener("input", async () => {
      const q = qInp.value.trim().toLowerCase();
      renderApps((apps.packages || []).filter((p) => !q || p.toLowerCase().includes(q)));
    });

    const hOut = el("div", { className: "tool-output" });
    hOut.textContent = JSON.stringify({
      text_hierarchy_live: hier.available_live,
      phase7_apk_contract_ready: hier.phase7_ready,
      offline_capabilities: hier.available_offline_capabilities,
      active_notifications: hier.notification_text,
    }, null, 2);

    body.append(makeField("Installed User Apps (Offline Index)", qInp), appList, el("div", { className: "section-title", textContent: "Text Hierarchy Capability Status" }), hOut);
  });
}

export async function refreshAgentsAndTools() {
  const agRes = await apiJson("/api/agents");
  const agents = agRes.agents || [];
  const activeAgent = currentSettings.active_agent || "maya";

  const grid = document.getElementById("agentGrid");
  grid.innerHTML = "";
  agents.forEach((ag) => {
    const card = el("button", { className: "agent-card glass", "aria-pressed": String(ag.id === activeAgent) }, [
      el("span", { className: "agent-face", textContent: ag.badge }),
      el("b", { textContent: ag.name, style: { display: "block", marginTop: "10px", fontSize: "14.5px" } }),
      el("span", { className: "small muted", textContent: ag.role, style: { display: "block" } }),
      el("span", { className: `badge-mini ${ag.available ? "ok" : "warn"}`, textContent: ag.status_text, style: { marginTop: "8px" } }),
    ]);
    card.addEventListener("click", () => {
      openInspector(`${ag.name} · ${ag.role}`, (body) => {
        const useBtn = el("button", {
          className: "btn-primary",
          textContent: ag.id === currentSettings.active_agent ? "Currently Active Agent" : `Switch Active Agent to ${ag.name}`,
        });
        useBtn.addEventListener("click", async () => {
          const updated = await apiJson("/api/settings", { method: "PUT", body: { active_agent: ag.id } });
          currentSettings = updated.settings;
          syncChatSettings(currentSettings);
          closeInspector();
          await refreshAgentsAndTools();
          toast(`${ag.name} active`);
        });
        const items = [el("p", { className: "small muted", textContent: ag.description }), useBtn];
        if (ag.is_custom) {
          const delAgBtn = el("button", { className: "btn-soft", style: { marginTop: "10px", width: "100%", color: "var(--bad)" }, textContent: "Delete Custom Agent" });
          delAgBtn.addEventListener("click", async () => {
            await apiJson(`/api/agents/${encodeURIComponent(ag.id)}`, { method: "DELETE" });
            closeInspector();
            await refreshAgentsAndTools();
            toast(`Deleted ${ag.name}`);
          });
          items.push(delAgBtn);
        }
        body.append(...items);
      });
    });
    grid.appendChild(card);
  });
}

function openCreateAgentInspector() {
  openInspector("Create Working Agent", (body) => {
    const nameInp = el("input", { className: "text-input", type: "text", placeholder: "e.g. Coder Agent or Study Coach" });
    const roleInp = el("input", { className: "text-input", type: "text", placeholder: "e.g. Full-Stack UI Builder" });
    const promptInp = el("textarea", {
      className: "text-input",
      rows: "3",
      placeholder: "Describe how this agent works and what specialty it handles…",
    });
    const saveBtn = el("button", { className: "btn-primary", textContent: "Create Working Agent" });
    saveBtn.addEventListener("click", async () => {
      if (!nameInp.value.trim()) {
        toast("Enter an agent name");
        return;
      }
      await apiJson("/api/agents", {
        method: "POST",
        body: { name: nameInp.value.trim(), role: roleInp.value.trim() || "Specialist Worker", system_prompt: promptInp.value.trim() },
      });
      closeInspector();
      await refreshAgentsAndTools();
      toast(`Created ${nameInp.value.trim()}`);
    });
    body.append(
      makeField("Agent Name", nameInp),
      makeField("Role / Specialty", roleInp),
      makeField("Working Instructions", promptInp),
      saveBtn,
    );
  });
}

async function handleToggleWakeWord() {
  if (isWakeActive()) {
    stopWakeWord();
    await apiJson("/api/settings", { method: "PUT", body: { wake_word_enabled: false } });
    toast('Wake word "KYROS" disabled');
  } else {
    const ok = await startWakeWord();
    await apiJson("/api/settings", { method: "PUT", body: { wake_word_enabled: ok } });
    if (ok) toast('Listening for "KYROS" — hands-free reply ready');
  }
}

export async function initMore(initialSettings) {
  currentSettings = initialSettings || {};
  applyReducedBlur(Boolean(currentSettings.reduced_blur));
  configureVoice({ settings: currentSettings });
  refreshVoiceIndicators();

  document.getElementById("voiceSwitch").setAttribute("aria-checked", String(Boolean(currentSettings.voice_response)));
  document.getElementById("blurSwitch").setAttribute("aria-checked", String(Boolean(currentSettings.reduced_blur)));
  stopWakeWord();

  const modelBtn = document.getElementById("modelBtn");
  const modelMenu = document.getElementById("modelMenu");
  modelBtn.addEventListener("click", () => {
    const open = modelMenu.hidden;
    modelMenu.hidden = !open;
    modelBtn.setAttribute("aria-expanded", String(open));
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#modelSelect")) {
      modelMenu.hidden = true;
      modelBtn.setAttribute("aria-expanded", "false");
    }
  });

  document.getElementById("fetchActiveModelsBtn").addEventListener("click", async () => {
    const pid = currentSettings.active_provider || "gemini";
    try {
      const fres = await apiJson(`/api/providers/${encodeURIComponent(pid)}/fetch-models`, { method: "POST" });
      await refreshModels();
      toast(`Fetched ${fres.fetched_count || 0} models for ${pid}`);
    } catch (err) {
      toast(err.message);
    }
  });

  document.getElementById("refreshDeviceBtn").addEventListener("click", async () => {
    await refreshDeviceTelemetry();
    toast("Device telemetry refreshed");
  });

  const addAgentEl = document.getElementById("addAgentBtn");
  if (addAgentEl) addAgentEl.addEventListener("click", openCreateAgentInspector);
  document.getElementById("addMcpServerBtn").addEventListener("click", openAddMcpInspector);
  document.getElementById("openApiSettingsBtn").addEventListener("click", openProvidersAndSearchInspector);
  document.getElementById("openVoiceSettingsBtn").addEventListener("click", openVoiceSettingsInspector);
  document.getElementById("openArtemisBtn").addEventListener("click", openArtemisInspector);

  document.getElementById("voiceSwitch").addEventListener("click", async () => {
    const next = !Boolean(currentSettings.voice_response);
    const res = await apiJson("/api/settings", { method: "PUT", body: { voice_response: next } });
    currentSettings = res.settings;
    syncChatSettings(currentSettings);
    document.getElementById("voiceSwitch").setAttribute("aria-checked", String(next));
    toast(`Voice responses ${next ? "on" : "off"}`);
  });

  document.getElementById("blurSwitch").addEventListener("click", async () => {
    const next = !Boolean(currentSettings.reduced_blur);
    const res = await apiJson("/api/settings", { method: "PUT", body: { reduced_blur: next } });
    currentSettings = res.settings;
    applyReducedBlur(next);
    document.getElementById("blurSwitch").setAttribute("aria-checked", String(next));
    toast(`Reduced blur ${next ? "on" : "off"}`);
  });

  document.getElementById("wakeSwitch").addEventListener("click", handleToggleWakeWord);
  document.getElementById("homeWakeQuickBtn").addEventListener("click", handleToggleWakeWord);
  document.getElementById("homeLiveTalkBtn").addEventListener("click", toggleLiveTalk);
  document.getElementById("liveTalkStopBtn").addEventListener("click", stopLiveTalk);

  document.getElementById("openTermuxStatusBtn").addEventListener("click", async () => {
    const [health, audit] = await Promise.all([apiJson("/api/health"), apiJson("/api/audit")]);
    openInspector("Termux Bridge & Audit", (body) => {
      const pre = el("div", { className: "tool-output", style: { maxHeight: "340px" } });
      pre.textContent = JSON.stringify({
        version: health.version,
        bind: `${health.host}:${health.port}`,
        workspace_roots: health.workspace_roots,
        termux_api_binaries: health.termux_api,
        recent_audit: (audit.logs || []).slice(0, 12),
      }, null, 2);
      body.appendChild(pre);
    });
  });

  document.getElementById("exportBackupBtn").addEventListener("click", async () => {
    const res = await apiJson("/api/backup");
    const blob = new Blob([JSON.stringify(res.backup, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `kyros-v1-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    toast("Backup exported (API keys excluded)");
  });

  document.getElementById("closeInspBtn").addEventListener("click", closeInspector);

  onTabChange((tab) => {
    if (tab === "more") {
      refreshDeviceTelemetry();
      refreshModels();
      refreshMcpServers();
      refreshAgentsAndTools();
    }
  });

  await Promise.all([refreshDeviceTelemetry(), refreshModels(), refreshMcpServers(), refreshAgentsAndTools()]);
}
