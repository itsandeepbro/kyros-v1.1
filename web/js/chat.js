/** Chat UI: SSE streaming, Gemini Research sources, History, Projects, and Pinning. */

import { apiJson, streamPost } from "./api.js";
import { handleServerApproval } from "./approval.js";
import { goTab, toast } from "./nav.js";
import { setOrbState } from "./orb.js";
import { captureVoiceTurn, configureVoice, recordAudioAndTranscribe, speakResponse, stopSpeaking, toggleLiveTalk } from "./voice.js";

let currentConvId = null;
let currentProjectId = null;
let activeController = null;
let researchMode = false;
let currentSettings = {};
let historyFilter = "all";
let searchTimer = 0;

const chatLog = document.getElementById("chatLog");
const chatInput = document.getElementById("chatInput");
const homeInput = document.getElementById("homeInput");
const homeSend = document.getElementById("homeSend");
const chatSub = document.getElementById("chatSub");
const pinnedStrip = document.getElementById("pinnedStrip");
const historySheet = document.getElementById("historySheet");
const historyList = document.getElementById("historyList");
const projectCreateBox = document.getElementById("projectCreateBox");
const researchBtn = document.getElementById("researchToggleBtn");
const chatAttachBtn = document.getElementById("chatAttachBtn");
const chatFileInput = document.getElementById("chatFileInput");
const chatAttachChips = document.getElementById("chatAttachChips");
const chatModelSelect = document.getElementById("chatModelSelect");
let attachedFiles = [];

export function syncChatSettings(settings) {
  currentSettings = settings || {};
  researchMode = Boolean(currentSettings.research_mode);
  researchBtn.setAttribute("aria-pressed", String(researchMode));
  configureVoice({
    settings: currentSettings,
    onSendQuery: async (txt, opts = {}) => {
      return await sendMessage(txt, opts);
    },
  });
  updateChatSubtitle();
  refreshChatModelSelect();
}

export async function refreshChatModelSelect() {
  if (!chatModelSelect) return;
  try {
    const res = await apiJson("/api/models");
    const allModels = res.models || [];
    const avail = allModels.filter((m) => m.available);
    const list = avail.length ? avail : allModels.slice(0, 1);
    const activeId = res.active_model || currentSettings.active_model || "";
    const activeProv = res.active_provider || currentSettings.active_provider || "";

    chatModelSelect.innerHTML = "";
    list.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = `${m.provider}::${m.id}`;
      opt.textContent = m.label || m.id;
      if (m.id === activeId && m.provider === activeProv) opt.selected = true;
      chatModelSelect.appendChild(opt);
    });
  } catch {}
}

function renderAttachChips() {
  if (!chatAttachChips) return;
  chatAttachChips.innerHTML = "";
  if (!attachedFiles.length) {
    chatAttachChips.hidden = true;
    return;
  }
  chatAttachChips.hidden = false;
  attachedFiles.forEach((f, idx) => {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "pin-pill";
    pill.textContent = `📎 ${f.name} ✕`;
    pill.addEventListener("click", () => {
      attachedFiles.splice(idx, 1);
      renderAttachChips();
    });
    chatAttachChips.appendChild(pill);
  });
}

function updateChatSubtitle(conv = null) {
  if (!chatSub) return;
  if (conv?.project_name) {
    chatSub.hidden = false;
    chatSub.textContent = `◈ ${conv.project_name}`;
  } else {
    chatSub.hidden = true;
    chatSub.textContent = "";
  }
}

function renderFormattedText(container, rawText) {
  container.textContent = "";
  const txt = String(rawText || "");
  const tokenRe = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\((?:https?:\/\/|\/creations\/)[^)\s]+\)|https?:\/\/[^\s<>()]+|\/creations\/[A-Za-z0-9_.-]+\.html)/g;
  let lastIdx = 0;
  let m;
  while ((m = tokenRe.exec(txt)) !== null) {
    if (m.index > lastIdx) {
      container.appendChild(document.createTextNode(txt.slice(lastIdx, m.index)));
    }
    const tok = m[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      const b = document.createElement("strong");
      b.textContent = tok.slice(2, -2);
      container.appendChild(b);
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      const c = document.createElement("code");
      c.textContent = tok.slice(1, -1);
      container.appendChild(c);
    } else if (tok.startsWith("[")) {
      const lm = tok.match(/^\[([^\]\n]+)\]\(((?:https?:\/\/|\/creations\/)[^)\s]+)\)$/);
      if (lm) {
        const a = document.createElement("a");
        a.className = "inline-link";
        a.href = lm[2];
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = `${lm[1]} (${lm[2]})`;
        container.appendChild(a);
      } else {
        container.appendChild(document.createTextNode(tok));
      }
    } else {
      const a = document.createElement("a");
      a.className = "inline-link";
      a.href = tok;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = tok;
      container.appendChild(a);
    }
    lastIdx = tokenRe.lastIndex;
  }
  if (lastIdx < txt.length) {
    container.appendChild(document.createTextNode(txt.slice(lastIdx)));
  }
}

