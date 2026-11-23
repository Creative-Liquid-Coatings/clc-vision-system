// Shared page helpers for lane N4a pages (builds on /static/js/common.js; no framework, no build step).
import { el, badge, fmtNum, fmtTime, api, toast, currentUser } from "/static/js/common.js";

export const ROLES = ["operator", "technician", "engineer", "quality", "admin"];
export const role = () => document.body.dataset.role || "operator";
// Roles are cumulative; the server enforces every rule, this only decides which controls are enabled.
export const can = (min) => ROLES.indexOf(role()) >= ROLES.indexOf(min);
export const needRole = (min) => "Requires " + min + " or above (switch user, top right).";

export function loading(text) {
  return el("div", { class: "loading" }, el("span", { class: "spinner" }), text || "Loading...");
}

export function empty(title, hint, ...extra) {
  return el("div", { class: "empty" }, el("strong", {}, title), hint ? el("div", { class: "small" }, hint) : null, ...extra);
}

// Error panel with the corrective action and a retry button (ApiError carries .action).
export function errorBox(err, retry) {
  return el("div", { class: "err-box", role: "alert" },
    el("strong", {}, (err && err.message) || "Request failed"),
    err && err.action ? el("span", { class: "action" }, err.action) : null,
    retry ? el("div", {}, el("button", { class: "btn", type: "button", onclick: retry, style: { marginTop: "8px" } }, "Retry")) : null);
}

export function mount(target, ...nodes) {
  const n = typeof target === "string" ? document.getElementById(target) : target;
  n.replaceChildren(...nodes.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return n;
}

export function card(title, ...children) {
  return el("section", { class: "card" }, title ? (typeof title === "string" ? el("h2", {}, title) : title) : null, ...children);
}

export function cardHead(title, ...actions) {
  return el("div", { class: "card-head" }, typeof title === "string" ? el("h2", {}, title) : title, el("div", { class: "row wrap gap-s" }, ...actions));
}

// columns: [{label, cls, render(row) -> node|string}], rows: array; opts.onRow(row) makes rows clickable.
export function table(columns, rows, opts = {}) {
  if (!rows || !rows.length) return opts.empty || empty("Nothing to show.");
  const head = el("tr", {}, columns.map((c) => el("th", { class: c.cls || null, scope: "col" }, c.label)));
  const body = rows.map((r) => {
    const tr = el("tr", { class: opts.onRow ? "clickable" : null }, columns.map((c) => {
      const v = c.render ? c.render(r) : r[c.key];
      return el("td", { class: c.cls || null }, v === null || v === undefined || v === "" ? "-" : v);
    }));
    if (opts.onRow) {
      tr.tabIndex = 0;
      tr.addEventListener("click", (e) => { if (!e.target.closest("a,button,input,select")) opts.onRow(r); });
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter") opts.onRow(r); });
    }
    return tr;
  });
  return el("div", { class: "tbl-wrap" }, el("table", { class: "t" }, el("thead", {}, head), el("tbody", {}, body)));
}

export function kv(pairs) {
  return el("dl", { class: "kv" }, pairs.filter(Boolean).flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v === null || v === undefined || v === "" ? "-" : v)]));
}

export function lamp(on, bad) {
  return el("span", { class: "lamp" + (on ? " on" : "") + (bad ? " bad" : ""), "aria-label": on ? "on" : (bad ? "fault" : "off") });
}

export function stateBadge(name) { return badge(String(name || "UNKNOWN").toUpperCase()); }

export function fmtAge(iso) {
  if (!iso) return "-";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (!isFinite(s)) return iso;
  const a = Math.abs(s), fut = s < 0;
  const txt = a < 60 ? Math.round(a) + " s" : a < 3600 ? Math.round(a / 60) + " min" : a < 172800 ? (a / 3600).toFixed(1) + " h" : Math.round(a / 86400) + " d";
  return fut ? "in " + txt : txt + " ago";
}

export function limitsText(c) {
  const u = c.unit ? " " + c.unit : "";
  if (c.lo !== null && c.lo !== undefined && c.hi !== null && c.hi !== undefined) return fmtNum(c.lo) + " .. " + fmtNum(c.hi) + u;
  if (c.lo !== null && c.lo !== undefined) return ">= " + fmtNum(c.lo) + u;
  if (c.hi !== null && c.hi !== undefined) return "<= " + fmtNum(c.hi) + u;
  return "no limits";
}

// Keyence-style bar: green band = tolerance, mark = measured value. Values of tools that did not run are never drawn.
export function vbar(c) {
  const has = (x) => x !== null && x !== undefined;
  const pts = [c.lo, c.hi, c.value].filter(has);
  if (!pts.length) return el("div", { class: "vbar ne", title: "no value" });
  let a = Math.min(...pts), b = Math.max(...pts);
  const span = (has(c.lo) && has(c.hi)) ? (c.hi - c.lo) : Math.max(Math.abs(b), Math.abs(a), 1) * 0.5;
  a -= span * 0.5; b += span * 0.5;
  if (has(c.lo) && !has(c.hi)) b = Math.max(b, c.lo + span * 1.5);
  if (has(c.hi) && !has(c.lo)) a = Math.min(a, Math.min(0, c.hi - span * 1.5));
  const pos = (x) => Math.max(0, Math.min(100, ((x - a) / (b - a || 1)) * 100));
  const lo = has(c.lo) ? pos(c.lo) : 0, hi = has(c.hi) ? pos(c.hi) : 100;
  const cls = "vbar" + (c.valid ? (c.ok ? "" : " ng") : " ne");
  return el("div", { class: cls, role: "img", "aria-label": c.name + " " + (c.valid ? fmtNum(c.value) : "no value") + ", limits " + limitsText(c) },
    el("div", { class: "band", style: { left: lo + "%", width: Math.max(0, hi - lo) + "%" } }),
    c.valid ? el("div", { class: "mark", style: { left: "calc(" + pos(c.value) + "% - 1px)" } }) : null);
}

