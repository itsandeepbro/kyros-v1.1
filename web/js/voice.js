/** Live Talk, Offline-Only Termux Speech/TTS Guard, and Hands-Free "KYROS" Wake Word Engine. */

import { apiJson } from "./api.js";
import { toast } from "./nav.js";
import { setOrbState } from "./orb.js";

const WAKE_WORD_PREFIX_RE = /^(?:(?:hey|ok|okay|hi|hello|yo)\s+)?(kyros|kairos|kairo|chaos|cyrus)\b[\s,.:;-]*(.*)$/i;
const WAKE_WORD_INLINE_RE = /\b(kyros|kairos|kairo|chaos|cyrus)\b[\s,.:;-]*(.*)$/i;

let voiceSettings = {};
let sendHandler = null;
let liveTalkActive = false;
let liveTalkAbort = false;

let wakeActive = false;
let wakeBusy = false;
let wakeRecognition = null;
let wakeStream = null;
let lastWakeTriggerAt = 0;
let activeAudio = null;
let audioUnlocked = false;
let lastSpokenText = "";
let lastSpokenEndedAt = 0;
let lastBargeInAt = 0;
export const BARGE_IN_STOP_BUDGET_MS = 180;

function ensureAudioUnlocked() {
  if (audioUnlocked) return;
  audioUnlocked = true;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (Ctx) {
      const ctx = new Ctx();
      if (ctx.state === "suspended") ctx.resume().catch(() => {});
    }
  } catch {}
}

if (typeof window !== "undefined") {
  window.addEventListener("pointerdown", ensureAudioUnlocked, { once: true, passive: true });
  window.addEventListener("keydown", ensureAudioUnlocked, { once: true, passive: true });
}

export function configureVoice({ settings, onSendQuery }) {
  if (settings) voiceSettings = settings;
  if (onSendQuery) sendHandler = onSendQuery;
  refreshVoiceIndicators();
}

export function sanitizeSpeechText(raw) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, " code block omitted. ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[#*_~>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function isOfflineSpeechMode(forceOfflineFallback = false) {
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "force_termux") return true;
  if (mode === "browser_only") return false;
  // Default 'auto': use Termux Speech & TTS ONLY when offline
  return forceOfflineFallback || !navigator.onLine;
}

export function matchWakeWord(transcript) {
  const clean = String(transcript || "").trim();
  if (!clean) return { matched: false, command: "" };
  const pre = clean.match(WAKE_WORD_PREFIX_RE);
  if (pre) return { matched: true, command: (pre[2] || "").trim() };
  const inl = clean.match(WAKE_WORD_INLINE_RE);
  if (inl) return { matched: true, command: (inl[2] || "").trim() };
  return { matched: false, command: clean };
}

function pickNaturalVoice() {
  if (!("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices() || [];
  return (
    voices.find((v) => /en[-_]?GB/i.test(v.lang) && /alan|daniel|george|ryan|arthur|natural|neural|male/i.test(v.name)) ||
    voices.find((v) => /en[-_]?GB/i.test(v.lang)) ||
    voices.find((v) => /en[-_]?IN/i.test(v.lang) && /natural|neural|prabhat|rishi/i.test(v.name)) ||
    voices.find((v) => /^en/i.test(v.lang)) ||
    null
  );
}

function speakBrowser(cleanText) {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) {
      resolve(false);
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(cleanText.slice(0, 750));
      const voice = pickNaturalVoice();
      if (voice) utter.voice = voice;
      utter.lang = voice?.lang || "en-GB";
      utter.rate = 1.04;
      utter.pitch = 0.90;
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(guard);
        resolve(ok);
      };
      // Safety timer in case mobile WebView skips onend
      const estMs = Math.min(24000, Math.max(3500, cleanText.length * 85));
      const guard = setTimeout(() => finish(true), estMs);
      utter.onend = () => finish(true);
      utter.onerror = () => finish(false);
      window.speechSynthesis.speak(utter);
    } catch {
      resolve(false);
    }
  });
}

