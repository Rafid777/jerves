/* Personal JARVIS MK III Animated HUD PWA Client */
(() => {
  "use strict";

  const MIN_AUDIO_BYTES = 1500;
  const MIN_RECORD_MS = 450;

  const STORAGE_KEYS = {
    serverUrl: "jarvis_server_url",
    apiKey: "jarvis_api_key",
    autoplay: "jarvis_autoplay",
    micMode: "jarvis_mic_mode",
    voice: "jarvis_voice_override",
    chimes: "jarvis_chimes",
    target: "jarvis_device_target",
    lastAlertId: "jarvis_last_alert_id",
  };

  // DOM
  const body = document.body;
  const agentPill = document.getElementById("agentPill");
  const agentPillText = document.getElementById("agentPillText");
  const telInline = document.getElementById("telInline");
  const confirmBanner = document.getElementById("confirmBanner");
  const confirmSummary = document.getElementById("confirmSummary");
  const confirmApproveBtn = document.getElementById("confirmApproveBtn");
  const confirmCancelBtn = document.getElementById("confirmCancelBtn");
  const pttBtn = document.getElementById("pttBtn");
  const reactorCanvas = document.getElementById("reactorCanvas");
  const waveCanvas = document.getElementById("waveCanvas");
  const stateText = document.getElementById("stateText");
  const stateHint = document.getElementById("stateHint");
  const latestUserLine = document.getElementById("latestUserLine");
  const latestReplyText = document.getElementById("latestReplyText");
  const latestActions = document.getElementById("latestActions");
  const latestMeta = document.getElementById("latestMeta");
  const replayLatestBtn = document.getElementById("replayLatestBtn");
  const openLatestDrawerBtn = document.getElementById("openLatestDrawerBtn");
  const latestArtifactStrip = document.getElementById("latestArtifactStrip");
  const artifactBadge = document.getElementById("artifactBadge");
  const modeToggleBtn = document.getElementById("modeToggleBtn");
  const cameraToggleBtn = document.getElementById("cameraToggleBtn");
  const cameraInput = document.getElementById("cameraInput");
  const snapshotPreview = document.getElementById("snapshotPreview");
  const snapshotThumb = document.getElementById("snapshotThumb");
  const clearSnapshotBtn = document.getElementById("clearSnapshotBtn");
  const textForm = document.getElementById("textForm");
  const textInput = document.getElementById("textInput");
  const chatLog = document.getElementById("chatLog");
  const artifactsList = document.getElementById("artifactsList");
  const previewModal = document.getElementById("previewModal");
  const previewTitle = document.getElementById("previewTitle");
  const previewFrame = document.getElementById("previewFrame");
  const previewCode = document.getElementById("previewCode");
  const previewCopyBtn = document.getElementById("previewCopyBtn");
  const previewDownloadBtn = document.getElementById("previewDownloadBtn");
  const previewOpenPcBtn = document.getElementById("previewOpenPcBtn");
  const settingsModal = document.getElementById("settingsModal");
  const serverUrlInput = document.getElementById("serverUrlInput");
  const apiKeyInput = document.getElementById("apiKeyInput");
  const voiceSelect = document.getElementById("voiceSelect");
  const autoplayToggle = document.getElementById("autoplayToggle");
  const chimesToggle = document.getElementById("chimesToggle");
  const saveSettingsBtn = document.getElementById("saveSettingsBtn");
  const hubModal = document.getElementById("hubModal");
  const noteForm = document.getElementById("noteForm");
  const noteTitleInput = document.getElementById("noteTitleInput");
  const noteContentInput = document.getElementById("noteContentInput");
  const notesList = document.getElementById("notesList");
  const reminderForm = document.getElementById("reminderForm");
  const reminderTextInput = document.getElementById("reminderTextInput");
  const reminderMinsInput = document.getElementById("reminderMinsInput");
  const remindersList = document.getElementById("remindersList");
  const factsList = document.getElementById("factsList");
  const toastEl = document.getElementById("toast");

  // State
  let serverUrl = (localStorage.getItem(STORAGE_KEYS.serverUrl) || window.location.origin).replace(/\/+$/, "");
  let apiKey = localStorage.getItem(STORAGE_KEYS.apiKey) || "";
  let autoplay = localStorage.getItem(STORAGE_KEYS.autoplay) !== "false";
  let chimesEnabled = localStorage.getItem(STORAGE_KEYS.chimes) !== "false";
  let voiceOverride = localStorage.getItem(STORAGE_KEYS.voice) || "";
  let micMode = localStorage.getItem(STORAGE_KEYS.micMode) || "hold";
  let deviceTarget = localStorage.getItem(STORAGE_KEYS.target) || "auto";
  let lastAlertId = Number(localStorage.getItem(STORAGE_KEYS.lastAlertId) || "0");

  let mediaRecorder = null;
  let activeStream = null;
  let audioChunks = [];
  let recordStartedAt = 0;
  let isRecording = false;
  let isBusy = false;
  let spaceHeld = false;
  let currentAudio = null;
  let latestAudioB64 = null;
  let latestAudioMime = "audio/mpeg";
  let latestReplyRaw = "";
  let pendingConfirmation = null;
  let agentOnline = false;
  let toastTimer = null;

  // Snapshot state
  let attachedImageFile = null;
  let attachedImageUrl = null;

  // Preview modal active artifact
  let activeArtifact = null;

  // Web Audio visualizers
  let audioCtx = null;
  let analyser = null;
  let analyserData = null;
  let phase = 0;

  function ensureAudioCtx() {
    if (!audioCtx && (window.AudioContext || window.webkitAudioContext)) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return audioCtx;
  }

  function playChime(kind = "start") {
    if (!chimesEnabled) return;
    const ctx = ensureAudioCtx();
    if (!ctx) return;
    try {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);
      const t = ctx.currentTime;
      if (kind === "start") {
        osc.frequency.setValueAtTime(520, t);
        osc.frequency.exponentialRampToValueAtTime(920, t + 0.08);
        gain.gain.setValueAtTime(0.055, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.12);
      } else if (kind === "stop") {
        osc.frequency.setValueAtTime(720, t);
        osc.frequency.exponentialRampToValueAtTime(380, t + 0.09);
        gain.gain.setValueAtTime(0.05, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.12);
      } else {
        osc.frequency.setValueAtTime(660, t);
        osc.frequency.setValueAtTime(1040, t + 0.09);
        gain.gain.setValueAtTime(0.055, t);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.25);
      }
      osc.start(t);
      osc.stop(t + 0.26);
    } catch {
      // Ignore blocked audio
    }
  }

  // Dual reactive canvases: Reactor radial bars + horizontal bar meter
  const rCtx = reactorCanvas.getContext("2d");
  const wCtx = waveCanvas.getContext("2d");

  function renderVisuals() {
    const state = body.dataset.state || "idle";
    phase += state === "thinking" ? 0.1 : state === "speaking" ? 0.07 : 0.025;

    let energy = 0.08;
    const freq = new Uint8Array(32);
    if ((state === "listening" || state === "speaking") && analyser && analyserData) {
      analyser.getByteFrequencyData(analyserData);
      let sum = 0;
      for (let i = 0; i < 32; i++) {
        const v = analyserData[i % analyserData.length] || 0;
        freq[i] = v;
        sum += v;
      }
      energy = Math.min(1, sum / (32 * 120));
    } else if (state === "speaking") {
      for (let i = 0; i < 32; i++) {
        freq[i] = Math.round((0.35 + Math.abs(Math.sin(phase * 2.2 + i * 0.55)) * 0.65) * 210);
      }
      energy = 0.55;
    } else if (state === "thinking") {
      for (let i = 0; i < 32; i++) {
        freq[i] = Math.round((0.25 + Math.sin(phase * 1.8 - i * 0.4) * 0.25 + 0.25) * 140);
      }
      energy = 0.32;
    } else {
      for (let i = 0; i < 32; i++) {
        freq[i] = Math.round((0.12 + Math.sin(phase + i * 0.35) * 0.06) * 100);
      }
      energy = 0.1;
    }

    const rgb =
      state === "listening"
        ? "248, 113, 113"
        : state === "thinking"
        ? "251, 191, 36"
        : state === "speaking"
        ? "52, 211, 153"
        : "34, 211, 238";

    // Radial bars around orb
    const rw = reactorCanvas.width;
    const rh = reactorCanvas.height;
    const cx = rw / 2;
    const cy = rh / 2;
    rCtx.clearRect(0, 0, rw, rh);

    for (let i = 0; i < 32; i++) {
      const a = (i / 32) * Math.PI * 2 + phase * 0.18;
      const amp = (freq[i] / 255) * (state === "idle" ? 8 : 26);
      const r1 = 82;
      const r2 = r1 + 4 + amp;
      rCtx.beginPath();
      rCtx.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
      rCtx.lineTo(cx + Math.cos(a) * r2, cy + Math.sin(a) * r2);
      rCtx.strokeStyle = `rgba(${rgb}, ${state === "idle" ? 0.3 : 0.85})`;
      rCtx.lineWidth = 3;
      rCtx.lineCap = "round";
      rCtx.stroke();
    }

    // Horizontal live audio waveform bars
    const ww = waveCanvas.width;
    const wh = waveCanvas.height;
    wCtx.clearRect(0, 0, ww, wh);
    const barCount = 32;
    const gap = ww / barCount;
    for (let i = 0; i < barCount; i++) {
      const norm = Math.max(0.08, freq[i] / 255);
      const bh = norm * (wh - 6) * (0.65 + energy * 0.4);
      const x = i * gap + gap * 0.25;
      const y = (wh - bh) / 2;
      wCtx.fillStyle = `rgba(${rgb}, ${0.28 + norm * 0.7})`;
      wCtx.beginPath();
      wCtx.roundRect(x, y, gap * 0.5, bh, 3);
      wCtx.fill();
    }

    requestAnimationFrame(renderVisuals);
  }
  requestAnimationFrame(renderVisuals);

  // ---------------------------------------------------------------------------
  // UI Helpers
  // ---------------------------------------------------------------------------

  function setState(state, label, hint) {
    body.dataset.state = state;
    stateText.textContent = label || state.toUpperCase();
    if (hint !== undefined) stateHint.textContent = hint;
  }

  function showToast(message, isError = false) {
    toastEl.textContent = message;
    toastEl.style.borderColor = isError ? "rgba(248, 113, 113, 0.55)" : "rgba(56, 189, 248, 0.35)";
    toastEl.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.add("hidden"), 3400);
  }

  function formatTime(ts) {
    const d = ts ? new Date(ts * 1000) : new Date();
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  function authHeaders(extra = {}) {
    return { Authorization: `Bearer ${apiKey}`, ...extra };
  }

  function requireConfig() {
    if (!apiKey) {
      settingsModal.classList.remove("hidden");
      showToast("Paste your JARVIS_API_KEY in Settings.", true);
      return false;
    }
    return true;
  }

  function syncTargetButtons() {
    document.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.target === deviceTarget);
    });
  }

  function updateModeLabel() {
    modeToggleBtn.textContent = micMode === "hold" ? "Hold" : "Tap";
    stateHint.textContent =
      micMode === "hold" ? "Hold orb or Space to speak" : "Tap orb to start / stop";
  }

  function updatePendingBanner(pending) {
    pendingConfirmation = pending || null;
    if (pendingConfirmation && pendingConfirmation.summary) {
      confirmSummary.textContent = pendingConfirmation.summary;
      confirmBanner.classList.remove("hidden");
    } else {
      confirmBanner.classList.add("hidden");
    }
  }

  function clearSnapshot() {
    attachedImageFile = null;
    if (attachedImageUrl) {
      URL.revokeObjectURL(attachedImageUrl);
      attachedImageUrl = null;
    }
    cameraInput.value = "";
    snapshotPreview.classList.add("hidden");
    cameraToggleBtn.classList.remove("active");
  }

  function stopAudioPlayback() {
    if (currentAudio) {
      currentAudio.pause();
      currentAudio = null;
    }
    if (!isRecording) {
      analyser = null;
      analyserData = null;
    }
  }

  function connectAudioElementToAnalyser(audioEl) {
    try {
      const ctx = ensureAudioCtx();
      if (!ctx) return;
      const src = ctx.createMediaElementSource(audioEl);
      const a = ctx.createAnalyser();
      a.fftSize = 64;
      analyser = a;
      analyserData = new Uint8Array(a.frequencyBinCount);
      src.connect(a);
      a.connect(ctx.destination);
    } catch {
      // Fallback visualizer runs cleanly if Web Audio refuses element capture
    }
  }

  async function playAudioBase64(b64, mime = "audio/mpeg") {
    if (!b64) return;
    stopAudioPlayback();
    try {
      const byteStr = atob(b64);
      const bytes = new Uint8Array(byteStr.length);
      for (let i = 0; i < byteStr.length; i++) bytes[i] = byteStr.charCodeAt(i);
      const blob = new Blob([bytes], { type: mime });
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      currentAudio = audio;
      connectAudioElementToAnalyser(audio);
      setState("speaking", "SPEAKING", "Playing voice reply...");
      const done = () => {
        URL.revokeObjectURL(url);
        if (currentAudio === audio) currentAudio = null;
        if (!isRecording && !isBusy) setState("idle", "SYSTEM READY", undefined);
        updateModeLabel();
      };
      audio.onended = done;
      audio.onerror = done;
      await audio.play();
    } catch {
      if (!isRecording && !isBusy) setState("idle", "READY", "Tap Replay to hear response");
    }
  }

  async function replayText(text) {
    if (!requireConfig() || !text) return;
    try {
      const qs = new URLSearchParams({ text });
      if (voiceOverride) qs.set("voice_override", voiceOverride);
      const res = await fetch(`${serverUrl}/api/tts?${qs.toString()}`, { headers: authHeaders() });
      if (!res.ok) throw new Error("TTS failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      stopAudioPlayback();
      const audio = new Audio(url);
      currentAudio = audio;
      connectAudioElementToAnalyser(audio);
      setState("speaking", "SPEAKING", "Replaying audio...");
      audio.onended = () => {
        URL.revokeObjectURL(url);
        if (currentAudio === audio) currentAudio = null;
        setState("idle", "SYSTEM READY");
        updateModeLabel();
      };
      await audio.play();
    } catch {
      showToast("Couldn't synthesize reply audio.", true);
      setState("idle", "SYSTEM READY");
    }
  }

  // ---------------------------------------------------------------------------
  // Response Stage + Transcript Drawer Rendering
  // ---------------------------------------------------------------------------

  function renderLatestResponse({
    transcript = "",
    reply = "",
    actions = [],
    artifacts = [],
    model = "",
    latency_ms = 0,
    audio_base64 = null,
    audio_mime = "audio/mpeg",
  }) {
    if (transcript) {
      latestUserLine.textContent = `“${transcript}”`;
      latestUserLine.classList.remove("hidden");
    }
    latestReplyText.textContent = reply || "Done.";
    latestReplyRaw = reply || "";
    latestAudioB64 = audio_base64;
    latestAudioMime = audio_mime;
    replayLatestBtn.classList.toggle("hidden", !reply);

    latestActions.innerHTML = "";
    for (const act of actions) {
      const chip = document.createElement("span");
      const ok = act?.result?.ok !== false;
      chip.className = `action-chip${ok ? "" : " fail"}`;
      chip.textContent = act?.result?.message || act?.tool || "action";
      latestActions.appendChild(chip);
    }

    const metaParts = [formatTime(null)];
    if (latency_ms > 0) metaParts.push(`${(latency_ms / 1000).toFixed(1)}s`);
    if (model) metaParts.push(model.replace("models/", ""));
    latestMeta.textContent = metaParts.join(" · ");

    if (Array.isArray(artifacts) && artifacts.length > 0) {
      const latest = artifacts[artifacts.length - 1];
      renderLatestArtifactStrip(latest);
      loadArtifacts();
    }
  }

  function renderLatestArtifactStrip(art) {
    latestArtifactStrip.innerHTML = "";
    const info = document.createElement("div");
    info.className = "artifact-strip-info";
    const strong = document.createElement("strong");
    strong.textContent = `Created ${art.path}`;
    const span = document.createElement("span");
    span.textContent = `${art.ext.toUpperCase().replace(".", "")} · ${formatBytes(art.size)}`;
    info.append(strong, span);

    const btns = document.createElement("div");
    btns.className = "artifact-strip-btns";

    const previewBtn = document.createElement("button");
    previewBtn.type = "button";
    previewBtn.className = "mini-btn";
    previewBtn.textContent = art.previewable ? "Preview" : "View";
    previewBtn.onclick = () => openArtifactPreview(art.path);

    const dlBtn = document.createElement("button");
    dlBtn.type = "button";
    dlBtn.className = "mini-btn";
    dlBtn.textContent = "Download";
    dlBtn.onclick = () => downloadArtifact(art.path);

    btns.append(previewBtn, dlBtn);
    latestArtifactStrip.append(info, btns);
    latestArtifactStrip.classList.remove("hidden");
  }

  function appendChatBubble(msg) {
    const emptyHint = chatLog.querySelector(".hint");
    if (emptyHint) emptyHint.remove();

    const bubble = document.createElement("div");
    bubble.className = `chat-bubble ${msg.role === "user" ? "user" : "assistant"}`;
    const bodyEl = document.createElement("div");
    bodyEl.textContent = msg.text;
    bubble.appendChild(bodyEl);

    const meta = document.createElement("div");
    meta.className = "chat-bubble-meta";
    const span = document.createElement("span");
    span.textContent = `${msg.role === "user" ? "You" : "JARVIS"} · ${formatTime(msg.created_at)}`;
    meta.appendChild(span);

    if (msg.role === "assistant" && msg.text) {
      const play = document.createElement("button");
      play.type = "button";
      play.className = "mini-btn";
      play.textContent = "Play";
      play.onclick = () => replayText(msg.text);
      meta.appendChild(play);
    }

    bubble.appendChild(meta);
    chatLog.appendChild(bubble);
    chatLog.scrollTop = chatLog.scrollHeight;
  }

  // ---------------------------------------------------------------------------
  // API Calls
  // ---------------------------------------------------------------------------

  async function pollStatus() {
    if (!apiKey) return;
    try {
      const res = await fetch(`${serverUrl}/api/agent/status?since_alert_id=${lastAlertId}`, {
        headers: authHeaders(),
      });
      if (res.status === 401) {
        agentPill.className = "pill pill-offline";
        agentPillText.textContent = "Auth Error";
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      const wasOnline = agentOnline;
      agentOnline = Boolean(data.connected);
      if (agentOnline) {
        agentPill.className = "pill pill-online";
        agentPillText.textContent = `${data.agent?.hostname || "Laptop"} Online`;
        if (!wasOnline) refreshTelemetry();
      } else {
        agentPill.className = "pill pill-offline";
        agentPillText.textContent = "Laptop Offline";
        telInline.classList.add("hidden");
      }

      updatePendingBanner(data.pending_confirmation);

      if (typeof data.artifact_count === "number" && data.artifact_count > 0) {
        artifactBadge.textContent = String(data.artifact_count);
        artifactBadge.classList.remove("hidden");
      } else {
        artifactBadge.classList.add("hidden");
      }

      if (Array.isArray(data.alerts) && data.alerts.length > 0) {
        for (const alert of data.alerts) {
          lastAlertId = Math.max(lastAlertId, alert.id);
          localStorage.setItem(STORAGE_KEYS.lastAlertId, String(lastAlertId));
          playChime("alert");
          showToast(`Reminder: ${alert.text}`);
          appendChatBubble({ role: "assistant", text: `Reminder: ${alert.text}` });
          if ("Notification" in window && Notification.permission === "granted") {
            new Notification("JARVIS Reminder", { body: alert.text });
          }
        }
      }
    } catch {
      agentOnline = false;
      agentPill.className = "pill pill-offline";
      agentPillText.textContent = "Reconnecting...";
    }
  }

  async function refreshTelemetry() {
    if (!apiKey || !agentOnline) return;
    try {
      const res = await fetch(`${serverUrl}/api/pc/telemetry`, { headers: authHeaders() });
      if (!res.ok) return;
      const json = await res.json();
      if (!json.ok || !json.data) return;
      const d = json.data;
      const bat = d.battery ? `BAT ${d.battery.percent}%${d.battery.plugged ? "⚡" : ""}` : "AC";
      telInline.textContent = `CPU ${Math.round(d.cpu_percent)}% · RAM ${Math.round(d.ram_percent)}% · ${bat}`;
      telInline.classList.remove("hidden");
    } catch {
      // Quiet
    }
  }

  async function loadHistory() {
    if (!apiKey) return;
    try {
      const res = await fetch(`${serverUrl}/api/history?limit=30`, { headers: authHeaders() });
      if (!res.ok) return;
      const data = await res.json();
      const messages = data.messages || [];
      if (!messages.length) return;
      chatLog.innerHTML = "";
      for (const m of messages) appendChatBubble(m);
      const lastAssist = [...messages].reverse().find((m) => m.role === "assistant");
      const lastUser = [...messages].reverse().find((m) => m.role === "user");
      if (lastAssist) {
        renderLatestResponse({
          transcript: lastUser?.text || "",
          reply: lastAssist.text,
          actions: lastAssist.actions || [],
        });
      }
    } catch {
      // Quiet
    }
  }

  async function handleAssistantPayload(data) {
    renderLatestResponse(data);
    if (data.transcript) appendChatBubble({ role: "user", text: data.transcript });
    appendChatBubble({ role: "assistant", text: data.reply || "Done." });

    if (typeof data.agent_online === "boolean") {
      agentOnline = data.agent_online;
      agentPill.className = `pill ${agentOnline ? "pill-online" : "pill-offline"}`;
      agentPillText.textContent = agentOnline ? "Laptop Online" : "Laptop Offline";
    }
    updatePendingBanner(data.pending_confirmation || null);

    if (autoplay && data.audio_base64) {
      await playAudioBase64(data.audio_base64, data.audio_mime || "audio/mpeg");
    } else {
      setState("idle", "SYSTEM READY");
      updateModeLabel();
    }
  }

  async function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || "");
        const idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  async function uploadVoiceBlob(blob) {
    isBusy = true;
    setState("thinking", "PROCESSING", "Analyzing audio command...");
    try {
      const rawMime = (blob.type || "audio/webm").toLowerCase();
      const baseMime = rawMime.split(";")[0].trim();
      const ext = baseMime.includes("mp4")
        ? "m4a"
        : baseMime.includes("ogg")
        ? "ogg"
        : baseMime.includes("wav")
        ? "wav"
        : "webm";

      console.info(`[JARVIS Voice] Uploading mimeType=${rawMime} normalized=${baseMime} byteLength=${blob.size} ext=.${ext}`);

      const form = new FormData();
      form.append("audio", blob, `voice.${ext}`);
      form.append("source", "hud_pwa");
      form.append("include_audio", "true");
      form.append("device_target", deviceTarget);
      if (voiceOverride) form.append("voice_override", voiceOverride);
      if (attachedImageFile) {
        form.append("image", attachedImageFile, attachedImageFile.name || "snapshot.jpg");
      }

      const res = await fetch(`${serverUrl}/api/voice`, {
        method: "POST",
        headers: authHeaders(),
        body: form,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Voice request failed (${res.status})`);
      }
      clearSnapshot();
      await handleAssistantPayload(data);
    } catch (err) {
      showToast(err.message || "Voice request failed.", true);
      setState("idle", "SYSTEM READY");
      updateModeLabel();
    } finally {
      isBusy = false;
    }
  }

  async function sendTextCommand(text) {
    if (!requireConfig()) return;
    const clean = text.trim();
    if ((!clean && !attachedImageFile) || isBusy) return;

    isBusy = true;
    setState("thinking", "THINKING", "Reasoning & running tools...");
    try {
      const bodyObj = {
        text: clean || "Analyze this attached image concisely.",
        source: "hud_pwa",
        include_audio: true,
        device_target: deviceTarget,
        voice_override: voiceOverride || null,
      };
      if (attachedImageFile) {
        bodyObj.image_base64 = await fileToBase64(attachedImageFile);
        bodyObj.image_mime = attachedImageFile.type || "image/jpeg";
      }

      const res = await fetch(`${serverUrl}/api/text`, {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(bodyObj),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Request failed (${res.status})`);
      }
      clearSnapshot();
      await handleAssistantPayload(data);
    } catch (err) {
      showToast(err.message || "Request failed.", true);
      setState("idle", "SYSTEM READY");
      updateModeLabel();
    } finally {
      isBusy = false;
    }
  }

  async function sendQuickAction(action, appTarget = null) {
    if (!requireConfig()) return;
    try {
      const params = appTarget ? { target: appTarget } : {};
      const res = await fetch(`${serverUrl}/api/pc/quick`, {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ action, params }),
      });
      const data = await res.json().catch(() => ({}));
      if (data.requires_confirmation && data.pending_confirmation) {
        updatePendingBanner(data.pending_confirmation);
        showToast("Tap Confirm to execute.");
        return;
      }
      showToast(data.message || (data.ok ? "Executed." : "Failed."), !data.ok);
    } catch {
      showToast("Couldn't reach laptop.", true);
    }
  }

  async function sendConfirmation(decision) {
    if (!requireConfig() || !pendingConfirmation) return;
    isBusy = true;
    setState("thinking", decision === "confirm" ? "EXECUTING" : "CANCELLING");
    try {
      const res = await fetch(`${serverUrl}/api/confirm`, {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          action_id: pendingConfirmation.id,
          decision,
          include_audio: true,
          voice_override: voiceOverride || null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Confirmation failed");
      await handleAssistantPayload(data);
    } catch (err) {
      showToast(err.message, true);
      setState("idle", "SYSTEM READY");
    } finally {
      isBusy = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Artifacts Panel (Copy / Download / Preview / Open on PC / Delete)
  // ---------------------------------------------------------------------------

  async function loadArtifacts() {
    if (!apiKey) return;
    try {
      const res = await fetch(`${serverUrl}/api/artifacts`, { headers: authHeaders() });
      if (!res.ok) return;
      const data = await res.json();
      const items = data.artifacts || [];

      if (items.length > 0) {
        artifactBadge.textContent = String(items.length);
        artifactBadge.classList.remove("hidden");
      } else {
        artifactBadge.classList.add("hidden");
      }

      artifactsList.innerHTML = "";
      if (!items.length) {
        artifactsList.innerHTML = '<p class="hint">No files generated yet. Try: "Build a landing page as index.html".</p>';
        return;
      }

      for (const art of items) {
        const card = document.createElement("div");
        card.className = "item-card";
        const info = document.createElement("div");
        const h3 = document.createElement("h3");
        h3.textContent = art.path;
        const p = document.createElement("p");
        p.textContent = `${art.ext.toUpperCase().replace(".", "")} · ${formatBytes(art.size)} · ${formatTime(art.modified_at)}`;
        info.append(h3, p);

        const btns = document.createElement("div");
        btns.className = "item-btns";

        const viewBtn = document.createElement("button");
        viewBtn.type = "button";
        viewBtn.textContent = art.previewable ? "Preview" : "Code";
        viewBtn.onclick = () => openArtifactPreview(art.path);

        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.textContent = "Copy";
        copyBtn.onclick = () => copyArtifact(art.path);

        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.textContent = "DL";
        dlBtn.onclick = () => downloadArtifact(art.path);

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.textContent = "Del";
        delBtn.onclick = async () => {
          await fetch(`${serverUrl}/api/artifacts/${encodeURIComponent(art.path)}`, {
            method: "DELETE",
            headers: authHeaders(),
          });
          loadArtifacts();
        };

        btns.append(viewBtn, copyBtn, dlBtn, delBtn);
        card.append(info, btns);
        artifactsList.appendChild(card);
      }
    } catch {
      // Quiet
    }
  }

  async function fetchArtifactDetail(relPath) {
    const res = await fetch(`${serverUrl}/api/artifacts/${encodeURIComponent(relPath)}`, {
      headers: authHeaders(),
    });
    if (!res.ok) throw new Error("Failed loading artifact");
    return res.json();
  }

  async function openArtifactPreview(relPath) {
    try {
      const detail = await fetchArtifactDetail(relPath);
      activeArtifact = detail;
      previewTitle.textContent = detail.path;
      previewFrame.classList.add("hidden");
      previewCode.classList.add("hidden");

      if (detail.ext === ".html" || detail.ext === ".htm" || detail.ext === ".svg") {
        const previewUrl = `${serverUrl}/api/artifacts/${encodeURIComponent(detail.path)}/preview?token=${encodeURIComponent(apiKey)}`;
        previewFrame.src = previewUrl;
        previewFrame.classList.remove("hidden");
      } else {
        previewCode.textContent = detail.content;
        previewCode.classList.remove("hidden");
      }
      previewModal.classList.remove("hidden");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function copyArtifact(relPath) {
    try {
      const detail = activeArtifact?.path === relPath ? activeArtifact : await fetchArtifactDetail(relPath);
      await navigator.clipboard.writeText(detail.content);
      showToast(`Copied ${detail.name}`);
    } catch {
      showToast("Copy failed.", true);
    }
  }

  async function downloadArtifact(relPath) {
    try {
      const detail = activeArtifact?.path === relPath ? activeArtifact : await fetchArtifactDetail(relPath);
      const blob = new Blob([detail.content], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = detail.name;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      showToast("Download failed.", true);
    }
  }

  previewCopyBtn.onclick = () => activeArtifact && copyArtifact(activeArtifact.path);
  previewDownloadBtn.onclick = () => activeArtifact && downloadArtifact(activeArtifact.path);
  previewOpenPcBtn.onclick = async () => {
    if (!activeArtifact) return;
    const res = await fetch(`${serverUrl}/api/artifacts/${encodeURIComponent(activeArtifact.path)}/open`, {
      method: "POST",
      headers: authHeaders(),
    });
    const data = await res.json().catch(() => ({}));
    showToast(data.message || (data.ok ? "Opened on laptop." : "Laptop offline."), !data.ok);
  };

  // ---------------------------------------------------------------------------
  // Memory Hub (Notes / Reminders / Facts)
  // ---------------------------------------------------------------------------

  async function loadNotes() {
    if (!apiKey) return;
    const res = await fetch(`${serverUrl}/api/notes?include_done=true`, { headers: authHeaders() });
    if (!res.ok) return;
    const data = await res.json();
    notesList.innerHTML = "";
    const notes = data.notes || [];
    if (!notes.length) {
      notesList.innerHTML = '<p class="hint">No notes saved yet.</p>';
      return;
    }
    for (const note of notes) {
      const card = document.createElement("div");
      card.className = `item-card${note.done ? " done" : ""}`;
      const info = document.createElement("div");
      const h3 = document.createElement("h3");
      h3.textContent = note.title;
      const p = document.createElement("p");
      p.textContent = note.content;
      info.append(h3, p);
      const btns = document.createElement("div");
      btns.className = "item-btns";
      const doneBtn = document.createElement("button");
      doneBtn.type = "button";
      doneBtn.textContent = note.done ? "Undo" : "Done";
      doneBtn.onclick = async () => {
        await fetch(`${serverUrl}/api/notes/${note.id}`, {
          method: "PATCH",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({ done: !note.done }),
        });
        loadNotes();
      };
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.textContent = "Del";
      delBtn.onclick = async () => {
        await fetch(`${serverUrl}/api/notes/${note.id}`, { method: "DELETE", headers: authHeaders() });
        loadNotes();
      };
      btns.append(doneBtn, delBtn);
      card.append(info, btns);
      notesList.appendChild(card);
    }
  }

  async function loadReminders() {
    if (!apiKey) return;
    const res = await fetch(`${serverUrl}/api/reminders`, { headers: authHeaders() });
    if (!res.ok) return;
    const data = await res.json();
    remindersList.innerHTML = "";
    const rems = data.reminders || [];
    if (!rems.length) {
      remindersList.innerHTML = '<p class="hint">No active reminders.</p>';
      return;
    }
    for (const rem of rems) {
      const card = document.createElement("div");
      card.className = "item-card";
      const info = document.createElement("div");
      const h3 = document.createElement("h3");
      h3.textContent = rem.text;
      const p = document.createElement("p");
      p.textContent = `Due ${formatTime(rem.due_at)}`;
      info.append(h3, p);
      const btns = document.createElement("div");
      btns.className = "item-btns";
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.textContent = "Del";
      delBtn.onclick = async () => {
        await fetch(`${serverUrl}/api/reminders/${rem.id}`, { method: "DELETE", headers: authHeaders() });
        loadReminders();
      };
      btns.append(delBtn);
      card.append(info, btns);
      remindersList.appendChild(card);
    }
  }

  async function loadFacts() {
    if (!apiKey) return;
    const res = await fetch(`${serverUrl}/api/facts`, { headers: authHeaders() });
    if (!res.ok) return;
    const data = await res.json();
    factsList.innerHTML = "";
    const facts = data.facts || [];
    if (!facts.length) {
      factsList.innerHTML = '<p class="hint">No remembered facts yet.</p>';
      return;
    }
    for (const f of facts) {
      const card = document.createElement("div");
      card.className = "item-card";
      const info = document.createElement("div");
      const h3 = document.createElement("h3");
      h3.textContent = f.key.replace(/_/g, " ");
      const p = document.createElement("p");
      p.textContent = f.value;
      info.append(h3, p);
      const btns = document.createElement("div");
      btns.className = "item-btns";
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.textContent = "Forget";
      delBtn.onclick = async () => {
        await fetch(`${serverUrl}/api/facts/${encodeURIComponent(f.key)}`, {
          method: "DELETE",
          headers: authHeaders(),
        });
        loadFacts();
      };
      btns.append(delBtn);
      card.append(info, btns);
      factsList.appendChild(card);
    }
  }

  // ---------------------------------------------------------------------------
  // Hardened MediaRecorder Voice Pipeline
  // ---------------------------------------------------------------------------

  function pickAudioMimeType() {
    const candidates = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/mp4",
      "audio/ogg;codecs=opus",
      "audio/ogg",
    ];
    if (typeof MediaRecorder === "undefined") return "";
    for (const mime of candidates) {
      if (MediaRecorder.isTypeSupported(mime)) return mime;
    }
    return "";
  }

  async function startRecording() {
    if (!requireConfig() || isRecording || isBusy) return;
    stopAudioPlayback();

    if (!navigator.mediaDevices?.getUserMedia) {
      showToast("Microphone requires HTTPS or localhost.", true);
      return;
    }

    try {
      activeStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });

      const ctx = ensureAudioCtx();
      if (ctx) {
        const src = ctx.createMediaStreamSource(activeStream);
        analyser = ctx.createAnalyser();
        analyser.fftSize = 64;
        analyserData = new Uint8Array(analyser.frequencyBinCount);
        src.connect(analyser);
      }

      const preferredMime = pickAudioMimeType();
      mediaRecorder = preferredMime
        ? new MediaRecorder(activeStream, { mimeType: preferredMime })
        : new MediaRecorder(activeStream);
      audioChunks = [];
      recordStartedAt = Date.now();
      isRecording = true;

      mediaRecorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) audioChunks.push(ev.data);
      };

      mediaRecorder.onstop = () => {
        const elapsed = Date.now() - recordStartedAt;
        const mime = mediaRecorder?.mimeType || preferredMime || "audio/webm";
        const blob = new Blob(audioChunks, { type: mime });
        audioChunks = [];

        if (activeStream) {
          activeStream.getTracks().forEach((t) => t.stop());
          activeStream = null;
        }
        analyser = null;
        analyserData = null;
        isRecording = false;

        console.info(`[JARVIS Voice] Recorded mimeType=${mime} durationMs=${elapsed} byteLength=${blob.size}`);

        if (elapsed < MIN_RECORD_MS || blob.size < MIN_AUDIO_BYTES) {
          showToast("Recording too short — hold the orb and speak clearly.", true);
          setState("idle", "SYSTEM READY");
          updateModeLabel();
          return;
        }
        uploadVoiceBlob(blob);
      };

      // Omit tiny timeslice so browsers emit a complete, valid container header + frames
      mediaRecorder.start();
      playChime("start");
      if (navigator.vibrate) navigator.vibrate(20);
      setState(
        "listening",
        "LISTENING",
        micMode === "hold" ? "Release to send" : "Tap again to send"
      );
    } catch {
      isRecording = false;
      showToast("Microphone permission denied.", true);
      setState("idle", "SYSTEM READY");
    }
  }

  function stopRecording() {
    if (!isRecording || !mediaRecorder) return;
    try {
      if (mediaRecorder.state !== "inactive") mediaRecorder.stop();
      playChime("stop");
      if (navigator.vibrate) navigator.vibrate(14);
    } catch {
      isRecording = false;
      setState("idle", "SYSTEM READY");
    }
  }

  // Pointer events (touch on HyperOS + mouse on desktop)
  pttBtn.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    if (micMode === "toggle") {
      if (isRecording) stopRecording();
      else startRecording();
      return;
    }
    pttBtn.setPointerCapture?.(e.pointerId);
    startRecording();
  });
  const endHold = () => {
    if (micMode === "hold" && isRecording) stopRecording();
  };
  pttBtn.addEventListener("pointerup", endHold);
  pttBtn.addEventListener("pointercancel", endHold);
  pttBtn.addEventListener("contextmenu", (e) => e.preventDefault());

  // Desktop Spacebar hold-to-talk shortcut (disabled inside inputs/textareas)
  window.addEventListener("keydown", (e) => {
    if (e.code !== "Space" || e.repeat || spaceHeld) return;
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (!settingsModal.classList.contains("hidden") || !hubModal.classList.contains("hidden")) return;
    e.preventDefault();
    spaceHeld = true;
    startRecording();
  });
  window.addEventListener("keyup", (e) => {
    if (e.code !== "Space" || !spaceHeld) return;
    spaceHeld = false;
    if (isRecording) stopRecording();
  });

  // UI Event Bindings
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      deviceTarget = btn.dataset.target;
      localStorage.setItem(STORAGE_KEYS.target, deviceTarget);
      syncTargetButtons();
      showToast(`Target: ${deviceTarget.toUpperCase()}`);
    });
  });

  modeToggleBtn.addEventListener("click", () => {
    micMode = micMode === "hold" ? "toggle" : "hold";
    localStorage.setItem(STORAGE_KEYS.micMode, micMode);
    updateModeLabel();
  });

  cameraToggleBtn.addEventListener("click", () => cameraInput.click());
  cameraInput.addEventListener("change", () => {
    const file = cameraInput.files?.[0];
    if (!file) return;
    clearSnapshot();
    attachedImageFile = file;
    attachedImageUrl = URL.createObjectURL(file);
    snapshotThumb.src = attachedImageUrl;
    snapshotPreview.classList.remove("hidden");
    cameraToggleBtn.classList.add("active");
    showToast("Snapshot attached — speak or ask about it.");
  });
  clearSnapshotBtn.addEventListener("click", clearSnapshot);

  textForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = textInput.value;
    textInput.value = "";
    sendTextCommand(val);
  });

  replayLatestBtn.addEventListener("click", () => {
    if (latestAudioB64) playAudioBase64(latestAudioB64, latestAudioMime);
    else if (latestReplyRaw) replayText(latestReplyRaw);
  });

  document.addEventListener("click", (e) => {
    const promptEl = e.target.closest("[data-prompt]");
    if (promptEl) {
      sendTextCommand(promptEl.dataset.prompt);
      return;
    }
    const quickEl = e.target.closest("[data-quick]");
    if (quickEl) {
      sendQuickAction(quickEl.dataset.quick, quickEl.dataset.app || null);
      return;
    }
    const closeEl = e.target.closest("[data-close]");
    if (closeEl) {
      const target = document.getElementById(closeEl.dataset.close);
      if (target) target.classList.add("hidden");
      if (closeEl.dataset.close === "previewModal") previewFrame.src = "about:blank";
    }
  });

  document.getElementById("drawerBtn").onclick = () =>
    document.getElementById("transcriptDrawer").classList.remove("hidden");
  openLatestDrawerBtn.onclick = () =>
    document.getElementById("transcriptDrawer").classList.remove("hidden");

  document.getElementById("artifactsBtn").onclick = () => {
    if (!requireConfig()) return;
    document.getElementById("artifactsDrawer").classList.remove("hidden");
    loadArtifacts();
  };
  document.getElementById("refreshArtifactsBtn").onclick = loadArtifacts;

  document.getElementById("hubBtn").onclick = () => {
    if (!requireConfig()) return;
    hubModal.classList.remove("hidden");
    loadNotes();
    loadReminders();
    loadFacts();
  };

  document.querySelectorAll(".hub-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".hub-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      const name = tab.dataset.tab;
      document.getElementById("tabNotes").classList.toggle("hidden", name !== "notes");
      document.getElementById("tabReminders").classList.toggle("hidden", name !== "reminders");
      document.getElementById("tabFacts").classList.toggle("hidden", name !== "facts");
    });
  });

  document.getElementById("settingsBtn").onclick = () => {
    serverUrlInput.value = serverUrl;
    apiKeyInput.value = apiKey;
    voiceSelect.value = voiceOverride;
    autoplayToggle.checked = autoplay;
    chimesToggle.checked = chimesEnabled;
    settingsModal.classList.remove("hidden");
  };

  saveSettingsBtn.onclick = () => {
    serverUrl = serverUrlInput.value.trim().replace(/\/+$/, "") || window.location.origin;
    apiKey = apiKeyInput.value.trim();
    voiceOverride = voiceSelect.value;
    autoplay = autoplayToggle.checked;
    chimesEnabled = chimesToggle.checked;

    localStorage.setItem(STORAGE_KEYS.serverUrl, serverUrl);
    localStorage.setItem(STORAGE_KEYS.apiKey, apiKey);
    localStorage.setItem(STORAGE_KEYS.voice, voiceOverride);
    localStorage.setItem(STORAGE_KEYS.autoplay, String(autoplay));
    localStorage.setItem(STORAGE_KEYS.chimes, String(chimesEnabled));

    if ("Notification" in window && Notification.permission === "default") {
      Notification.requestPermission().catch(() => {});
    }

    settingsModal.classList.add("hidden");
    showToast("Connected & saved.");
    pollStatus();
    loadHistory();
    loadArtifacts();
  };

  document.getElementById("clearChatBtn").onclick = async () => {
    if (!requireConfig()) return;
    await fetch(`${serverUrl}/api/history`, { method: "DELETE", headers: authHeaders() });
    chatLog.innerHTML = '<p class="hint">Conversation cleared.</p>';
    latestUserLine.classList.add("hidden");
    latestActions.innerHTML = "";
    latestReplyText.textContent = "Ready for your next command.";
    showToast("Activity log cleared.");
  };

  confirmApproveBtn.onclick = () => sendConfirmation("confirm");
  confirmCancelBtn.onclick = () => sendConfirmation("cancel");

  noteForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await fetch(`${serverUrl}/api/notes`, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        title: noteTitleInput.value.trim(),
        content: noteContentInput.value.trim(),
      }),
    });
    noteTitleInput.value = "";
    noteContentInput.value = "";
    loadNotes();
  });

  reminderForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    await fetch(`${serverUrl}/api/reminders`, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        text: reminderTextInput.value.trim(),
        minutes_from_now: Number(reminderMinsInput.value),
      }),
    });
    reminderTextInput.value = "";
    reminderMinsInput.value = "";
    loadReminders();
    showToast("Reminder scheduled.");
  });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }

  // Boot
  syncTargetButtons();
  updateModeLabel();
  setState("idle", "SYSTEM READY");
  if (apiKey) {
    pollStatus();
    loadHistory();
    loadArtifacts();
  } else {
    settingsModal.classList.remove("hidden");
  }
  setInterval(pollStatus, 8000);
  setInterval(refreshTelemetry, 25000);
})();