function scrollChat() {
  requestAnimationFrame(() => {
    chatLog.scrollTop = chatLog.scrollHeight;
  });
}

function speakIfEnabled(text, suppress = false) {
  if (suppress || !currentSettings.voice_response || !text) return;
  speakResponse(text, { forceSpeak: false });
}

function createBubble(role, text = "", meta = {}) {
  const el = document.createElement("div");
  el.className = `msg ${role === "user" ? "user" : "ai"}`;

  const body = document.createElement("div");
  if (role === "user") body.textContent = text;
  else renderFormattedText(body, text);
  el.appendChild(body);

  if (role !== "user") {
    appendMetaBlocks(el, meta);
  }

  chatLog.appendChild(el);
  scrollChat();
  return { el, body };
}

function appendMetaBlocks(el, meta = {}) {
  // Remove previous copy/meta blocks on re-render
  el.querySelectorAll(".sources-box,.term-out,.copy").forEach((n) => n.remove());

  const actions = Array.isArray(meta.tool_result?.output?.actions) ? meta.tool_result.output.actions : [];
  const openUrl = meta.tool_result?.output?.open_url || meta.needle_result?.results?.[0]?.output?.open_url;
  const fullUrl = meta.tool_result?.output?.full_url || "";
  const intentUrl = meta.tool_result?.output?.launch_intent_url || meta.needle_result?.results?.[0]?.output?.launch_intent_url;
  const launchItems = actions.length
    ? actions.filter((x) => x.open_url || x.full_url || x.launch_intent_url)
    : ((openUrl || fullUrl || intentUrl) ? [{
        app: meta.tool_result?.output?.app || meta.needle_result?.results?.[0]?.output?.package || "App",
        open_url: openUrl || "",
        full_url: fullUrl,
        launch_intent_url: intentUrl || "",
      }] : []);

  if (launchItems.length) {
    const btnRow = document.createElement("div");
    btnRow.className = "sources-box";
    btnRow.style.display = "flex";
    btnRow.style.flexWrap = "wrap";
    btnRow.style.gap = "8px";
    launchItems.forEach((item) => {
      const a = document.createElement("a");
      a.className = "btn-soft";
      a.style.display = "inline-block";
      a.style.textDecoration = "none";
      a.style.wordBreak = "break-all";
      const linkTarget = item.full_url || item.open_url || item.launch_intent_url;
      a.href = linkTarget;
      if (item.open_url || item.full_url) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
      a.textContent = (item.full_url || item.open_url)
        ? `↗ Open ${item.full_url || item.open_url}`
        : `↗ Launch ${item.app || "App"}`;
      btnRow.appendChild(a);
    });
    el.appendChild(btnRow);
  }

  if (meta.fallback_from || meta.switched_from) {
    const infoBox = document.createElement("div");
    infoBox.className = "sources-box";
    const badge = document.createElement("span");
    badge.className = "sources-label";
    badge.textContent = meta.fallback_from
      ? `Offline failover (${meta.fallback_from} unavailable -> LFM2.5-230M)`
      : `Auto-upgraded from ${meta.switched_from} -> Gemini`;
    infoBox.appendChild(badge);
    el.appendChild(infoBox);
  }

  const sources = Array.isArray(meta.sources) ? meta.sources : [];
  if (sources.length > 0) {
    const box = document.createElement("div");
    box.className = "sources-box";
    const lbl = document.createElement("span");
    lbl.className = "sources-label";
    lbl.textContent = `Verified Sources (${sources.length})`;
    box.appendChild(lbl);
    sources.forEach((s) => {
      const a = document.createElement("a");
      a.className = "source-link";
      a.href = s.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = `↗ ${s.title || s.url}`;
      box.appendChild(a);
    });
    el.appendChild(box);
  } else if (meta.research_status === "no_grounding_sources") {
    const box = document.createElement("div");
    box.className = "sources-box";
    const lbl = document.createElement("span");
    lbl.className = "sources-label warn";
    lbl.textContent = "Note: No verified search links returned — treat answer as AI explanation.";
    box.appendChild(lbl);
    el.appendChild(box);
  }

  const copy = document.createElement("button");
  copy.className = "copy";
  copy.type = "button";
  copy.textContent = "⧉ Copy";
  copy.addEventListener("click", () => {
    const txt = el.firstChild?.textContent || "";
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(txt).then(() => toast("Copied")).catch(() => toast("Clipboard unavailable"));
    }
  });
  el.appendChild(copy);
}