function playAudioBase64(b64, mimeType = "audio/wav") {
  return new Promise((resolve) => {
    try {
      stopSpeaking();
      ensureAudioUnlocked();
      let srcUrl = `data:${mimeType};base64,${b64}`;
      let objUrl = "";
      try {
        const bin = atob(b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        objUrl = URL.createObjectURL(new Blob([bytes], { type: mimeType }));
        srcUrl = objUrl;
      } catch {}
      const audio = new Audio(srcUrl);
      activeAudio = audio;
      const done = (ok) => {
        if (activeAudio === audio) activeAudio = null;
        if (objUrl) {
          try { URL.revokeObjectURL(objUrl); } catch {}
        }
        resolve(ok);
      };
      audio.onended = () => done(true);
      audio.onerror = () => done(false);
      audio.play().catch(() => done(false));
    } catch {
      resolve(false);
    }
  });
}

function encodeWav16k(floatChunks, inputRate) {
  let totalLen = 0;
  for (const c of floatChunks) totalLen += c.length;
  const merged = new Float32Array(totalLen);
  let off = 0;
  for (const c of floatChunks) {
    merged.set(c, off);
    off += c.length;
  }
  const targetRate = 16000;
  const ratio = inputRate > targetRate ? inputRate / targetRate : 1;
  const outLen = Math.max(1, Math.floor(merged.length / ratio));
  const pcmBytes = outLen * 2;
  const buf = new ArrayBuffer(44 + pcmBytes);
  const v = new DataView(buf);
  const wrStr = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  wrStr(0, "RIFF");
  v.setUint32(4, 36 + pcmBytes, true);
  wrStr(8, "WAVE");
  wrStr(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, targetRate, true);
  v.setUint32(28, targetRate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  wrStr(36, "data");
  v.setUint32(40, pcmBytes, true);
  let pos = 44;
  for (let i = 0; i < outLen; i++) {
    const idx = Math.min(merged.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, merged[idx]));
    v.setInt16(pos, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    pos += 2;
  }
  return new Uint8Array(buf);
}

function uint8ToBase64(bytes) {
  let bin = "";
  const step = 8192;
  for (let i = 0; i < bytes.length; i += step) {
    bin += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(bin);
}

function isEchoOfLastSpeech(text) {
  const clean = String(text || "").toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
  if (!clean) return false;
  if (Date.now() - lastSpokenEndedAt > 7000) return false;
  const spoken = lastSpokenText.toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim();
  if (!spoken) return false;
  const words = clean.split(" ");
  if (clean === spoken) return true;
  if (words.length <= 2 && spoken.includes(clean) && !["yes", "no", "battery", "home", "back"].includes(clean)) return true;
  return false;
}

export function playSfx(kind = "wake") {
  try {
    const a = new Audio(`/api/sfx?kind=${encodeURIComponent(kind)}`);
    a.volume = 0.7;
    a.play().catch(() => {});
  } catch {}
}

async function voiceGuardAllowsSpeech() {
  try {
    const res = await apiJson("/api/voice/guard", { method: "GET" });
    if (res && res.should_speak === false) return false;
    if (res && res.guard && res.guard.should_speak === false) return false;
    return true;
  } catch {
    return true;
  }
}

function postVoiceMetric(sample) {
  try {
    apiJson("/api/voice/metrics", { method: "POST", body: sample }).catch(() => {});
  } catch {}
}

export async function speakResponse(rawText, { forceSpeak = false } = {}) {
  if (!forceSpeak && !voiceSettings.voice_response) return false;
  const clean = sanitizeSpeechText(rawText);
  if (!clean) return false;

  // Presence guard: never speak aloud during calls, active recordings, DND, or gaming.
  if (!(await voiceGuardAllowsSpeech())) {
    postVoiceMetric({
      path: "web_tts",
      ok: true,
      total_ms: 0,
      meta: { deferred: true, guard: "silent_defer", chars: clean.length },
    });
    return false;
  }

  lastSpokenText = clean;
  const startedAt = Date.now();
  let metricPosted = false;
  const markDone = (ok) => {
    lastSpokenEndedAt = Date.now();
    if (!metricPosted) {
      metricPosted = true;
      postVoiceMetric({
        path: "web_tts",
        ok: Boolean(ok),
        total_ms: Date.now() - startedAt,
        first_audio_ms: Date.now() - startedAt,
        meta: { engine: voiceSettings.voice_engine_mode || "auto", chars: clean.length },
      });
    }
    return ok;
  };

  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "browser_only") {
    return markDone(await speakBrowser(clean));
  }

  try {
    const res = await apiJson("/api/tts", {
      method: "POST",
      body: { text: clean, client_online: navigator.onLine },
    });
    if (res.silent || res.deferred || res.engine === "guard-defer") {
      return markDone(false);
    }
    if (res.audio_base64) {
      const played = await playAudioBase64(res.audio_base64, res.mime_type || "audio/wav");
      if (played) return markDone(true);
    }
    if (res.fallback === "browser" || !res.ok) {
      return markDone(await speakBrowser(clean));
    }
    return markDone(Boolean(res.ok));
  } catch {
    return markDone(await speakBrowser(clean));
  }
}

export function stopSpeaking() {
  if (activeAudio) {
    try {
      activeAudio.pause();
      activeAudio.src = "";
    } catch {}
    activeAudio = null;
  }
  if ("speechSynthesis" in window) {
    try { window.speechSynthesis.cancel(); } catch {}
  }
}

/** 100-200ms barge-in stop: kills local playback immediately, then notifies backend. */
export function bargeInStop(reason = "barge_in") {
  const started = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
  const wasSpeaking = Boolean(activeAudio) || Boolean(("speechSynthesis" in window) && window.speechSynthesis.speaking);
  stopSpeaking();
  lastBargeInAt = Date.now();
  if (wasSpeaking) {
    try {
      apiJson("/api/tts/stop", { method: "POST", body: { reason } }).catch(() => {});
    } catch {}
  }
  const elapsed = ((typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now()) - started;
  return elapsed <= BARGE_IN_STOP_BUDGET_MS;
}

async function runOfflineStt(timeoutMs, audioPayload = null) {
  const body = audioPayload
    ? { ...audioPayload, client_online: navigator.onLine }
    : { client_online: navigator.onLine, timeout: Math.round(timeoutMs / 1000) };
  let res = await apiJson("/api/stt", { method: "POST", body });
  // If audio blob failed (e.g. no Vosk model in ~/models/), try Termux speech-to-text next
  if (!res.ok && audioPayload) {
    res = await apiJson("/api/stt", {
      method: "POST",
      body: { client_online: navigator.onLine, timeout: Math.round(timeoutMs / 1000) },
    });
  }
  if (!res.ok) {
    throw new Error(res.error || "Offline speech recognition unavailable.");
  }
  return { ok: true, text: res.text || "", engine: res.source || "termux-stt" };
}

async function ensureMicPermission() {
  if (!navigator.mediaDevices?.getUserMedia) return true;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    return true;
  } catch {
    return false;
  }
}

export async function recordAudioAndTranscribe({ maxMs = 6500, silenceMs = 1200, signal = null, autoStopSilence = true } = {}) {
  stopSpeaking();
  if (!navigator.mediaDevices?.getUserMedia) {
    return await runOfflineStt(maxMs);
  }
  let stream = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
  } catch {
    return await runOfflineStt(maxMs);
  }

  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (AudioCtx) {
    const ctx = new AudioCtx();
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const chunks = [];
    let speechStarted = false;
    let silentForMs = 0;
    let settled = false;

    return await new Promise((resolve, reject) => {
      const finish = async () => {
        if (settled) return;
        settled = true;
        clearTimeout(maxTimer);
        try { proc.disconnect(); } catch {}
        try { src.disconnect(); } catch {}
        stream.getTracks().forEach((t) => t.stop());
        const rate = ctx.sampleRate || 48000;
        try { await ctx.close(); } catch {}
        try {
          if (!chunks.length) {
            resolve({ ok: false, text: "", engine: "whisper.cpp" });
            return;
          }
          const wav = encodeWav16k(chunks, rate);
          const sttRes = await runOfflineStt(maxMs, { audio_base64: uint8ToBase64(wav), mime_type: "audio/wav" });
          if (sttRes.ok && isEchoOfLastSpeech(sttRes.text)) {
            resolve({ ok: false, text: "", engine: sttRes.engine });
            return;
          }
          resolve(sttRes);
        } catch (err) {
          reject(err);
        }
      };

      const maxTimer = setTimeout(finish, maxMs);
      if (signal) {
        signal.addEventListener("abort", finish, { once: true });
      }

      proc.onaudioprocess = (ev) => {
        const ch = ev.inputBuffer.getChannelData(0);
        const copy = new Float32Array(ch.length);
        copy.set(ch);
        chunks.push(copy);
        if (autoStopSilence) {
          let sum = 0;
          for (let i = 0; i < copy.length; i++) sum += copy[i] * copy[i];
          const rms = Math.sqrt(sum / copy.length);
          const chunkMs = (copy.length / (ctx.sampleRate || 48000)) * 1000;
          if (rms > 0.018) {
            speechStarted = true;
            silentForMs = 0;
          } else if (speechStarted) {
            silentForMs += chunkMs;
            if (silentForMs >= silenceMs) finish();
          }
        }
      };
      src.connect(proc);
      proc.connect(ctx.destination);
    });
  }

  if (typeof MediaRecorder === "undefined") {
    stream.getTracks().forEach((t) => t.stop());
    return await runOfflineStt(maxMs);
  }
  const mimeType = MediaRecorder.isTypeSupported("audio/webm")
    ? "audio/webm"
    : (MediaRecorder.isTypeSupported("audio/ogg") ? "audio/ogg" : "");
  const rec = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
  const chunks = [];

  return await new Promise((resolve, reject) => {
    const cleanup = () => {
      stream.getTracks().forEach((t) => t.stop());
    };
    const timer = setTimeout(() => {
      try { if (rec.state !== "inactive") rec.stop(); } catch {}
    }, maxMs);

    if (signal) {
      signal.addEventListener("abort", () => {
        clearTimeout(timer);
        try { if (rec.state !== "inactive") rec.stop(); } catch {}
      }, { once: true });
    }

    rec.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };
    rec.onerror = async () => {
      clearTimeout(timer);
      cleanup();
      try {
        resolve(await runOfflineStt(maxMs));
      } catch (err) {
        reject(err);
      }
    };
    rec.onstop = async () => {
      clearTimeout(timer);
      cleanup();
      try {
        const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
        const buf = await blob.arrayBuffer();
        const b64 = uint8ToBase64(new Uint8Array(buf));
        resolve(await runOfflineStt(maxMs, { audio_base64: b64, mime_type: blob.type || "audio/webm" }));
      } catch (err) {
        reject(err);
      }
    };
    rec.start();
  });
}