export function checkView(c) {
  return el("div", { class: "check" },
    el("span", { class: "cval " + (c.valid ? (c.ok ? "ok-text" : "ng-text") : "muted") }, c.valid ? fmtNum(c.value) + (c.unit ? " " + c.unit : "") : "no value"),
    vbar(c),
    el("span", { class: "clim" }, c.name + ": " + limitsText(c)));
}

// Run an API call from a button: disable while running, toast success; errors are toasted by api() already.
export async function act(button, fn, okMessage) {
  if (button) button.disabled = true;
  try {
    const out = await fn();
    if (okMessage) toast(typeof okMessage === "function" ? okMessage(out) : okMessage, "ok");
    return out;
  } catch (err) {
    return null;
  } finally {
    if (button) button.disabled = false;
  }
}

const ROLE_NEED = /^Requires (\w+) or above/;
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");

export function button(label, onclick, opts = {}) {
  const b = el("button", { class: "btn" + (opts.kind ? " " + opts.kind : ""), type: "button", title: opts.title || null }, label);
  const need = opts.disabled && typeof opts.why === "string" ? opts.why.match(ROLE_NEED) : null;
  if (need) return lockButton(b, need[1], opts.why);
  if (opts.disabled) { b.disabled = true; if (opts.why) b.title = opts.why; }
  b.addEventListener("click", (e) => onclick(e, b));
  return b;
}

// A control the current role may not use stays clickable: it says why and offers to switch user, instead of
// sitting greyed out with the reason hidden in a tooltip. The server still enforces every rule.
export function lockButton(b, minRole, why) {
  b.disabled = false;
  b.classList.add("locked");
  b.setAttribute("aria-disabled", "true");
  b.title = why || needRole(minRole);
  b.addEventListener("click", (e) => { e.preventDefault(); e.stopImmediatePropagation(); signIn(minRole); }, { capture: true });
  return b;
}

// Switch user / role. Names go into the audit trail with every change.
export function signIn(minRole) {
  const user = currentUser();
  const atLeast = (r) => ROLES.indexOf(r) >= ROLES.indexOf(minRole || "operator");
  const name = el("input", { type: "text", value: user.name === "operator" ? "" : user.name, maxlength: "40", placeholder: "Your name", autocomplete: "off" });
  const pick = atLeast(user.role) ? user.role : (minRole || "technician");
  const sel = el("select", { "aria-label": "Role" }, ROLES.map((r) => { const o = el("option", { value: r }, cap(r)); if (r === pick) o.selected = true; return o; }));
  const go = button("Switch", async () => {
    if (!name.value.trim()) { toast("Enter your name: the audit trail records who changed what.", "warn"); name.focus(); return; }
    try { await api("POST", "/api/me", { name: name.value.trim(), role: sel.value }); location.reload(); } catch (err) { /* api() showed it */ }
  }, { kind: "primary" });
  const body = el("div", { class: "stack" },
    el("p", {}, minRole ? "This needs the " + cap(minRole) + " role or higher. You are signed in as " + cap(user.role) + "." :
      "Choose your name and role. Operators can watch and run; technicians set up cameras and test; engineers create and teach programs; Quality approves."),
    el("label", { class: "f" }, "Name", name), el("label", { class: "f" }, "Role", sel));
  name.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
  const dlg = dialog(minRole ? "Sign in as " + cap(minRole) : "Switch user", body, [go]);
  name.focus();
  return dlg;
}

export function dialog(title, body, actions) {
  const dlg = el("dialog", { "aria-label": title },
    el("div", { class: "dlg-head" }, el("h2", {}, title), el("button", { class: "btn", type: "button", onclick: () => dlg.close(), "aria-label": "Close" }, "Close")),
    el("div", { class: "dlg-body" }, body),
    actions && actions.length ? el("div", { class: "dlg-foot" }, actions) : null);
  dlg.addEventListener("close", () => dlg.remove());
  document.body.appendChild(dlg);
  dlg.showModal();
  return dlg;
}

export function onLive(name, fn) { window.addEventListener("clcv:" + name, (e) => fn(e.detail)); }

// Explanations live behind a small "?" toggle instead of pushing the work area down (night UI pass, 2026-11-22).
// helpTip("Why?", "text", node, ...) -> <details class="help"> with a floating panel; opts via helpTip.at(...).
export function helpTip(label, ...content) {
  const d = el("details", { class: "help" },
    el("summary", { title: label ? label + " (click for help)" : "Help", "aria-label": "Help" + (label ? ": " + label : "") },
      el("span", { class: "help-q", "aria-hidden": "true" }, "?"), label ? el("span", { class: "help-label" }, label) : null),
    el("div", { class: "help-body", role: "note" }, ...content));
  return d;
}
// Same, with the panel opening to the left (for a "?" near the right edge).
export function helpTipRight(label, ...content) {
  const d = helpTip(label, ...content);
  d.classList.add("right");
  return d;
}
// One open help panel at a time; a click elsewhere or Escape closes it.
document.addEventListener("click", (e) => {
  document.querySelectorAll("details.help[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") document.querySelectorAll("details.help[open]").forEach((d) => { d.open = false; });
});

export function totalBadge(name) { return badge(name || "NONE"); }

export { el, badge, fmtNum, fmtTime, api, toast };