export async function loadPinnedBar() {
  try {
    const [convRes, projRes] = await Promise.all([
      apiJson("/api/conversations?pinned=1"),
      apiJson("/api/projects"),
    ]);
    const pinnedProjects = (projRes.projects || []).filter((p) => p.pinned);
    const pinnedConvs = convRes.conversations || [];
    pinnedStrip.innerHTML = "";

    if (!pinnedProjects.length && !pinnedConvs.length) {
      pinnedStrip.hidden = true;
      return;
    }
    pinnedStrip.hidden = false;

    pinnedProjects.forEach((p) => {
      const btn = document.createElement("button");
      btn.className = `pin-pill ${currentProjectId === p.id ? "active" : ""}`;
      btn.textContent = `◈ ${p.name}`;
      btn.addEventListener("click", () => openProjectView(p));
      pinnedStrip.appendChild(btn);
    });

    pinnedConvs.forEach((c) => {
      const btn = document.createElement("button");
      btn.className = `pin-pill ${currentConvId === c.id ? "active" : ""}`;
      btn.textContent = `★ ${c.title}`;
      btn.addEventListener("click", () => openConversation(c.id));
      pinnedStrip.appendChild(btn);
    });
  } catch {
    pinnedStrip.hidden = true;
  }
}

export async function openConversation(convId) {
  const res = await apiJson(`/api/conversations/${encodeURIComponent(convId)}`);
  const conv = res.conversation;
  currentConvId = conv.id;
  currentProjectId = conv.project_id || null;
  updateChatSubtitle(conv);

  chatLog.innerHTML = "";
  if (!conv.messages.length) {
    createBubble("ai", "Ready. Ask anything, search the web, or control your device.");
  } else {
    conv.messages.forEach((m) => createBubble(m.role, m.content, m.meta || {}));
  }
  historySheet.classList.remove("open");
  loadPinnedBar();
}

async function openProjectView(proj) {
  currentProjectId = proj.id;
  const res = await apiJson(`/api/conversations?project_id=${encodeURIComponent(proj.id)}`);
  const list = res.conversations || [];
  if (list.length > 0) {
    await openConversation(list[0].id);
  } else {
    const created = await apiJson("/api/conversations", {
      method: "POST",
      body: { title: `${proj.name} · Chat`, project_id: proj.id },
    });
    await openConversation(created.conversation.id);
  }
  toast(`Project: ${proj.name}`);
}

export async function startNewConversation(projectId = currentProjectId) {
  if (activeController) activeController.abort();
  const res = await apiJson("/api/conversations", {
    method: "POST",
    body: {
      title: "New conversation",
      project_id: projectId || null,
      agent_id: currentSettings.active_agent || "maya",
      model_id: currentSettings.active_model || "gemini-3.5-flash-lite",
    },
  });
  await openConversation(res.conversation.id);
}