export async function captureVoiceTurn({ onInterim = null, timeoutMs = 12000 } = {}) {
  bargeInStop("capture_start");
  const elapsed = Date.now() - lastSpokenEndedAt;
  if (elapsed < 450) {
    await new Promise((r) => setTimeout(r, 450 - elapsed));
  }
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (isOfflineSpeechMode()) {
    if (onInterim) onInterim("Recording offline via Whisper.cpp…");
    return await recordAudioAndTranscribe({ maxMs: Math.min(8000, timeoutMs), silenceMs: 1100 });
  }

  const micOk = await ensureMicPermission();
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR || !micOk) {
    if (mode === "browser_only") {
      throw new Error(micOk ? "Browser SpeechRecognition is unsupported on this browser." : "Microphone permission denied.");
    }
    return await recordAudioAndTranscribe({ maxMs: Math.min(8000, timeoutMs), silenceMs: 1100 });
  }

  return await new Promise((resolve, reject) => {
    const rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = true;
    rec.continuous = false;
    let finalBuf = "";
    let settled = false;

    const timer = setTimeout(() => {
      if (!settled) {
        try { rec.stop(); } catch {}
      }
    }, timeoutMs);

    rec.onresult = (ev) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const piece = ev.results[i][0]?.transcript || "";
        if (ev.results[i].isFinal) finalBuf += ` ${piece}`;
        else interim += piece;
      }
      if (onInterim) onInterim((finalBuf + " " + interim).trim());
    };

    rec.onerror = async (e) => {
      if (settled) return;
      const fallbackErrs = new Set(["network", "not-allowed", "service-not-allowed", "audio-capture", "no-speech"]);
      if (fallbackErrs.has(e.error) && mode !== "browser_only") {
        settled = true;
        clearTimeout(timer);
        try {
          resolve(await recordAudioAndTranscribe({ maxMs: 7000, silenceMs: 1100 }));
        } catch (err) {
          reject(err);
        }
        return;
      }
      settled = true;
      clearTimeout(timer);
      if (e.error === "aborted") {
        resolve({ ok: false, text: "", engine: "browser" });
      } else {
        reject(new Error(`Speech recognition error: ${e.error}`));
      }
    };

    rec.onend = async () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      const out = finalBuf.trim();
      if (out && !isEchoOfLastSpeech(out)) {
        resolve({ ok: true, text: out, engine: "browser" });
        return;
      }
      if (mode !== "browser_only") {
        try {
          resolve(await recordAudioAndTranscribe({ maxMs: 7000, silenceMs: 1100 }));
        } catch (err) {
          reject(err);
        }
        return;
      }
      resolve({ ok: false, text: "", engine: "browser" });
    };

    try {
      rec.start();
    } catch {
      settled = true;
      clearTimeout(timer);
      recordAudioAndTranscribe({ maxMs: 7000, silenceMs: 1100 }).then(resolve).catch(reject);
    }
  });
}

