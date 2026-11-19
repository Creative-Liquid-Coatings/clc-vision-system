// Shell: top bar (mode, state, active program + signature), user switch and the single live event stream.
// Pages listen for window events "clcv:status" and "clcv:result" instead of opening their own streams.
import { api, toast, fmtSig, statusClass, el } from "/static/js/common.js";
import { signIn } from "/static/js/ui.js";

const $ = (id) => document.getElementById(id);
let lastState = null;

function setBadge(node, text, cls) {
  node.textContent = text;
  node.className = "badge " + cls;
}

export function renderTopbar(st) {
  if (!st) return;
  const mode = String(st.mode || "unknown").toUpperCase();
  setBadge($("tb-mode"), mode, mode === "PRODUCTION" ? "s-info" : "s-warn");
  let state = String(st.state || "UNKNOWN").toUpperCase();
  let cls = statusClass(state);
  if (String(st.mode) === "test" && state === "NOT_READY") { state = st.active_program ? "CHECK SETUP" : "NO PROGRAM"; cls = "s-warn"; }
  const reasons = (st.not_ready || []).filter((r) => r.bit !== 1).map((r) => r.text).join("; ");
  $("tb-state").title = reasons ? (st.mode === "production" ? "Not ready for production: " : "Needed before testing: ") + reasons : "Station state";
  const p = st.active_program;
  $("tb-prog").textContent = p ? ("P" + p.number + " r" + p.revision + "  " + (p.name || "")) : "No program active";
  $("tb-sig").textContent = p ? (p.signature !== null && p.signature !== undefined ? fmtSig(p.signature) : (p.signature_hex || "")) : "";
  // A PLC cycle passes through "not ready" for a few hundred ms (result waiting for its acknowledge): show a
  // not-ready state only when it lasts, so the badge does not flicker and no toast is raised for every part.
  const show = () => {
    setBadge($("tb-state"), state.replaceAll("_", " "), cls);
    if (lastState && lastState !== state && state !== "READY" && state !== "BUSY") {
      toast("Station " + state.replaceAll("_", " ").toLowerCase() + (reasons ? ": " + reasons : ""), "warn",
        (st.not_ready && st.not_ready[0] && st.not_ready[0].action) || "");
    }
    lastState = state;
  };
  clearTimeout(renderTopbar.hold);
  const brief = (state === "NOT_READY" || state === "CHECK SETUP") && (lastState === "READY" || lastState === "BUSY");
  if (brief) renderTopbar.hold = setTimeout(show, 1500); else show();
}

function setLive(ok, text) {
  const l = $("tb-live");
  l.className = "lamp" + (ok ? " on" : " bad");
  l.title = text; l.setAttribute("aria-label", text);
}

function connect() {
  if (!("EventSource" in window)) { setLive(false, "Live updates not supported by this browser"); return; }
  // Snapshot mode (set by /static/as.html?snapshot=1 for headless screenshots): no open stream, so the page settles.
  if (sessionStorage.getItem("clcv_snapshot") === "1") { setLive(false, "Snapshot mode: live updates off"); return; }
  const es = new EventSource("/api/events");
  es.addEventListener("open", () => setLive(true, "Live updates connected"));
  es.addEventListener("error", () => setLive(false, "Live updates lost: reconnecting..."));
  es.addEventListener("status", (e) => {
    const st = JSON.parse(e.data);
    window.clcvStatus = st;
    renderTopbar(st);
    window.dispatchEvent(new CustomEvent("clcv:status", { detail: st }));
  });
  es.addEventListener("result", (e) => window.dispatchEvent(new CustomEvent("clcv:result", { detail: JSON.parse(e.data) })));
  window.addEventListener("pagehide", () => es.close());
}

$("tb-user").addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = $("tb-name").value.trim(), role = $("tb-role").value;
  try {
    await api("POST", "/api/me", { name, role });
    location.reload();
  } catch (err) { /* api() already showed the reason and action */ }
});
$("tb-role").addEventListener("change", () => $("tb-user").requestSubmit());
$("tb-user").title = "Who is using the station; every change is recorded with this name. Operators watch and run; technicians and engineers set up.";
if ((document.body.dataset.role || "operator") === "operator") {
  $("tb-user").after(el("button", { type: "button", class: "btn sm primary tb-signin", onclick: () => signIn() }, "Sign in"));
}

api("GET", "/api/station/status", undefined, { quiet: true }).then((st) => { window.clcvStatus = st; renderTopbar(st); })
  .catch(() => setBadge($("tb-state"), "NO STATUS", "s-fault"));
connect();