export async function sendMessage(rawText, opts = {}) {
  stopSpeaking();
  const baseText = (rawText ?? chatInput.value).trim();
  if (!baseText && !attachedFiles.length) return { text: "", error: "" };
  if (activeController) activeController.abort();
  activeController = new AbortController();

  if (!currentConvId) {
    await startNewConversation(currentProjectId);
  }

  let displayMsg = baseText;
  let sendPayloadMsg = baseText;
  if (attachedFiles.length) {
    const names = attachedFiles.map((f) => f.name).join(", ");
    displayMsg = baseText ? `${baseText}\n📎 ${names}` : `📎 ${names}`;
    const fileBlocks = attachedFiles.map((f) => {
      if (f.textContent !== null) {
        return `[File: ${f.name}]\n\`\`\`\n${f.textContent}\n\`\`\``;
      }
      return `[Attached file: ${f.name} (${f.type || "binary"}, ${Math.round(f.size / 1024)} KB)]`;
    }).join("\n\n");
    sendPayloadMsg = baseText ? `${baseText}\n\n${fileBlocks}` : `Analyze the attached file(s):\n\n${fileBlocks}`;
    attachedFiles = [];
    renderAttachChips();
  }

  const text = sendPayloadMsg;
  chatInput.value = "";
  chatInput.style.height = "auto";
  createBubble("user", displayMsg);
  setOrbState("thinking");

  const typing = document.createElement("div");
  typing.className = "msg ai";
  typing.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
  chatLog.appendChild(typing);
  scrollChat();

  let aiBubble = null;
  let accumulated = "";
  let finalResult = { text: "", error: "" };

  try {
    await streamPost(
      "/api/chat/stream",
      {
        conversation_id: currentConvId,
        project_id: currentProjectId,
        message: text,
        research: researchMode,
        agent_id: currentSettings.active_agent || "maya",
        model_id: currentSettings.active_model || "gemini-3.5-flash-lite",
        provider: currentSettings.active_provider || "gemini",
      },
      {
        meta: (d) => {
          currentConvId = d.conversation_id;
        },
        delta: (d) => {
          if (typing.parentNode) typing.remove();
          if (!aiBubble) {
            setOrbState("speaking");
            aiBubble = createBubble("ai", "");
          }
          accumulated += d.text || "";
          renderFormattedText(aiBubble.body, accumulated);
          scrollChat();
        },
        tool: (d) => {
          if (typing.parentNode) typing.remove();
          if (!aiBubble) aiBubble = createBubble("ai", "");
          const isNeedle = d.tool === "needle3";
          appendMetaBlocks(aiBubble.el, isNeedle ? { needle_result: d.result } : { tool_result: d.result });
          const actions = Array.isArray(d.result?.output?.actions) ? d.result.output.actions : [];
          const firstAction = actions.find((x) => x.open_url || x.launch_intent_url);
          const openUrl = firstAction?.open_url || d.result?.output?.open_url || d.result?.results?.[0]?.output?.open_url;
          const intentUrl = firstAction?.launch_intent_url || d.result?.output?.launch_intent_url || d.result?.results?.[0]?.output?.launch_intent_url;
          if (openUrl) {
            try { window.open(openUrl, "_blank", "noopener"); } catch {}
          } else if (intentUrl && actions.length <= 1) {
            try { window.location.href = intentUrl; } catch {}
          }
        },
        approval: async (d) => {
          if (typing.parentNode) typing.remove();
          const msgTxt = d.message || "Approval required.";
          if (!aiBubble) aiBubble = createBubble("ai", msgTxt);
          finalResult = { text: msgTxt, error: "" };
          await handleServerApproval(d.approval, (execRes) => {
            createBubble("ai", `Approved execution complete: ${JSON.stringify(execRes.result || execRes)}`);
          });
        },
        sources: (d) => {
          if (aiBubble) appendMetaBlocks(aiBubble.el, d);
        },
        error: (d) => {
          if (typing.parentNode) typing.remove();
          setOrbState("error");
          const errMsg = d.error || "Request failed.";
          finalResult = { text: "", error: errMsg };
          createBubble("ai", errMsg);
          setTimeout(() => setOrbState("idle"), 2000);
        },
        done: (d) => {
          if (typing.parentNode) typing.remove();
          const finalText = d.text || accumulated;
          if (!finalResult.error) finalResult = { text: finalText, error: "" };
          if (aiBubble) {
            renderFormattedText(aiBubble.body, finalText);
            appendMetaBlocks(aiBubble.el, d);
            speakIfEnabled(finalText, opts.suppressAutoSpeak);
          }
          setTimeout(() => setOrbState("idle"), 700);
          loadPinnedBar();
        },
      },
      activeController.signal,
    );
  } catch (err) {
    if (typing.parentNode) typing.remove();
    if (err.name !== "AbortError") {
      setOrbState("error");
      finalResult = { text: "", error: err.message || "Connection error." };
      createBubble("ai", finalResult.error);
      setTimeout(() => setOrbState("idle"), 2000);
    }
  } finally {
    activeController = null;
  }
  return finalResult;
}

