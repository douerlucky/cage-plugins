"use strict";

(() => {
  const byId = id => document.getElementById(id);
  const portrait = byId("portrait");
  const animatedPortrait = createPetPortrait(portrait, byId("animation"));
  const character = byId("character");
  const sound = byId("sound");
  const cancelTouchAudio = touchAudio(character, () => !muted && visible());
  const connection = byId("connection");
  const speech = byId("speech");
  const bubble = byId("bubble");
  const bubbleAction = byId("bubble-action");
  const pageHint = byId("page-hint");
  const quotaCard = byId("quota-card");
  const mini = byId("mini-meter");
  const large = byId("large-meter");
  const quotas = byId("quotas");
  const quotaStamp = byId("quota-stamp");
  const announcer = byId("announce");

  let hostReady = false;
  let hostVisible = true;
  let status = null;
  let generation = 0;
  let pollTimer;
  let polling = false;
  let again = false;
  let mode = "idle";
  let expression = "idle";
  let bubbleTimer;
  let expiresAt = 0;
  let mouseOverBubble = false;
  let faceTimer;
  let blinkTimer;
  let tapTimer;
  let previousPoke = -1;
  let muted = false;
  let audioCtx;
  let messageNumber = 0;
  const pending = new Map();
  const number = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
  const dateTime = new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false
  });

  function visible() { return hostVisible && !document.hidden; }

  function timeText(value) {
    const ms = Date.parse(value);
    return Number.isFinite(ms) ? dateTime.format(ms) : "";
  }

  function setFace(name, ms = 0) {
    clearTimeout(faceTimer);
    expression = name;
    animatedPortrait.change(name, !visible());
    if (ms) faceTimer = setTimeout(() => setFace("idle"), ms);
  }

  function scheduleBlink() {
    clearTimeout(blinkTimer);
    if (!visible() || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    blinkTimer = setTimeout(() => {
      if (expression === "idle" && visible()) animatedPortrait.blink();
      scheduleBlink();
    }, 3400 + Math.random() * 2400);
  }

  function clearBubble() {
    clearTimeout(tapTimer);
    clearTimeout(bubbleTimer);
    if (document.activeElement === bubbleAction) character.focus({ preventScroll: true });
    bubble.hidden = true;
    mini.hidden = !availableWindows().length;
    mouseOverBubble = false;
    mode = "idle";
  }

  function scheduleClose(ms) {
    clearTimeout(bubbleTimer);
    expiresAt = Date.now() + ms;
    bubbleTimer = setTimeout(() => {
      if (!mouseOverBubble) clearBubble();
    }, ms);
  }

  bubble.addEventListener("pointerenter", event => {
    if (event.pointerType === "mouse") mouseOverBubble = true;
  });
  bubble.addEventListener("pointerleave", event => {
    if (event.pointerType !== "mouse") return;
    mouseOverBubble = false;
    if (!bubble.hidden) scheduleClose(Math.max(2000, expiresAt - Date.now()));
  });

  function setPageAction(action) {
    pageHint.textContent = "点气泡" + action;
    bubbleAction.setAttribute("aria-label", action);
  }

  function say(text, face, ms, effect = "") {
    clearTimeout(tapTimer);
    mode = "speaking";
    speech.textContent = text;
    bubble.dataset.effect = effect;
    quotaCard.hidden = true;
    quotaStamp.hidden = true;
    mini.hidden = !availableWindows().length;
    bubble.hidden = false;
    setPageAction("收起");
    announcer.textContent = text;
    if (face) setFace(face, ms);
    scheduleClose(ms);
  }

  function showQuote(face) {
    const quote = nextXiaokeQuote();
    say(quote.text, face, quote.duration, quote.effect);
  }

  function actPlayful() {
    const faces = ["happy", "shy", "dizzy"];
    previousPoke = (previousPoke + 1) % faces.length;
    showQuote(faces[previousPoke]);
  }

  function availableWindows() {
    return ["fiveHour", "sevenDay"].filter(key => {
      const quota = status?.[key];
      return Number.isFinite(quota?.remainingPercent) && quota.remainingPercent >= 0 &&
        quota.remainingPercent <= 100 && (!quota.resetsAt || Date.parse(quota.resetsAt) > Date.now());
    });
  }

  function openQuota() {
    mode = "quota";
    renderQuota(true);
    scheduleClose(8000);
  }

  function advanceBubble() {
    if (mode === "quota") showQuote();
    else clearBubble();
  }

  const labels = { fiveHour: "5 小时", sevenDay: "本周" };
  function levelClass(percent) {
    return percent <= 10 ? "critical" : percent <= 30 ? "low" : "normal";
  }
  function drawMeter(element, keys, compact) {
    element.replaceChildren();
    if (!keys.length) return;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 96 96");
    svg.setAttribute("aria-hidden", "true");
    [...keys].reverse().forEach((key, i) => {
      const radius = 43 - (compact ? 6 : 7.5) * i;
      const track = document.createElementNS(ns, "circle");
      track.setAttribute("cx", 48);
      track.setAttribute("cy", 48);
      track.setAttribute("r", radius);
      track.setAttribute("pathLength", 100);
      track.setAttribute("class", key + " track");
      svg.append(track);
      const pct = status[key].remainingPercent;
      if (pct > 0) {
        const arc = track.cloneNode();
        arc.setAttribute("class", key + " arc " + levelClass(pct));
        arc.setAttribute("stroke-dasharray", pct + " " + (100 - pct));
        svg.append(arc);
      }
    });
    const text = document.createElement("span");
    text.className = "meter-label";
    if (!compact) text.textContent = "额度";
    else {
      keys.forEach(key => {
        const value = document.createElement("b");
        value.className = key + " " + levelClass(status[key].remainingPercent);
        const label = document.createElement("small");
        label.textContent = key === "fiveHour" ? "5h" : "周";
        value.append(label, number.format(status[key].remainingPercent) + "%");
        text.append(value);
      });
    }
    element.append(svg, text);
  }

  function renderQuota(announce = false) {
    const keys = availableWindows();
    drawMeter(mini, keys, true);
    mini.hidden = mode === "quota" || !keys.length;
    if (mode !== "quota") return;
    delete bubble.dataset.effect;
    bubble.hidden = false;
    quotaCard.hidden = !keys.length;
    quotaStamp.hidden = !keys.length;
    quotas.replaceChildren();
    drawMeter(large, keys, false);
    setPageAction("听语录");
    speech.textContent = keys.length ? "额度" :
      window.parent === window ? "离线预览 · 没有桌面账号读数" : "桌面账号额度暂未返回";
    for (const key of keys) {
      const reading = status[key];
      const row = document.createElement("div");
      row.className = "quota-row " + key + " " + levelClass(reading.remainingPercent);
      const term = document.createElement("dt");
      term.textContent = labels[key];
      const amount = document.createElement("dd");
      amount.className = "quota-value";
      amount.textContent = number.format(reading.remainingPercent) + "%";
      const reset = document.createElement("dd");
      reset.className = "quota-reset";
      if (timeText(reading.resetsAt)) {
        const stamp = document.createElement("time");
        stamp.dateTime = reading.resetsAt;
        stamp.textContent = timeText(reading.resetsAt) + " 重置";
        reset.append(stamp);
      } else reset.textContent = "重置时间未知";
      row.append(term, amount, reset);
      quotas.append(row);
    }
    const stamp = timeText(status?.quotaAt);
    quotaStamp.textContent = "桌面账号" + (stamp ? " · " + stamp : "");
    if (announce) announcer.textContent = [speech.textContent, ...Array.from(quotas.children, row =>
      Array.from(row.children, cell => cell.textContent).join(" "))].join("，");
  }

  function updateSound() {
    sound.setAttribute("aria-pressed", String(!muted));
    sound.title = muted ? "声音已关闭，点击开启" : "声音已开启，点击静音";
  }

  let pressAt = 0;
  let releaseTimer;
  function pressPortrait() {
    clearTimeout(releaseTimer);
    pressAt = performance.now();
    character.classList.add("pressed");
  }
  function releasePortrait() {
    // Let even a quick tap reach the pressed pose before the return transition.
    clearTimeout(releaseTimer);
    releaseTimer = setTimeout(() => character.classList.remove("pressed"),
      Math.max(0, 75 - (performance.now() - pressAt)));
  }
  character.addEventListener("pointerdown", event => { if (event.button === 0) pressPortrait(); });
  window.addEventListener("pointerup", releasePortrait);
  window.addEventListener("pointercancel", releasePortrait);
  character.addEventListener("keydown", event => {
    if (!event.repeat && (event.key === "Enter" || event.code === "Space")) pressPortrait();
  });
  character.addEventListener("keyup", releasePortrait);
  character.addEventListener("blur", releasePortrait);

  function unlockAudio() {
    if (muted) return;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      if (!Audio) return;
      if (!audioCtx) audioCtx = new Audio();
      if (audioCtx.state !== "running") return audioCtx.resume().catch(() => {});
    } catch { /* Some clients disable audio. Visual feedback stays available. */ }
  }

  function tone(hz, endHz, start, duration, gain) {
    const osc = audioCtx.createOscillator();
    const amp = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(hz, start);
    osc.frequency.exponentialRampToValueAtTime(endHz, start + duration);
    amp.gain.setValueAtTime(0.0001, start);
    amp.gain.exponentialRampToValueAtTime(gain, start + 0.012);
    amp.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    osc.connect(amp);
    amp.connect(audioCtx.destination);
    osc.onended = () => { osc.disconnect(); amp.disconnect(); };
    osc.start(start);
    osc.stop(start + duration + 0.01);
  }

  function canSound() {
    return !muted && visible() && audioCtx?.state === "running";
  }

  function chime(kind) {
    if (!canSound()) return;
    const notes = kind === "success" ? [660, 830.61, 987.77] : [523.25, 392];
    notes.forEach((hz, i) => tone(hz, hz, audioCtx.currentTime + i * 0.104, 0.24, 0.055));
  }

  function rpc(method, params, timeout = 12000) {
    const id = ++messageNumber;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { pending.delete(id); reject(new Error("timeout")); }, timeout);
      pending.set(id, { resolve, reject, timer });
      window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
    });
  }

  window.addEventListener("message", event => {
    if (window.parent === window || event.source !== window.parent) return;
    const data = event.data;
    if (data?.jsonrpc !== "2.0") return;
    if (data.method === "ui/visibilityChanged" && typeof data.params?.visible === "boolean") {
      hostVisible = data.params.visible;
      changeVisibility();
      return;
    }
    const handler = pending.get(data.id);
    if (!handler) return;
    clearTimeout(handler.timer);
    pending.delete(data.id);
    if (data.error) handler.reject(new Error(data.error.message || "Cage request failed"));
    else handler.resolve(data.result);
  });

  async function callTool(name, args) {
    const result = await rpc("tools/call", { name, arguments: args });
    if (result?.isError) throw new Error("Cage tool failed");
    if (result?.structuredContent) return result.structuredContent;
    const text = result?.content?.find(item => item.type === "text");
    if (!text) throw new Error("Missing tool result");
    return JSON.parse(text.text);
  }

  function savePreference() {
    if (hostReady) void rpc("ui/setState", { state: { muted } }).catch(() => {});
  }

  function setConnection(text, show = true) {
    connection.textContent = text;
    connection.hidden = !show;
  }

  function queuePoll(delay = 0) {
    clearTimeout(pollTimer);
    if (!hostReady || !visible()) return;
    if (polling) { again = true; return; }
    pollTimer = setTimeout(poll, delay);
  }

  async function poll() {
    if (!visible() || !hostReady) return;
    polling = true;
    const revision = generation;
    let delay = 4000;
    try {
      const response = await callTool("xiaoke_overlay_status", {});
      if (revision !== generation || !visible()) return;
      const reading = response?.quota;
      status = ["desktop-account-live", "desktop-account-cache"].includes(reading?.source) ? reading : null;
      setConnection("桌面账号", false);
      renderQuota();
    } catch {
      if (revision !== generation || !visible()) return;
      status = null;
      setConnection("等待重连");
      renderQuota();
      delay = 6000;
    } finally {
      polling = false;
      if (again) { delay = 0; again = false; }
      queuePoll(delay);
    }
  }

  function changeVisibility() {
    // Discard responses from before the last visibility change.
    generation++;
    if (!visible()) {
      cancelTouchAudio();
      clearTimeout(tapTimer);
      clearTimeout(pollTimer);
      clearBubble();
      setFace("idle");
    } else queuePoll();
    scheduleBlink();
  }

  character.addEventListener("click", event => {
    unlockAudio();
    clearTimeout(tapTimer);
    if (event.detail > 1) return;
    if (event.detail === 0) { openQuota(); return; }
    tapTimer = setTimeout(openQuota, 275);
  });
  character.addEventListener("dblclick", () => {
    clearTimeout(tapTimer);
    unlockAudio();
    actPlayful();
  });
  bubbleAction.addEventListener("click", () => {
    clearTimeout(tapTimer);
    unlockAudio();
    advanceBubble();
  });
  bubbleAction.addEventListener("keydown", event => {
    if (event.key === "Escape") clearBubble();
  });
  character.addEventListener("keydown", event => {
    if (event.code === "Space" || event.key === " ") {
      event.preventDefault();
      if (!event.repeat) { unlockAudio(); actPlayful(); }
    }
    if (event.key === "Escape") clearBubble();
  });
  sound.addEventListener("click", () => {
    muted = !muted;
    if (muted) cancelTouchAudio();
    updateSound();
    unlockAudio();
    savePreference();
  });
  mini.addEventListener("click", openQuota);
  document.addEventListener("visibilitychange", changeVisibility);
  document.addEventListener("pointerdown", unlockAudio, { once: true });

  async function initialize() {
    if (window.parent === window) {
      setConnection("离线预览");
      return;
    }
    try {
      const init = await rpc("ui/initialize", { protocolVersion: 1 }, 2500);
      if (init?.protocolVersion !== 1) throw new Error("Unsupported protocol");
      hostReady = true;
      muted = init.state?.muted === true;
      updateSound();
      setConnection("正在读取");
      queuePoll();
    } catch {
      setConnection("未连接 Cage");
      setTimeout(initialize, 4500);
    }
  }

  scheduleBlink();
  void initialize();
})();