// ---------- Live Talk Continuous Hands-Free Mode ----------
function setLiveTalkUI(active, stateText = "", transcriptText = "") {
  const bar = document.getElementById("liveTalkBar");
  const homeBtn = document.getElementById("homeLiveTalkBtn");
  const chatBtn = document.getElementById("chatLiveBtn");
  const st = document.getElementById("liveTalkState");
  const eng = document.getElementById("liveTalkEngine");
  const tr = document.getElementById("liveTalkTranscript");

  if (bar) bar.hidden = !active;
  if (homeBtn) homeBtn.setAttribute("aria-pressed", String(active));
  if (chatBtn) chatBtn.setAttribute("aria-pressed", String(active));
  if (st && stateText) st.textContent = stateText;
  if (eng) {
    eng.textContent = isOfflineSpeechMode()
      ? "Engine: Termux Speech + TTS (Offline)"
      : "Engine: Browser Speech (Online · Auto Termux offline)";
  }
  if (tr && transcriptText) tr.textContent = transcriptText;
}

export function stopLiveTalk() {
  liveTalkAbort = true;
  liveTalkActive = false;
  bargeInStop("live_talk_stop");
  setLiveTalkUI(false);
  setOrbState("idle");
}

export async function startLiveTalk() {
  if (liveTalkActive) return;
  if (!sendHandler) {
    toast("Chat handler not ready yet");
    return;
  }

  // Temporarily pause passive wake listener while full Live Talk owns the mic
  const resumeWakeAfter = wakeActive;
  if (wakeActive) pauseWakeListenerOnly();

  liveTalkActive = true;
  liveTalkAbort = false;
  setLiveTalkUI(true, "Live Talk Starting…", "Speak naturally — say 'stop live talk' to finish.");

  while (liveTalkActive && !liveTalkAbort) {
    try {
      setOrbState("listening");
      setLiveTalkUI(true, "Listening…", "Waiting for your voice…");
      const cap = await captureVoiceTurn({
        onInterim: (txt) => {
          if (txt) setLiveTalkUI(true, "Listening…", `Hearing: "${txt}"`);
        },
        timeoutMs: 14000,
      });
      if (!liveTalkActive || liveTalkAbort) break;
      if (!cap.ok || !cap.text) continue;

      const heard = cap.text.trim();
      if (/^(?:stop|exit|end|quit)\s*(?:live\s*talk|listening)?$/i.test(heard)) {
        setLiveTalkUI(true, "Ending Live Talk", heard);
        await speakResponse("Stopping live talk.", { forceSpeak: true });
        break;
      }

      setLiveTalkUI(true, "Thinking…", `You: "${heard}"`);
      setOrbState("thinking");
      const replyObj = await sendHandler(heard, { fromVoice: true, suppressAutoSpeak: true });
      if (!liveTalkActive || liveTalkAbort) break;

      const replyText = replyObj?.text || replyObj?.error || "Done.";
      setLiveTalkUI(true, "Speaking…", replyText.slice(0, 140));
      setOrbState("speaking");
      await speakResponse(replyText, { forceSpeak: true });
      await new Promise((r) => setTimeout(r, 250));
    } catch (err) {
      setLiveTalkUI(true, "Voice Notice", err.message || "Voice turn failed.");
      setOrbState("error");
      toast(err.message || "Live Talk error");
      break;
    }
  }

  stopLiveTalk();
  if (resumeWakeAfter) startWakeWord();
}

