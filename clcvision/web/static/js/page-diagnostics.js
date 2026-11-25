// Diagnostics: "Why not ready?" first, then every subsystem. Sections that failed to load say so.
import { el, api, fmtTime, fmtNum } from "/static/js/common.js";
import { empty, errorBox, mount, card, table, kv, lamp, stateBadge, onLive, fmtAge } from "/static/js/ui.js";

const root = document.getElementById("root");

function conditions(d) {
  const list = d.conditions || [];
  // real station 2026-11-25: "Readiness: every condition met" stood next to "The station reported no readiness
  // conditions" - a READY station lists no failing condition, so say what that means
  const st = String((d.station || {}).state || "").toUpperCase();
  if (!list.length && (st === "READY" || st === "BUSY")) return el("div", { class: "cond" }, lamp(true, false),
    el("div", {}, el("strong", {}, "Ready to inspect")), el("div", {}, el("span", { class: "ok-text small" }, "Camera, program, storage and the other checks are all OK.")));
  if (!list.length) return empty("The station reported no readiness conditions.", "Check that the inspection service is running.");
  return el("div", {}, list.map((c) => el("div", { class: "cond" }, lamp(c.ok, !c.ok),
    el("div", {}, el("strong", {}, c.label)),
    el("div", {}, c.ok ? el("span", { class: "ok-text small" }, "OK") : el("div", {}, el("div", { class: "why" }, c.reason || "Not satisfied"),
      c.action ? el("div", { class: "act" }, "Action: " + c.action) : null)))));
}

function sectionError(d, name) {
  return d.errors && d.errors[name] ? el("div", { class: "err-box" }, el("strong", {}, "Could not read " + name + ": "), d.errors[name]) : null;
}

function render(d) {
  const st = d.station || {};
  const disk = d.disk || {};
  const chain = d.audit || {};
  const plc = d.plc || {};
  const hb = plc.heartbeat || {};
  mount(root, el("div", { class: "stack" },
    card(el("h2", {}, (d.conditions || []).some((c) => !c.ok) ? "Why not ready?" : (st.state === "READY" || st.state === "BUSY") ? "Readiness: every condition met" : "Readiness", stateBadge(st.state), el("span", { class: "badge s-idle" }, String(st.mode || "?").toUpperCase())),
      sectionError(d, "station"), conditions(d)),
    el("div", { class: "grid-2 collapse-md" },
      card("Cameras", sectionError(d, "bindings"), table([
        { label: "Role", render: (b) => el("strong", {}, b.role) }, { label: "Serial", render: (b) => el("span", { class: "mono" }, b.serial) },
        { label: "State", render: (b) => stateBadge(b.state) }, { label: "Reason", cls: "wrap", render: (b) => b.reason },
      ], d.bindings || [], { empty: empty("No cameras are bound to this station.", "Bind cameras on the Cameras page.") })),
      card("PLC link", sectionError(d, "plc"), kv([
        ["Connection", el("span", {}, lamp((plc.connection || {}).state === "connected", (plc.connection || {}).state !== "connected"), " ", (plc.connection || {}).state || "-")],
        ["Owner", plc.owner || (plc.connection || {}).owner || "-"],
        ["PLC heartbeat", el("span", {}, lamp(hb.plc_ok, !hb.plc_ok), " ", hb.plc_age_ms !== undefined && hb.plc_age_ms !== null ? fmtNum(hb.plc_age_ms, 0) + " ms ago" : "-")],
        ["Active fault", plc.fault ? plc.fault.code + " " + plc.fault.text : "none"],
      ]), el("div", { class: "small", style: { marginTop: "8px" } }, el("a", { href: "/plc" }, "Open PLC / IO")))),
    el("div", { class: "grid-2 collapse-md" },
      card("Evidence storage", sectionError(d, "disk"), kv([
        ["Data folder", el("span", { class: "mono" }, disk.path || "-")],
        ["Free", disk.free_gb !== undefined ? fmtNum(disk.free_gb, 1) + " GB of " + fmtNum(disk.total_gb, 1) + " GB (" + fmtNum(disk.free_pct, 1) + " %)" : "-"],
        ["Status", disk.level ? stateBadge(disk.level === "ok" ? "OK" : disk.level === "warn" ? "WARNING" : "FAULT") : "-"],
        ["Action", disk.action || "-"]])),
      card("Audit chain", sectionError(d, "audit"), kv([
        ["Status", chain.ok === true ? stateBadge("OK") : chain.ok === false ? el("span", { class: "badge s-ng" }, "BROKEN at " + chain.first_bad) : "-"],
        ["Entries", chain.entries ?? "-"]]))),
    el("div", { class: "grid-2 collapse-md" },
      card("Drivers", sectionError(d, "drivers"), table([
        { label: "Driver", render: (x) => el("strong", {}, x.label) }, { label: "Installed", render: (x) => lamp(x.installed, !x.installed) },
        { label: "Ready", render: (x) => lamp(x.ready, x.installed && !x.ready) }, { label: "Version", render: (x) => x.version },
        { label: "Production", render: (x) => x.production ? "yes" : "no" }, { label: "Notes", cls: "wrap", render: (x) => x.notes }], d.drivers || [])),
      card("Versions", kv(Object.entries(d.versions || {}).map(([k, v]) => [k, el("span", { class: "mono" }, v)])),
        (d.web && d.web.route_errors && d.web.route_errors.length) ? el("div", { class: "err-box", style: { marginTop: "10px" } },
          el("strong", {}, "Web modules that failed to load: "), d.web.route_errors.map((e) => e.module + " (" + e.error + ")").join("; ")) : null)),
    el("div", { class: "small muted" }, "Updated " + fmtTime(new Date().toISOString()) + " - refreshes live")));
}

let timer = null;
async function load() {
  try { render(await api("GET", "/api/diagnostics", undefined, { quiet: true })); }
  catch (err) { mount(root, errorBox(err, load)); }
}
onLive("status", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
load();
