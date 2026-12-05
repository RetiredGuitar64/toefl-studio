// 基础工具：DOM 构建、HTTP 请求、提示、弹窗、格式化
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of children.flat(9)) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function retryButton(questionId, task) {
  const button = el("button", {class:"btn btn-sm", type:"button", onclick:async()=>{
    button.disabled=true;
    try {
      const attempt = await post("/api/attempts", {mode:"practice",task_type:task,
        question_id:questionId,count:1,timing:{mode:"untimed",pause_allowed:true,instant_feedback:true}});
      location.assign("/exam/"+attempt.attempt_id);
    } catch(error){button.disabled=false;toast(error.message,"err");}
  }}, "再练本题");
  return button;
}

export function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export async function get(url) {
  const res = await fetch(url, { headers: { "Accept": "application/json" } });
  return handle(res);
}

export async function post(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "Accept": "application/json" },
    body: JSON.stringify(body || {})
  });
  return handle(res);
}

export async function del(url) {
  const res = await fetch(url, { method: "DELETE", headers: { "Accept": "application/json" } });
  return handle(res);
}

export async function upload(url, formData) {
  const res = await fetch(url, { method: "POST", body: formData });
  return handle(res);
}

async function handle(res) {
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok || (data && data.ok === false)) {
    const message = (data && data.error) || `请求失败 (${res.status})`;
    const err = new Error(message);
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

export function toast(message, kind = "") {
  const host = document.getElementById("toast-host") || document.body.appendChild(
    el("div", { class: "toast-host", id: "toast-host" }));
  const node = el("div", { class: `toast ${kind}` }, message);
  host.appendChild(node);
  setTimeout(() => { node.style.opacity = "0"; setTimeout(() => node.remove(), 250); }, 2400);
}

export function modal({ title, body, actions = [], onDismiss }) {
  const previous = document.activeElement;
  const host = el("div", { class: "modal-host" });
  const close = () => {
    host.remove();
    if (previous?.isConnected) previous.focus();
  };
  const box = el("div", {class:"modal", role:"dialog", "aria-modal":"true", "aria-label":title},
    el("h3", {}, title),
    el("div", {class:"modal-body"}, body),
    el("div", {class:"actions"}, ...actions.map(action => el("button", {
      class: "btn "+(action.kind || ""),
      onclick: async event => {
        const button=event.currentTarget;
        button.disabled=true;
        try { if (!action.onClick || (await action.onClick()) !== false) close(); }
        finally { button.disabled=false; }
      }
    }, action.label))));
  host.append(box);
  document.body.append(host);
  const controls = () => [...box.querySelectorAll("button:not(:disabled),a[href],input:not(:disabled),select:not(:disabled),textarea:not(:disabled)")];
  host.addEventListener("click", event => {
    if (event.target === host) { onDismiss?.(); close(); }
  });
  host.addEventListener("keydown", event => {
    if (event.key === "Escape") { event.stopPropagation(); onDismiss?.(); close(); }
    if (event.key === "Tab") {
      const items=controls(), first=items[0], last=items.at(-1);
      if (event.shiftKey && document.activeElement===first) {event.preventDefault();last?.focus();}
      if (!event.shiftKey && document.activeElement===last) {event.preventDefault();first?.focus();}
    }
  });
  controls()[0]?.focus();
  return { close };
}

export function confirmDialog(message, { ok = "确定", cancel = "取消" } = {}) {
  return new Promise(resolve => {
    modal({title:"请确认", body:el("p",{},message), onDismiss:()=>resolve(false),
      actions:[{label:cancel,onClick:()=>{resolve(false);}}, {label:ok,kind:"btn-primary",onClick:()=>{resolve(true);}}]});
  });
}

export function fmtDuration(ms) {
  if (ms === null || ms === undefined) return "--:--";
  const total = Math.max(0, Math.round(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (m >= 60) {
    const h = Math.floor(m / 60);
    return `${h}:${String(m % 60).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function fmtDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function pct(value, digits = 0) {
  if (value === null || value === undefined) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function wordCount(text) {
  return (text || "").trim().split(/\s+/).filter(Boolean).length;
}

export function debounce(fn, wait = 400) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

export function uid() {
  return Math.random().toString(36).slice(2) + Date.now().toString(36);
}

export function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}