export function toggleLiveTalk() {
  if (liveTalkActive) stopLiveTalk();
  else startLiveTalk();
}

// ---------- Hands-Free "KYROS" Wake Word (OFF by default) ----------
function setWakeUI(checked, statusText) {
  const sw = document.getElementById("wakeSwitch");
  const st = document.getElementById("wakeStatusText");
  const qBtn = document.getElementById("homeWakeQuickBtn");
  if (sw) sw.setAttribute("aria-checked", String(checked));
  if (st) st.textContent = statusText;
  if (qBtn) {
    qBtn.setAttribute("aria-pressed", String(checked));
    qBtn.textContent = checked ? '👂 Listening for "KYROS"' : "👂 Hey KYROS: Off";
  }
}

function pauseWakeListenerOnly() {
  if (wakeRecognition) {
    try {
      wakeRecognition.onend = null;
      wakeRecognition.stop();
    } catch {}
    wakeRecognition = null;
  }
}

export function stopWakeWord() {
  wakeActive = false;
  wakeBusy = false;
  pauseWakeListenerOnly();
  if (wakeStream) {
    wakeStream.getTracks().forEach((tr) => tr.stop());
    wakeStream = null;
  }
  setWakeUI(false, 'Say "KYROS" for hands-free listen & reply · Off');
}

