"use strict";

const statusLine = document.querySelector("#status");
const button = document.querySelector("#toggle");
let enabled = true;
let nextId = 0;
const pending = new Map();

function request(method, params) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error("timeout")); }, 6000);
    pending.set(id, { resolve, reject, timer });
    window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
  });
}
window.addEventListener("message", event => {
  if (event.source !== window.parent || event.data?.jsonrpc !== "2.0") return;
  const response = event.data;
  const slot = pending.get(response.id);
  if (!slot) return;
  clearTimeout(slot.timer);
  pending.delete(response.id);
  if (response.error) slot.reject(new Error("Cage request failed"));
  else slot.resolve(response.result);
});

async function tool(name, args = {}) {
  const result = await request("tools/call", { name, arguments: args });
  if (result?.isError) throw new Error("Cage tool failed");
  return result.structuredContent || JSON.parse(result.content[0].text);
}

function show(state) {
  enabled = state.enabled;
  button.textContent = enabled ? "隐藏挂件" : "显示挂件";
  statusLine.textContent = !enabled ? "小克已隐藏。" : ({
    "waiting-desktop": "等待默认 Claude Desktop 启动。",
    starting: "小克正在启动…",
    running: "小克已启动，回到 Claude Desktop 即可查看。",
    error: "小克启动失败，请查看 Cage 插件日志。",
  }[state.state] || "小克已启用。");
  button.disabled = false;
}

button.addEventListener("click", async () => {
  button.disabled = true;
  try { show(await tool("xiaoke_overlay_visible", { enabled: !enabled })); }
  catch { statusLine.textContent = "操作失败，请在 Cage 里重新打开小克。"; button.disabled = false; }
});

async function connect() {
  if (window.parent === window) {
    statusLine.textContent = "请从 Cage 左侧打开「小克」以管理挂件。";
    return;
  }
  try {
    const result = await request("ui/initialize", { protocolVersion: 1 });
    if (result?.protocolVersion !== 1) throw new Error("Unsupported protocol");
  } catch {
    statusLine.textContent = "正在等待 Cage 插件服务…";
    setTimeout(connect, 4000);
    return;
  }
  async function update() {
    if (!document.hidden) {
      try { show(await tool("xiaoke_overlay_status")); }
      catch { statusLine.textContent = "暂时无法读取小克状态。"; }
    }
    setTimeout(update, 2500);
  }
  await update();
}
void connect();
