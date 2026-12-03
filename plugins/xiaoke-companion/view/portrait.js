"use strict";

// The eyelid strip is registered to idle.png. Its lash, iris opening and lower
// lid follow separate curves in each of the twelve successively closed poses.
function createPetPortrait(image, canvas) {
  const ctx = canvas.getContext("2d");
  const frozen = document.createElement("canvas");
  frozen.width = canvas.width;
  frozen.height = canvas.height;
  const frozenCtx = frozen.getContext("2d");
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const poses = {};
  let ready = false;
  let face = "idle";
  let animation = null;
  let frame = 0;
  const smooth = t => t * t * (3 - 2 * t);

  function drawPose(name) {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(poses[name], 0, 0);
  }

  function drawBlink(elapsed) {
    const closing = elapsed < 120 ? elapsed / 120 : 1;
    const opening = elapsed > 158 ? Math.min((elapsed - 158) / 180, 1) : 0;
    const index = Math.round(12 * (smooth(closing) - smooth(opening)));
    drawPose("idle");
    if (index > 0) {
      ctx.drawImage(poses.eyelids, (index - 1) * 236, 0, 236, 99, 113, 176, 236, 99);
    }
    return elapsed < 338;
  }

  function drawChange(elapsed) {
    const progress = smooth(Math.min(elapsed / 165, 1));
    if (progress >= 1) { drawPose(face); return false; }
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.save();
    // Add premultiplied contributions. An opaque cheek stays opaque while
    // both poses are visible, and the outside of the cutout stays clear.
    ctx.globalAlpha = 1 - progress;
    ctx.drawImage(frozen, 0, 0);
    ctx.globalCompositeOperation = "lighter";
    ctx.globalAlpha = progress;
    ctx.drawImage(poses[face], 0, 0);
    ctx.restore();
    return true;
  }

  function paint(now) {
    if (!animation) return;
    const elapsed = Math.max(0, now - animation.start);
    const more = animation.blink ? drawBlink(elapsed) : drawChange(elapsed);
    if (!more) animation = null;
  }

  function tick(now) {
    paint(now);
    if (animation) frame = requestAnimationFrame(tick);
  }

  function stop() {
    cancelAnimationFrame(frame);
    animation = null;
  }

  function change(name, immediate = false) {
    if (name === face && !immediate && !animation?.blink) return;
    const now = performance.now();
    if (ready) paint(now);
    stop();
    face = name;
    image.src = "./art/" + name + ".png";
    if (!ready) return;
    if (immediate || motion.matches) { drawPose(name); return; }
    // A new expression may interrupt a blink or another transition. Freeze
    // precisely what was on screen rather than restarting from the old pose.
    frozenCtx.clearRect(0, 0, frozen.width, frozen.height);
    frozenCtx.drawImage(canvas, 0, 0);
    animation = { start: now, blink: false };
    frame = requestAnimationFrame(tick);
  }

  function blink() {
    if (!ready || motion.matches || animation || face !== "idle") return;
    animation = { start: performance.now(), blink: true };
    frame = requestAnimationFrame(tick);
  }

  if (ctx && frozenCtx) {
    const assets = ["idle", "happy", "shy", "dizzy", "cry", "eyelids"];
    const loads = assets.map(name => new Promise((resolve, reject) => {
      const asset = new Image();
      asset.onload = resolve;
      asset.onerror = reject;
      asset.src = "./art/" + name + ".png";
      poses[name] = asset;
    }));
    Promise.all(loads).then(() => {
      ready = true;
      drawPose(face);
      canvas.hidden = false;
      image.hidden = true;
    }).catch(() => { /* The ordinary image remains usable on a failed load. */ });
    motion.addEventListener("change", () => { if (motion.matches) change(face, true); });
  }
  return { change, blink };
}
