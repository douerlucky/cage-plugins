"use strict";

function touchAudio(character, canPlay) {
  const clips = ["press", "release"].map(name => {
    const clip = new Audio("./audio/" + name + ".wav");
    clip.preload = "auto";
    clip.volume = 0.35;
    return clip;
  });
  let clock = null;
  let timer;
  let pointer = null;
  let origin;
  function cancel() {
    clearTimeout(timer);
    clock = null;
    pointer = null;
    for (const clip of clips) { clip.pause(); if (clip.readyState) clip.currentTime = 0; }
  }
  function start() {
    cancel();
    if (!canPlay()) return;
    clock = performance.now();
    void clips[0].play().catch(() => {});
  }
  function end() {
    if (clock === null) return;
    // Leave 40 ms of overlap for short taps, matching the native companion.
    const delay = Math.max(0, 10497 / 44100 * 1000 - 40 - (performance.now() - clock));
    clock = null;
    timer = setTimeout(() => { if (canPlay()) void clips[1].play().catch(() => {}); }, delay);
  }
  character.addEventListener("pointerdown", event => {
    if (!event.isPrimary || event.button !== 0) return;
    start();
    pointer = event.pointerId;
    origin = [event.clientX, event.clientY];
    character.setPointerCapture(event.pointerId);
  });
  character.addEventListener("pointermove", event => {
    if (event.pointerId === pointer && Math.abs(event.clientX-origin[0]) + Math.abs(event.clientY-origin[1]) >= 5) cancel();
  });
  character.addEventListener("pointerup", event => {
    if (event.pointerId === pointer) { pointer = null; end(); }
  });
  character.addEventListener("pointercancel", cancel);
  character.addEventListener("lostpointercapture", event => { if (event.pointerId === pointer) cancel(); });
  character.addEventListener("keydown", event => {
    if (!event.repeat && (event.key === "Enter" || event.code === "Space")) start();
  });
  character.addEventListener("keyup", event => { if (event.key === "Enter" || event.code === "Space") end(); });
  return cancel;
}
