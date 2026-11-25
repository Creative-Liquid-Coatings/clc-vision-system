// Audit trail: hash-chain verification and recent events (quality and admin only; the server enforces it).
import { el, api, fmtTime } from "/static/js/common.js";
import { can, empty, errorBox, mount, card, table, button, act } from "/static/js/ui.js";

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

async function load() {
  if (!can("quality")) {
    mount(root, empty("The audit trail is visible to quality and admin users.", "Switch user (top right) to a quality role to review it."));
    return;
  }
  try {
    const res = await api("GET", "/api/audit?limit=300", undefined, { quiet: true });
    mount(root, el("div", { class: "stack" }, chainCard(res.chain), card(null, table([
      { label: "#", cls: "num", render: (e) => e.id },
      { label: "Time", cls: "nowrap", render: (e) => fmtTime(e.at || e.ts) },
      { label: "Event", render: (e) => el("strong", {}, e.event) },
      { label: "User", render: (e) => e.user },
      { label: "Details", cls: "wrap", render: (e) => el("span", { class: "audit-details", title: JSON.stringify(e.details || {}) }, detailsText(e.details || {}) || "-") },
      { label: "Hash", render: (e) => el("span", { class: "hash", title: e.hash || "" }, (e.hash || "").slice(0, 12)) },
    ], res.events, { empty: empty("No audit events yet.") }))));
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