async function renderHistorySheet() {
  const q = document.getElementById("chatSearchInput").value.trim();
  projectCreateBox.hidden = historyFilter !== "projects";
  historyList.innerHTML = "";

  if (historyFilter === "projects") {
    const res = await apiJson("/api/projects");
    const projects = (res.projects || []).filter((p) => !q || p.name.toLowerCase().includes(q.toLowerCase()));
    if (!projects.length) {
      const empty = document.createElement("div");
      empty.className = "list-row";
      empty.textContent = "No projects yet. Create one above to separate project chats from normal chats.";
      historyList.appendChild(empty);
      return;
    }
    projects.forEach((p) => {
      const row = document.createElement("div");
      row.className = "list-row";

      const openBtn = document.createElement("button");
      openBtn.className = "grow";
      openBtn.style.textAlign = "left";
      const b = document.createElement("b");
      b.textContent = p.name;
      const sp = document.createElement("span");
      sp.textContent = `${p.chat_count || 0} chats · Project`;
      openBtn.append(b, sp);
      openBtn.addEventListener("click", () => {
        historySheet.classList.remove("open");
        openProjectView(p);
      });

      const pinBtn = document.createElement("button");
      pinBtn.className = "btn-soft";
      pinBtn.textContent = p.pinned ? "Unpin" : "Pin";
      pinBtn.addEventListener("click", async () => {
        await apiJson(`/api/projects/${encodeURIComponent(p.id)}`, {
          method: "PATCH",
          body: { pinned: !p.pinned },
        });
        renderHistorySheet();
        loadPinnedBar();
      });

      const delBtn = document.createElement("button");
      delBtn.className = "icon-btn";
      delBtn.style.width = "32px";
      delBtn.style.height = "32px";
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", async () => {
        const resDel = await apiJson(`/api/projects/${encodeURIComponent(p.id)}`, { method: "DELETE" });
        if (resDel.requires_approval) {
          await handleServerApproval(resDel.approval, () => {
            if (currentProjectId === p.id) currentProjectId = null;
            renderHistorySheet();
            loadPinnedBar();
          });
        }
      });

      row.append(openBtn, pinBtn, delBtn);
      historyList.appendChild(row);
    });
    return;
  }

  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (historyFilter === "general") params.set("general", "1");
  if (historyFilter === "pinned") params.set("pinned", "1");

  const res = await apiJson(`/api/conversations?${params.toString()}`);
  const convs = res.conversations || [];
  if (!convs.length) {
    const empty = document.createElement("div");
    empty.className = "list-row";
    empty.textContent = "No matching conversations.";
    historyList.appendChild(empty);
    return;
  }

  convs.forEach((c) => {
    const row = document.createElement("div");
    row.className = "list-row";

    const openBtn = document.createElement("button");
    openBtn.className = "grow";
    openBtn.style.textAlign = "left";
    const b = document.createElement("b");
    b.textContent = c.title;
    const sp = document.createElement("span");
    sp.textContent = `${c.project_name ? "Project: " + c.project_name : "Normal Chat"} · ${c.message_count || 0} msgs`;
    openBtn.append(b, sp);
    openBtn.addEventListener("click", () => openConversation(c.id));

    const pinBtn = document.createElement("button");
    pinBtn.className = "btn-soft";
    pinBtn.textContent = c.pinned ? "Unpin" : "Pin";
    pinBtn.addEventListener("click", async () => {
      await apiJson(`/api/conversations/${encodeURIComponent(c.id)}`, {
        method: "PATCH",
        body: { pinned: !c.pinned },
      });
      renderHistorySheet();
      loadPinnedBar();
    });

    const delBtn = document.createElement("button");
    delBtn.className = "icon-btn";
    delBtn.style.width = "32px";
    delBtn.style.height = "32px";
    delBtn.textContent = "✕";
    delBtn.addEventListener("click", async () => {
      const resDel = await apiJson(`/api/conversations/${encodeURIComponent(c.id)}`, { method: "DELETE" });
      if (resDel.requires_approval) {
        await handleServerApproval(resDel.approval, async () => {
          if (currentConvId === c.id) {
            currentConvId = null;
            chatLog.innerHTML = "";
          }
          await renderHistorySheet();
          await loadPinnedBar();
        });
      }
    });

    row.append(openBtn, pinBtn, delBtn);
    historyList.appendChild(row);
  });
}

