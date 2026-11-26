// Set limits from good results (lane TUNE, 2026-11-25) - any program, engineer and above.
// Left: the stored results of this program revision (default: the last 20 in Test mode). Results that look unlike
// the others (an out-of-focus close-up reads a hole at 0 % while the others read 70 %) start unticked, with the reason.
// Right: the proposed limits (the builder's rules, inspect/auto_limits.py): per value n, min / mean / max, old vs new
// limit, margin to the nearest good value, "unstable here" with the reason and a suggestion; which stored results
// would change verdict; "Save as a new draft revision" (never approved - verify and approve stay as they are).
import { el, api, toast, fmtNum, fmtTime, pad3 } from "/static/js/common.js";
import { can, needRole, button, act, mount, helpTip } from "/static/js/ui.js";

const root = document.getElementById("root");
const NUMBER = Number(root.dataset.number);
const qs = new URLSearchParams(location.search);
const S = { rev: qs.has("rev") ? Number(qs.get("rev")) : null, limit: Number(qs.get("n") || 20), flag: qs.get("flag") || "test",
  cands: null, ticked: new Set(), prop: null, accept: new Set(), saved: null, busy: false, err: null };
const enc = encodeURIComponent;
const limTxt = (lo, hi, unit) => {
  const u = unit ? " " + unit : "";
  const a = lo !== null && lo !== undefined ? ">= " + fmtNum(lo, 3) + u : "";
  const b = hi !== null && hi !== undefined ? "<= " + fmtNum(hi, 3) + u : "";
  return [a, b].filter(Boolean).join("  ") || "-";
};

