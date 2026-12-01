// Shared browser helpers. Owned by Jarvis; both web lanes import from "/static/js/common.js".
// api(method, path, body?) -> parsed JSON; throws ApiError {status, code, message, action} and shows a toast.

export class ApiError extends Error {
  constructor(status, body) {
    super((body && (body.message || body.detail)) || ("HTTP " + status));
    this.status = status; this.code = body && body.error; this.action = (body && body.action) || "";
  }
}

export async function api(method, path, body, { quiet = false, timeoutMs } = {}) {
  const opts = { method, headers: {} };
  if (timeoutMs) opts.signal = AbortSignal.timeout(timeoutMs);
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { message: text }; }
  if (!res.ok) {
    const err = new ApiError(res.status, data);
    if (!quiet) toast(err.message, "error", err.action);
    throw err;
  }
  return data;
}

export function toast(message, kind = "info", action = "") {
  let box = document.getElementById("toasts");
  if (!box) { box = document.createElement("div"); box.id = "toasts"; document.body.appendChild(box); }
  const t = el("div", { class: "toast " + kind }, message, action ? el("span", { class: "action" }, action) : null);
  box.appendChild(t);
  setTimeout(() => t.remove(), kind === "error" ? 9000 : 4000);
}

// el("div", {class: "x", onclick: fn, dataset: {a: 1}}, "text", childNode, [more])
export function el(tag, attrs = {}, ...children) {
  const node = tag === "svg" || attrs.svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false || k === "svg") continue;
    if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export const svgEl = (tag, attrs = {}, ...children) => el(tag, { ...attrs, svg: true }, ...children);

export function fmtSig(sig) {
  if (sig === null || sig === undefined) return "-";
  return "16#" + ((sig >>> 0).toString(16).toUpperCase().padStart(8, "0"));
}

// Controller pass (2026-11-25): program numbers in the chrome are 3 digits, like a vision controller ("No.012").
export function pad3(n) {
  const v = Number(n);
  if (n === null || n === undefined || n === "" || !Number.isFinite(v)) return "---";
  return String(Math.max(0, Math.trunc(v))).padStart(3, "0");
}
export const progNo = (n) => "No." + pad3(n);
// QA pass (2026-11-25): one way to name a program revision everywhere a user reads it: "No.117 rev 12".
export const progRev = (n, rev) => progNo(n) + (rev === null || rev === undefined ? "" : " rev " + rev);

export function fmtNum(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  if (typeof v !== "number") return String(v);
  return Math.abs(v) >= 1000 ? v.toFixed(0) : v.toFixed(digits);
}

export function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString(undefined, { hour12: false });
}

// Status names shared with clcvision/model/status.py
export const TOOL_STATUS = { 0: "NOT_EXECUTED", 1: "OK", 2: "NG", 3: "ERROR", 4: "REPORT_ONLY", 5: "DISABLED" };
export const TOTAL_STATUS = { 0: "NONE", 1: "OK", 2: "NG", 3: "NOT_EVALUATED", 4: "TIMEOUT", 5: "ABORTED", 6: "TEST", 7: "CHALLENGE_PASS", 8: "CHALLENGE_FAIL" };
export function statusClass(name) {
  switch (name) {
    case "OK": case "CHALLENGE_PASS": case "VERIFIED": case "READY": return "s-ok";
    case "NG": case "CHALLENGE_FAIL": return "s-ng";
    case "ERROR": case "NOT_EVALUATED": case "TIMEOUT": case "ABORTED": case "FAULT": case "NOT_READY": return "s-fault";
    case "PENDING": case "CALIBRATED": case "CHALLENGED": case "REPORT_ONLY": case "WARNING": return "s-warn";
    case "TEST": case "BUSY": return "s-info";
    default: return "s-idle";
  }
}
export const badge = (name) => el("span", { class: "badge " + statusClass(name) }, name.replaceAll("_", " "));

export function currentUser() {
  const m = document.cookie.match(/(?:^|; )clcv_user=([^;]*)/);
  const [name, role] = m ? decodeURIComponent(m[1]).split("|") : ["operator", "operator"];
  return { name: name || "operator", role: role || "operator" };
}
export function setUser(name, role) {
  document.cookie = "clcv_user=" + encodeURIComponent(name + "|" + role) + "; path=/; max-age=31536000; SameSite=Lax";
}

// Trigger counter, like a vision controller's: every trigger since the last counter reset, production + test. The
// top bar and the Run screen's status line show this same number (2026-11-25: the top bar showed 0 in Test mode).
export function triggerCount(st) {
  if (!st) return null;
  const n = [st.counters, st.test_counters].map((c) => Number(c && c.total)).filter((v) => Number.isFinite(v));
  return n.length ? n.reduce((a, b) => a + b, 0) : null;
}

// Lane TIDYA (QA3-B #23): the link to /why fits the result - a CHALLENGE PASS (the red rabbit was caught) is not a failure.
const WHY_LABELS = { CHALLENGE_PASS: "What was found", CHALLENGE_FAIL: "Why it was missed", NOT_EVALUATED: "Why not judged",
  TIMEOUT: "Why not finished", ABORTED: "Why not finished", NONE: "Why no check ran", TEST: "Explain" };
export function whyLabel(totalName) { return WHY_LABELS[totalName] || "Why it failed"; }
