// Why it failed: one plain-English headline, then every failing check with value, limit, good-part range,
// a zoomed crop of its region and (colour checks) expected vs measured swatches. Data: /api/insights/failure.
import { el, api, badge, fmtNum, fmtTime, progRev } from "/static/js/common.js";
import { empty, errorBox, mount, card, table } from "/static/js/ui.js";

const root = document.getElementById("root");
const id = root.dataset.inspectionId;

// FIX2: the heading fits the result (a CHALLENGE PASS was titled "Why it failed"); same words as insights.py WHY_TITLES
export const WHY_TITLES = { OK: "Why it passed", CHALLENGE_PASS: "Challenge part caught: what was found",
  CHALLENGE_FAIL: "Why the challenge part was missed", NOT_EVALUATED: "Why it was not judged", TIMEOUT: "Why it was not finished",
  ABORTED: "Why it was not finished", NONE: "Why no check ran", TEST: "Test result explained" };
export function whyTitle(totalName) { return WHY_TITLES[totalName] || "Why it failed"; }

function num(v, unit) { return v === null || v === undefined ? "-" : fmtNum(v) + (unit ? " " + unit : ""); }

function limits(c) {
  if (c.lo !== null && c.hi !== null) return num(c.lo) + " to " + num(c.hi, c.unit);
  if (c.lo !== null) return "at least " + num(c.lo, c.unit);
  if (c.hi !== null) return "at most " + num(c.hi, c.unit);
  return "no limit";
}

function swatch(label, s) {
  if (!s) return null;
  return el("div", { class: "why-swatch" },
    el("span", { class: "why-chip", style: { background: s.hex || "transparent" }, title: s.lab ? "L*a*b* " + s.lab.join(", ") : "no colour on record" }),
    el("div", {}, el("div", { class: "small muted" }, label), el("strong", {}, s.name || (s.hex ? s.hex : "unknown"))));
}

function colour(c) {
  if (!c) return null;
  return el("div", { class: "row wrap" }, swatch("Expected", c.expected), swatch("Measured", c.measured),
    c.delta_e !== null && c.delta_e !== undefined ? el("div", { class: "small" }, "Colour difference dE " + fmtNum(c.delta_e)
      + (c.delta_e_limit !== null && c.delta_e_limit !== undefined ? " (limit " + fmtNum(c.delta_e_limit) + ")" : "")) : null);
}

function checks(item) {
  if (!item.checks || !item.checks.length) return el("div", {}, item.message || "No measured value on record.");
  return table([
    { label: "Value", render: (c) => el("strong", {}, c.name) },
    { label: "Measured", cls: "num", render: (c) => el("span", { class: c.passed ? "ok-text" : "ng-text" }, num(c.value, c.unit)) },
    { label: "Limit", render: (c) => limits(c) },
    { label: "Good parts", render: (c) => c.good_range ? num(c.good_range[0]) + " to " + num(c.good_range[1], c.unit) + " (" + c.good_count + ")" : el("span", { class: "muted" }, "not enough history") },
    { label: "", render: (c) => c.passed ? badge("OK") : badge("NG") },
  ], item.checks);
}

function failing(item) {
  const crop = item.crop_url ? el("a", { href: item.crop_url, target: "_blank", rel: "noopener" },
    el("img", { class: "why-crop", src: item.crop_url, alt: "Zoomed region of " + item.name, loading: "lazy" })) : null;
  return el("section", { class: "card" },
    el("div", { class: "row wrap" }, el("h2", { class: "grow", style: { margin: 0 } }, item.name), badge(item.status_name)),
    el("div", { class: "why-item" }, crop,
      el("div", { class: "grow stack" }, checks(item), colour(item.colour),
        item.details && item.details.length ? el("ul", {}, item.details.map((d) => el("li", {}, d.text + (d.action ? " - " + d.action : "")))) : null,
        item.message && item.checks && item.checks.length ? el("div", { class: "small muted" }, item.message) : null,
        item.action ? el("div", { class: "small" }, "Action: " + item.action) : null)));
}

function render(r) {
  const tile = { OK: "ok", CHALLENGE_PASS: "ok", NOT_EVALUATED: "ne", TEST: "warn", NONE: "nr" }[r.total_name] || "ng";
  const ident = r.identification;
  const h1 = document.getElementById("why-title");
  if (h1) h1.textContent = whyTitle(r.total_name);
  document.title = whyTitle(r.total_name) + " - inspection " + r.id + " - Creative Liquid Coatings Vision System";
  mount(root, el("div", { class: "stack" },
    el("div", { class: "card" }, el("div", { class: "row wrap" },
      el("span", { class: "tile " + tile, style: { fontSize: "26px", padding: "8px 18px" } }, r.total_name.replaceAll("_", " ")),
      el("div", { class: "grow" }, el("div", { class: "why-headline" }, r.headline),
        el("div", { class: "small muted" }, r.summary + " Inspection " + r.id + ", " + progRev(r.program_number, r.program_revision)
          + (r.program_name ? " " + r.program_name : "") + ", " + fmtTime(r.started_at) + (r.is_test ? " (test)" : "")),
        ident ? el("div", { class: "small" }, "Program identification: " + (ident.action || "") + " - confidence " + fmtNum(ident.confidence)) : null),
      el("div", { class: "row wrap" }, el("a", { class: "btn", href: r.links.result }, "Evidence record"),
        el("a", { class: "btn", href: r.links.insights }, "Program insights")))),
    r.failing.length ? r.failing.map(failing) : card("Checks", empty(r.total_name === "OK" ? "Nothing failed." : "No failing check is on record.")),
    r.skipped.length ? card("Not run", el("div", {}, r.skipped.map((s) => s.name).join(", "),
      el("div", { class: "small muted" }, "These checks depend on a check that failed above."))) : null,
    r.passed.length ? el("details", { class: "card" }, el("summary", {}, r.passed.length + " check(s) passed"),
      el("div", { class: "small" }, r.passed.map((p) => p.name + (p.gating ? "" : " (report only)")).join(", "))) : null));
}

async function load() {
  try { render(await api("GET", "/api/insights/failure?id=" + encodeURIComponent(id), undefined, { quiet: true })); }
  catch (err) {
    mount(root, err.status === 404 ? empty(id === "latest" ? "No NG result on record yet." : "Inspection " + id + " does not exist.",
      "Rejected parts appear here as soon as the station records one.", el("a", { class: "btn", href: "/results" }, "Results"))
      : errorBox(err, load));
  }
}
load();