async function handleWakeActivation(inlineCmd) {
  if (wakeBusy || !wakeActive) return;
  wakeBusy = true;
  pauseWakeListenerOnly();

  try {
    setOrbState("listening");
    let query = inlineCmd.trim();
    if (!query) {
      toast('Heard "KYROS" — speak your command');
      await speakResponse("Listening.", { forceSpeak: true });
      const cap = await captureVoiceTurn({ timeoutMs: 11000 });
      query = (cap.text || "").trim();
    }
    if (!query) {
      setOrbState("idle");
      return;
    }
    setOrbState("thinking");
    if (sendHandler) {
      const res = await sendHandler(query, { fromVoice: true, suppressAutoSpeak: true });
      const answer = res?.text || res?.error || "Done.";
      setOrbState("speaking");
      await speakResponse(answer, { forceSpeak: true });
    }
  } catch (err) {
    setOrbState("error");
    toast(err.message || "Wake command failed");
  } finally {
    wakeBusy = false;
    setOrbState("idle");
    if (wakeActive && !liveTalkActive) {
      setTimeout(() => bootWakeRecognizer(), 320);
    }
  }
}

function bootWakeRecognizer() {
  if (!wakeActive || wakeBusy || liveTalkActive) return;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return;

  const rec = new SR();
  wakeRecognition = rec;
  rec.lang = "en-IN";
  rec.continuous = true;
  rec.interimResults = true;

  rec.onresult = (ev) => {
    if (!wakeActive || wakeBusy) return;
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (!ev.results[i].isFinal) continue;
      const text = (ev.results[i][0]?.transcript || "").trim();
      if (isEchoOfLastSpeech(text)) continue;
      const matched = matchWakeWord(text);
      if (matched.matched) {
        const now = Date.now();
        if (now - lastWakeTriggerAt < 1800) return;
        lastWakeTriggerAt = now;
        handleWakeActivation(matched.command);
        return;
      }
    }
  };

  rec.onerror = (e) => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed") {
      stopWakeWord();
      setWakeUI(false, "Microphone permission denied");
      return;
    }
    if (e.error === "network") {
      stopWakeWord();
      setWakeUI(false, "Offline: use Live Talk (Termux Speech) for offline voice");
      toast("Passive browser wake-word requires online speech service; use Live Talk for offline Termux STT.");
    }
  };

  rec.onend = () => {
    if (wakeActive && !wakeBusy && !liveTalkActive) {
      setTimeout(bootWakeRecognizer, 420);
    }
  };

  try {
    rec.start();
  } catch {}
}

