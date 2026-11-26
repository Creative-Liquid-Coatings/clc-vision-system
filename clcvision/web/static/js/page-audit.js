// Audit trail: hash-chain verification and recent events (quality and admin only; the server enforces it).
import { el, api, fmtTime } from "/static/js/common.js";
import { can, empty, errorBox, mount, card, table, button, act } from "/static/js/ui.js";
// (filters + Download CSV: see filterBar)

const root = document.getElementById("root");

// Audit details in words: {"part":"CH-100","inspection_id":10050} -> "part CH-100, inspection 10050" (raw JSON stays in the tooltip).
export function detailsText(d) {
  if (d === null || d === undefined) return "";
  if (typeof d !== "object") return String(d);
  const word = (k) => String(k).replace(/_id$/, "").replace(/_/g, " ").trim();
  const val = (v) => {
    if (v === null || v === undefined || v === "") return "-";
    if (typeof v === "boolean") return v ? "yes" : "no";
    if (Array.isArray(v)) return v.length ? v.map(val).join(" / ") : "none";
    if (typeof v === "object") return "(" + detailsText(v) + ")";
    return String(v);
  };
  return Object.keys(d).map((k) => word(k) + " " + val(d[k])).join(", ");
}

function chainCard(c) {
  const ok = c.ok === true;
  return el("div", { class: "banner " + (ok ? "info" : "ng"), role: ok ? null : "alert" },
    el("div", { class: "grow" },
      el("div", { class: "b-title" }, ok ? "Chain verified: " + c.entries + " entries, no gaps or edits" : "Chain BROKEN at entry " + c.first_bad),
      ok ? el("span", { class: "hash" }, c.head ? "head " + c.head : "") : "An entry was changed or removed outside the application. Preserve the database file and call Quality; do not repair it."),
    button("Verify again", async (e, b) => { const r = await act(b, () => api("GET", "/api/audit/verify"), (x) => x.ok ? "Chain verified" : "Chain broken"); if (r) load(); }));
}

// QA4 (QA4-B m3): filters (user, event kind, From / To day) and a CSV download of what is filtered
const F = { user: "", event: "", from: "", to: "" };
let known = { users: [], kinds: [] };

function query() {
  const q = new URLSearchParams();
  if (F.user) q.set("user", F.user);
  if (F.event) q.set("event", F.event);
  if (F.from) q.set("since", new Date(F.from + "T00:00:00").toISOString());
  if (F.to) q.set("until", new Date(F.to + "T23:59:59.999").toISOString());
  return q.toString();
}

function filterBar(res) {
  const sel = (label, key, opts, all) => {
    const s = el("select", { "aria-label": label }, el("option", { value: "" }, all), ...opts.map((o) => el("option", { value: o.value }, o.label)));
    s.value = F[key];
    s.addEventListener("change", () => { F[key] = s.value; load(); });
    return el("label", { class: "small" }, label + " ", s);
  };
  const day = (label, key) => {
    const i = el("input", { type: "date", "aria-label": label, value: F[key] });
    i.addEventListener("change", () => { F[key] = i.value; load(); });
    return el("label", { class: "small" }, label + " ", i);
  };
  const shown = res.events.length;
  const filtered = !!(F.user || F.event || F.from || F.to);
  return el("div", { class: "row wrap audit-filters", style: "gap:12px;align-items:end" },
    sel("User", "user", known.users.map((u) => ({ value: u, label: u })), "Everyone"),
    sel("Event", "event", known.kinds.map((k) => ({ value: k + ".", label: k })), "All events"),
    day("From", "from"), day("To", "to"),
    filtered ? button("Clear filters", () => { F.user = F.event = F.from = F.to = ""; load(); }) : null,
    el("span", { class: "small muted grow" }, shown + (res.more ? "+ (the newest " + shown + " shown; narrow the filters or download)" : "") + " event" + (shown === 1 ? "" : "s") + (filtered ? " match" : "")),
    el("a", { class: "btn", href: "/api/audit/export.csv" + (query() ? "?" + query() : ""), download: "" }, "Download CSV"));
}

async function load() {
  if (!can("quality")) {
    mount(root, empty("The audit trail is visible to quality and admin users.", "Switch user (top right) to a quality role to review it."));
    return;
  }
  try {
    const res = await api("GET", "/api/audit?limit=300" + (query() ? "&" + query() : ""), undefined, { quiet: true });
    if (!known.users.length) {
      known = { users: [...new Set(res.events.map((e) => e.user).filter(Boolean))].sort(),
        kinds: [...new Set(res.events.map((e) => String(e.event || "").split(".")[0]).filter(Boolean))].sort() };
    }
    mount(root, el("div", { class: "stack" }, chainCard(res.chain), filterBar(res), card(null, table([
      { label: "#", cls: "num", render: (e) => e.id },
      { label: "Time", cls: "nowrap", render: (e) => fmtTime(e.at || e.ts) },
      { label: "Event", render: (e) => el("strong", {}, e.event) },
      { label: "User", render: (e) => e.user },
      { label: "Details", cls: "wrap", render: (e) => el("span", { class: "audit-details", title: JSON.stringify(e.details || {}) }, detailsText(e.details || {}) || "-") },
      { label: "Hash", render: (e) => el("span", { class: "hash", title: e.hash || "" }, (e.hash || "").slice(0, 12)) },
    ], res.events, { empty: empty(F.user || F.event || F.from || F.to ? "No events match these filters." : "No audit events yet.", F.user || F.event || F.from || F.to ? "Clear the filters or widen the days." : "") }))));
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
