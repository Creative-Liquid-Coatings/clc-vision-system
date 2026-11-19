// Audit trail: hash-chain verification and recent events (quality and admin only; the server enforces it).
import { el, api, fmtTime } from "/static/js/common.js";
import { can, empty, errorBox, mount, card, table, button, act } from "/static/js/ui.js";

const root = document.getElementById("root");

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
      { label: "Details", cls: "wrap", render: (e) => el("code", {}, JSON.stringify(e.details || {})) },
      { label: "Hash", render: (e) => el("span", { class: "hash", title: e.hash || "" }, (e.hash || "").slice(0, 12)) },
    ], res.events, { empty: empty("No audit events yet.") }))));
  } catch (err) { mount(root, errorBox(err, load)); }
}
load();