// a result's time: HH:MM:SS today, else the short date and time (the full time is the cell's tooltip)
function shortTime(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return fmtTime(iso);
  const today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString() : d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function layout() {
  mount(root, el("div", { class: "lm-col", id: "lm-left" }), el("div", { class: "lm-col", id: "lm-right" }));
}

async function start() {
  if (!can("engineer")) {
    mount(root, el("div", { class: "lm-card" }, el("h2", {}, "Set limits from good results"),
      el("p", { class: "lm-note" }, needRole("engineer") || "This needs the engineer role (top-right user menu).")));
    return;
  }
  layout();
  if (S.rev === null || Number.isNaN(S.rev)) {
    try {
      const r = await api("GET", "/api/programs/" + NUMBER + "/revisions");
      const items = (r && (r.items || r)) || [];
      S.rev = items.length ? Math.max(...items.map((x) => x.revision)) : 1;
    } catch { S.rev = 1; }
  }
  await loadCands();
}

async function loadCands() {
  const box = document.getElementById("lm-left");
  mount(box, el("div", { class: "loading" }, el("span", { class: "spinner" }), "Loading results..."));
  try {
    S.cands = await api("GET", "/api/limits/" + NUMBER + "/" + S.rev + "/results?limit=" + S.limit + "&flag=" + enc(S.flag));
  } catch (err) {
    mount(box, el("div", { class: "lm-card" }, el("strong", {}, err.message || "Results are not available")));
    return;
  }
  const p = S.cands.program;
  document.getElementById("lm-prog").textContent = "No." + pad3(p.number) + " rev " + p.revision + "  " + p.name + " (" + p.state + ")";
  S.ticked = new Set(S.cands.items.filter((x) => x.good).map((x) => x.id));
  S.prop = null; S.saved = null;
  renderLeft();
  await propose();
}

function renderLeft() {
  const box = document.getElementById("lm-left");
  const c = S.cands;
  const nSel = el("select", { "aria-label": "How many results" }, [10, 20, 50, 100, 200].map((n) => el("option", { value: String(n), selected: n === S.limit ? true : null }, "last " + n)));
  nSel.addEventListener("change", () => { S.limit = Number(nSel.value); loadCands(); });
  const fSel = el("select", { "aria-label": "Which results" }, [["test", "Test mode"], ["production", "Production"], ["all", "All"]].map(([v, t]) => el("option", { value: v, selected: v === S.flag ? true : null }, t)));
  fSel.addEventListener("change", () => { S.flag = fSel.value; loadCands(); });
  const sus = c.items.filter((x) => x.suspect.length);
  const rows = c.items.map((x) => {
    const cb = el("input", { type: "checkbox", checked: S.ticked.has(x.id) ? true : null, "aria-label": "Result " + x.id + " is a good part" });
    cb.addEventListener("change", () => { if (cb.checked) S.ticked.add(x.id); else S.ticked.delete(x.id); markStale(); });
    const bad = x.not_ok.map((t) => t.name + (t.measured ? " " + fmtNum(t.measured.x, 2) : "")).join("; ");
    return el("tr", { class: S.ticked.has(x.id) ? "" : "off" },
      el("td", {}, cb),
      el("td", { class: "num" }, el("a", { href: "/results/" + x.id, target: "_blank", rel: "noopener" }, "#" + x.id)),
      el("td", { class: "small lm-time", title: fmtTime(x.started_at) }, shortTime(x.started_at)),
      el("td", {}, el("span", { class: "lm-tot " + x.total }, x.total),
        bad ? el("div", { class: "small muted" }, bad) : null,
        x.suspect.length ? el("div", { class: "lm-sus" }, "Looks unlike the others: " + x.suspect.slice(0, 3).join("; ") + (x.suspect.length > 3 ? " ..." : "")) : null));
  });
  mount(box,
    el("div", { class: "lm-card" }, el("h2", {}, "1  Good parts"),
      el("p", { class: "lm-note" }, "Untick every result that is not a good part, or whose pictures are not usable (out of focus, wrong part, nothing in view)."),
      el("div", { class: "lm-row" }, nSel, fSel, button("Tick all", () => { S.ticked = new Set(c.items.map((x) => x.id)); renderLeft(); markStale(); }, { kind: "sm" }),
        button("Untick all", () => { S.ticked = new Set(); renderLeft(); markStale(); }, { kind: "sm" })),
      sus.length ? el("p", { class: "lm-sus" }, sus.length + " result" + (sus.length > 1 ? "s look" : " looks") + " unlike the others and start" + (sus.length > 1 ? "" : "s") + " unticked: tick to include.") : null,
      c.items.length ? el("table", { class: "lm-tbl" }, el("thead", {}, el("tr", {}, el("th", { "aria-label": "Good part" }, ""), el("th", { class: "num" }, "No."), el("th", {}, "Time"), el("th", {}, "Verdict"))), el("tbody", {}, ...rows))
        : el("p", { class: "lm-note" }, "No results of this revision" + (S.flag === "all" ? "" : " in " + (S.flag === "test" ? "Test mode" : "Production")) + " yet."),
      el("div", { class: "lm-row", style: "margin-top:8px" }, button("Propose limits", () => propose(), { kind: "primary", disabled: !c.items.length }),
        el("span", { class: "lm-note", id: "lm-count" }, S.ticked.size + " of " + c.items.length + " ticked"))));
}

function markStale() {
  const n = document.getElementById("lm-count");
  if (n && S.cands) n.textContent = S.ticked.size + " of " + S.cands.items.length + " ticked - press Propose limits";
  document.querySelectorAll("#lm-left tbody tr").forEach((tr, i) => tr.classList.toggle("off", !S.ticked.has(S.cands.items[i].id)));
}

async function propose() {
  const box = document.getElementById("lm-right");
  if (!S.ticked.size) { mount(box, el("div", { class: "lm-card" }, el("p", { class: "lm-note" }, "Tick at least one good result."))); return; }
  mount(box, el("div", { class: "loading" }, el("span", { class: "spinner" }), "Working out the limits..."));
  try {
    S.prop = await api("POST", "/api/limits/propose", { number: NUMBER, revision: S.rev, result_ids: [...S.ticked] });
  } catch (err) {
    mount(box, el("div", { class: "lm-card" }, el("strong", {}, err.message || "No proposal"), err.action ? el("div", { class: "lm-note" }, err.action) : null));
    return;
  }
  S.accept = new Set(S.prop.checks.filter((c) => c.changed && c.kind).map((c) => c.key));
  S.saved = null;
  renderRight();
}

function renderRight() {
  const box = document.getElementById("lm-right");
  const p = S.prop;
  const rows = [];
  for (const c of p.checks) {
    const cb = c.kind && c.changed ? el("input", { type: "checkbox", checked: S.accept.has(c.key) ? true : null, "aria-label": "Use the new limit of " + c.name + " " + c.value }) : null;
    if (cb) cb.addEventListener("change", () => { if (cb.checked) S.accept.add(c.key); else S.accept.delete(c.key); saveBar(); });
    const stats = c.n ? fmtNum(c.min, 2) + " / " + fmtNum(c.mean, 2) + " / " + fmtNum(c.max, 2) : "-";
    rows.push(el("tr", { class: (c.unstable ? "unstable " : "") + (c.changed ? "chg" : "") },
      el("td", { class: "num" }, "T" + pad3(c.no)),
      el("td", {}, el("div", {}, c.name), el("div", { class: "small muted" }, c.value.replaceAll("_", " ") + (c.kind ? "" : " (no rule: kept)")),
        c.unstable ? el("div", {}, el("span", { class: "lm-flag" }, "unstable here")) : null,
        ...(c.reasons || []).map((r) => el("div", { class: "lm-why" }, r)),
        c.suggestion ? el("div", { class: "lm-sug" }, "Suggestion: " + c.suggestion) : null,
        ...(c.notes || []).map((r) => el("div", { class: "lm-sug" }, r))),
      el("td", { class: "num" }, String(c.n)),
      el("td", { class: "num" }, stats, c.cv !== null && c.cv !== undefined ? el("div", { class: "small muted" }, "CV " + fmtNum(100 * c.cv, 1) + " %") : null),
      el("td", { class: "num" }, limTxt(c.old_lo, c.old_hi, c.unit)),
      el("td", { class: "num new" }, limTxt(c.lo, c.hi, c.unit)),
      el("td", { class: "num" }, c.margin === null || c.margin === undefined ? "-" : fmtNum(c.margin, 3)),
      el("td", {}, cb)));
  }
  const flips = p.flips.map((f) => el("li", {}, el("a", { href: "/results/" + f.id, target: "_blank", rel: "noopener" }, "#" + f.id), " ",
    el("span", { class: "lm-tot " + f.old }, f.old), " -> ", el("span", { class: "lm-tot " + f.new }, f.new), " ",
    el("span", { class: "small muted" }, Object.entries(f.tools).map(([t, s]) => t + " " + s[0] + "->" + s[1]).join(", ") + (f.marked_good ? "  (ticked as good)" : "  (not ticked)"))));
  const nOkNow = p.flips.filter((f) => f.new === "OK").length, nNgNow = p.flips.filter((f) => f.new !== "OK").length;
  mount(box,
    el("div", { class: "lm-card" }, el("h2", {}, "2  Proposed limits", helpTip("", "Rules " + p.rules + ": an 'at least' limit = smallest good value minus max(3 x sigma, a relative margin, a minimum), never below a floor that still catches the known fault (a blocked hole about 0 %, a missing clip, a missing label); 'at most' is the mirror. Sigma is the upper 95 % confidence bound of the spread, so a few results do not pretend to know it well. Values without a rule keep their limits.")),
      el("div", { class: "lm-sum" }, el("span", {}, "From ", el("b", {}, String(p.used.length)), " good results"),
        el("span", {}, el("b", {}, String(p.changes.length)), " limits change"),
        el("span", {}, el("b", {}, String(p.unstable.length)), " unstable here"),
        el("span", {}, "Stored results that change verdict: ", el("b", {}, String(p.flips.length)), " of " + p.preview_of + " (" + nOkNow + " to OK, " + nNgNow + " to NG)")),
      el("table", { class: "lm-tbl" },
        el("thead", {}, el("tr", {}, el("th", { class: "num" }, "No."), el("th", {}, "Check"), el("th", { class: "num" }, "n"), el("th", { class: "num" }, "Min / mean / max"),
          el("th", { class: "num" }, "Now"), el("th", { class: "num" }, "New"), el("th", { class: "num" }, "Margin"), el("th", {}, "Use"))),
        el("tbody", {}, ...rows))),
    el("div", { class: "lm-card" }, el("h2", {}, "3  Results that change verdict"),
      flips.length ? el("ul", { class: "small" }, ...flips) : el("p", { class: "lm-note" }, "No stored result of this revision changes verdict."),
      p.good_still_not_ok.length ? el("p", { class: "lm-sus" }, "Ticked as good but still not OK: " + p.good_still_not_ok.map((x) => "#" + x).join(", ") + " (a check without a rule, or a failure the limits do not explain).") : null),
    el("div", { class: "lm-card", id: "lm-save" }));
  saveBar();
}

function saveBar() {
  const box = document.getElementById("lm-save");
  if (!box) return;
  const note = el("input", { type: "text", maxlength: "200", placeholder: "optional", "aria-label": "Note for the revision" });
  const n = S.accept.size;
  const save = button("Save as a new draft revision", (e, b) => doSave(b, note.value), { kind: "primary", disabled: !can("engineer") || !n, why: !can("engineer") ? needRole("engineer") : (!n ? "Tick at least one new limit" : "") });
  mount(box, el("h2", {}, "4  Save"),
    el("p", { class: "lm-note" }, n + " new limit" + (n === 1 ? "" : "s") + " ticked. Saved as a NEW DRAFT revision of No." + pad3(NUMBER) + " based on rev " + S.rev + ": nothing is approved or activated; verify and approve it in Program Studio as usual."),
    el("label", { class: "lm-field" }, "Note", note), el("div", { class: "lm-row", style: "margin-top:8px" }, save),
    S.saved ? el("div", { class: "lm-row", style: "margin-top:8px" }, el("strong", {}, "Saved No." + pad3(S.saved.number) + " rev " + S.saved.revision + " (draft)"),
      el("a", { class: "btn", href: S.saved.url }, "Open in Studio")) : null);
}

async function doSave(b, note) {
  const r = await act(b, () => api("POST", "/api/limits/save", { number: NUMBER, revision: S.rev, result_ids: [...S.ticked], accept: [...S.accept], note: note || "" }),
    (x) => "Saved No." + pad3(x.number) + " rev " + x.revision + " (draft)");
  if (!r) return;
  S.saved = r;
  saveBar();
}

start().catch((err) => toast(err.message || String(err), "error"));