function wirePushToTalk(btn, onText) {
  let holdTimer = 0;
  let holdAbort = null;
  let handledHold = false;
  let busy = false;

  const setListeningUI = (on) => {
    btn.classList.toggle("on", on);
    btn.setAttribute("aria-pressed", String(on));
    setOrbState(on ? "listening" : "idle");
  };

  btn.addEventListener("pointerdown", () => {
    if (busy) return;
    handledHold = false;
    holdTimer = setTimeout(async () => {
      handledHold = true;
      busy = true;
      holdAbort = new AbortController();
      setListeningUI(true);
      try {
        const cap = await recordAudioAndTranscribe({ maxMs: 8000, signal: holdAbort.signal });
        if (cap.ok && cap.text) await onText(cap.text);
        else toast("No speech detected");
      } catch (err) {
        setOrbState("error");
        toast(err.message || "Voice capture unavailable");
      } finally {
        busy = false;
        holdAbort = null;
        setListeningUI(false);
      }
    }, 360);
  });

  const endHold = () => {
    clearTimeout(holdTimer);
    if (holdAbort) holdAbort.abort();
  };
  btn.addEventListener("pointerup", endHold);
  btn.addEventListener("pointercancel", endHold);

  btn.addEventListener("click", async () => {
    if (handledHold || busy) {
      handledHold = false;
      return;
    }
    busy = true;
    setListeningUI(true);
    try {
      const cap = await captureVoiceTurn({ timeoutMs: 12000 });
      if (cap.ok && cap.text) await onText(cap.text);
      else toast("No speech detected");
    } catch (err) {
      setOrbState("error");
      toast(err.message || "Voice capture unavailable");
      setTimeout(() => { if (!busy) setOrbState("idle"); }, 1400);
    } finally {
      busy = false;
      setListeningUI(false);
    }
  });
}