export async function startWakeWord() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!navigator.mediaDevices?.getUserMedia || !SR) {
    setWakeUI(false, "Unavailable: browser SpeechRecognition not supported");
    toast("Browser SpeechRecognition unsupported here; use Live Talk offline.");
    return false;
  }
  setWakeUI(true, "Requesting microphone permission…");
  try {
    if (!wakeStream) {
      wakeStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
  } catch {
    stopWakeWord();
    setWakeUI(false, "Microphone permission denied");
    toast("Microphone permission denied");
    return false;
  }

  wakeActive = true;
  setWakeUI(true, 'Listening for "KYROS" (hands-free reply)');
  bootWakeRecognizer();
  return true;
}

export function isWakeActive() {
  return wakeActive;
}

export function refreshVoiceIndicators() {
  const sum = document.getElementById("voiceEngineSummary");
  if (!sum) return;
  const mode = voiceSettings.voice_engine_mode || "auto";
  if (mode === "force_termux") {
    sum.textContent = "Force Termux Speech & TTS (even online)";
  } else if (mode === "browser_only") {
    sum.textContent = "Browser Web Speech only";
  } else {
    sum.textContent = navigator.onLine
      ? "Auto · Whisper.cpp / Browser online · Piper J.A.R.V.I.S."
      : "Auto (Offline · Whisper.cpp STT + Piper J.A.R.V.I.S. active)";
  }
}

window.addEventListener("online", refreshVoiceIndicators);
window.addEventListener("offline", refreshVoiceIndicators);
window.addEventListener("pointerdown", () => {
  if (activeAudio) bargeInStop("pointer_interrupt");
}, { passive: true });
window.addEventListener("keydown", (ev) => {
  if (activeAudio && (ev.key === "Escape" || ev.key === " ")) bargeInStop("key_interrupt");
}, { passive: true });
if (typeof window !== "undefined") {
  window.KyrosBargeIn = (reason) => bargeInStop(reason || "android_barge_in");
  window.KyrosCallActive = (active) => {
    if (active) bargeInStop("call_active");
  };
}