export async function initChat() {
  homeInput.addEventListener("input", () => {
    homeSend.disabled = !homeInput.value.trim();
  });

  document.getElementById("homeResearchBtn").addEventListener("click", () => {
    if (!homeInput.value.startsWith("/research ")) {
      homeInput.value = `/research ${homeInput.value}`;
      homeSend.disabled = false;
    }
    homeInput.focus();
  });

  document.getElementById("homeComposer").addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = homeInput.value.trim();
    if (!val) return;
    homeInput.value = "";
    homeSend.disabled = true;
    goTab("chat");
    await sendMessage(val);
  });

  document.getElementById("chatComposer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage();
  });

  chatInput.addEventListener("input", () => {
    chatInput.style.height = "auto";
    chatInput.style.height = `${Math.min(110, chatInput.scrollHeight)}px`;
  });
  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  document.querySelectorAll("[data-prompt]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      goTab("chat");
      await sendMessage(btn.dataset.prompt);
    });
  });

  document.getElementById("newChatBtn").addEventListener("click", async () => {
    currentProjectId = null;
    await startNewConversation(null);
    toast("New normal chat started");
  });

  researchBtn.addEventListener("click", async () => {
    researchMode = !researchMode;
    researchBtn.setAttribute("aria-pressed", String(researchMode));
    await apiJson("/api/settings", { method: "PUT", body: { research_mode: researchMode } });
    updateChatSubtitle();
    toast(researchMode ? "Gemini Web Research enabled" : "Standard chat mode");
  });

  if (chatAttachBtn && chatFileInput) {
    chatAttachBtn.addEventListener("click", () => chatFileInput.click());
    chatFileInput.addEventListener("change", async () => {
      const files = Array.from(chatFileInput.files || []);
      for (const file of files.slice(0, 4)) {
        const isText = /^text\//i.test(file.type) || /\.(txt|md|py|js|ts|json|csv|html|css|xml|log|sh|yaml|yml)$/i.test(file.name);
        let textContent = null;
        if (isText && file.size <= 65536) {
          try {
            textContent = await file.text();
          } catch {}
        }
        attachedFiles.push({ name: file.name, size: file.size, type: file.type, textContent });
      }
      chatFileInput.value = "";
      renderAttachChips();
    });
  }

  if (chatModelSelect) {
    chatModelSelect.addEventListener("change", async () => {
      const [provider, model] = (chatModelSelect.value || "").split("::");
      if (!provider || !model) return;
      try {
        const updated = await apiJson("/api/settings", {
          method: "PUT",
          body: { active_provider: provider, active_model: model },
        });
        currentSettings = updated.settings;
        updateChatSubtitle();
        toast(`Model: ${model}`);
      } catch (err) {
        toast(err.message || "Failed switching model");
      }
    });
  }

  document.getElementById("openHistoryBtn").addEventListener("click", async () => {
    historySheet.classList.add("open");
    await renderHistorySheet();
  });
  document.getElementById("closeHistoryBtn").addEventListener("click", () => historySheet.classList.remove("open"));

  document.querySelectorAll("[data-hist-tab]").forEach((b) => {
    b.addEventListener("click", () => {
      historyFilter = b.dataset.histTab;
      document.querySelectorAll("[data-hist-tab]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      renderHistorySheet();
    });
  });

  document.getElementById("chatSearchInput").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(renderHistorySheet, 180);
  });

  document.getElementById("createProjectBtn").addEventListener("click", async () => {
    const inp = document.getElementById("newProjectName");
    const name = inp.value.trim();
    if (!name) return;
    await apiJson("/api/projects", { method: "POST", body: { name } });
    inp.value = "";
    await renderHistorySheet();
    await loadPinnedBar();
    toast("Project created");
  });

  wirePushToTalk(document.getElementById("homeMic"), async (txt) => {
    goTab("chat");
    await sendMessage(txt);
  });
  wirePushToTalk(document.getElementById("chatMic"), async (txt) => {
    await sendMessage(txt);
  });
  document.getElementById("chatLiveBtn").addEventListener("click", toggleLiveTalk);

  // Reading Space toggle
  const readingBtn = document.getElementById("readingSpaceBtn");
  const chatScreen = document.getElementById("screen-chat");
  if (readingBtn && chatScreen) {
    readingBtn.addEventListener("click", () => {
      const on = chatScreen.classList.toggle("reading-mode");
      readingBtn.setAttribute("aria-pressed", String(on));
      toast(on ? "Reading Space enabled" : "Reading Space normal");
    });
  }

  // Pull Up / Pull Down Handle for Timings With Chat & Reading Space
  const pullHandle = document.getElementById("chatPullHandle");
  const utilPanel = document.getElementById("chatUtilityPanel");
  const pullLabel = document.getElementById("chatPullLabel");
  if (pullHandle && utilPanel) {
    const setUtilOpen = (open) => {
      utilPanel.hidden = !open;
      if (pullLabel) pullLabel.textContent = open ? "Pull ↑ Hide Timings" : "Pull ↓ Timings & Reading";
    };
    let dragY = 0;
    let moved = false;
    pullHandle.addEventListener("pointerdown", (e) => { dragY = e.clientY; moved = false; });
    pullHandle.addEventListener("pointermove", (e) => {
      const dy = e.clientY - dragY;
      if (dy > 24) { moved = true; setUtilOpen(true); }
      else if (dy < -24) { moved = true; setUtilOpen(false); }
    });
    pullHandle.addEventListener("click", () => {
      if (!moved) setUtilOpen(utilPanel.hidden);
    });
  }

  // Timings With Chat live stopwatch/countdown
  let timerSec = 25 * 60;
  let timerRunning = false;
  const timerDisp = document.getElementById("chatTimerDisplay");
  const drawChatTimer = () => {
    if (!timerDisp) return;
    const m = Math.floor(timerSec / 60);
    const s = timerSec % 60;
    timerDisp.textContent = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  };
  setInterval(() => {
    if (timerRunning && timerSec > 0) {
      timerSec -= 1;
      drawChatTimer();
      if (timerSec === 0) {
        timerRunning = false;
        toast("Study timing block complete!");
      }
    }
  }, 1000);
  document.getElementById("chatTimerStartBtn")?.addEventListener("click", () => { timerRunning = true; toast("Chat timing started"); });
  document.getElementById("chatTimerPauseBtn")?.addEventListener("click", () => { timerRunning = false; });
  document.getElementById("chatTimerResetBtn")?.addEventListener("click", () => { timerRunning = false; timerSec = 25 * 60; drawChatTimer(); });

  // Load most recent conversation or seed one
  const list = await apiJson("/api/conversations");
  if ((list.conversations || []).length > 0) {
    await openConversation(list.conversations[0].id);
  } else {
    await startNewConversation(null);
  }
}
