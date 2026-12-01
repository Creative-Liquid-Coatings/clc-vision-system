// Evidence record of one inspection: images with overlays, every check vs limits, timings, traceability.
import { el, api, badge, fmtTime, fmtNum, fmtSig, progRev, whyLabel } from "/static/js/common.js";
import { empty, errorBox, mount, card, cardHead, table, kv, checkView, button, act, can, needRole } from "/static/js/ui.js";
import { evidenceViewer, highlight } from "/static/js/overlay.js";

const root = document.getElementById("root");
const id = Number(root.dataset.inspectionId);

function header(r) {
  const f = r.first_fail_detail;
  return el("div", { class: "card" },
    el("div", { class: "row wrap" }, el("span", { class: "tile " + ({ OK: "ok", CHALLENGE_PASS: "ok", NOT_EVALUATED: "ne", TEST: "warn", NONE: "nr" }[r.total_name] || "ng"),
      style: { fontSize: "30px", padding: "10px 22px" } }, r.total_name.replaceAll("_", " ")),
      el("div", { class: "grow" }, el("div", { style: { fontWeight: 700, fontSize: "17px" } }, r.headline || ""),
        f ? el("div", {}, "First fail: ", el("strong", {}, f.name), " - " + (f.message || f.status_name) + (f.reason_code !== null ? " (reason " + f.reason_code + ")" : "")) : null,
        (f && f.action) || r.action ? el("div", { class: "muted" }, "Action: " + ((f && f.action) || r.action)) : null),
      el("div", { class: "pill-row" }, r.total_name !== "OK" ? el("a", { class: "btn", href: "/why/" + r.id }, whyLabel(r.total_name)) : null, r.is_test ? badge("TEST") : null, r.challenge_part ? el("span", { class: "badge s-info" }, "challenge " + r.challenge_part) : null,
        r.program.signature_matches === false ? el("span", { class: "badge s-fault", title: "The program revision on file no longer has the signature this result ran under" }, "SIGNATURE MISMATCH") : null)));
}

function checksTable(r) {
  return table([
    { label: "Check", cls: "wrap", render: (t) => el("div", {}, el("strong", {}, t.name), el("div", { class: "small muted" }, t.tool_id + " - " + (t.type || "?") + " - camera " + t.camera_role)) },
    { label: "Status", render: (t) => badge(t.status_name) },
    { label: "Gating", render: (t) => t.gating ? "yes" : "report only" },
    { label: "Value vs limits", render: (t) => t.checks.length ? el("div", { style: { minWidth: "220px" } }, t.checks.map(checkView))
        : el("span", { class: "small" }, Object.entries(t.values || {}).filter(([, v]) => v !== null && v !== undefined)   // QA4: no "margin null" (live #1017)
          .map(([k, v]) => k + " " + (typeof v === "number" ? fmtNum(v) : v)).join(", ") || "-") },
    { label: "Message / action", cls: "wrap", render: (t) => t.message || t.action ? el("div", {}, t.message, t.action && t.status_name !== "OK" ? el("div", { class: "small muted" }, "Action: " + t.action) : null) : "" },
    { label: "CP char.", render: (t) => t.cp_char || "" },
    { label: "ms", cls: "num", render: (t) => t.time_ms === null ? "-" : fmtNum(t.time_ms, 1) },
  ], r.tools, { empty: empty("This result has no check results.", r.headline) });
}

// Lane TIDYA (OPS): "Keep these pictures" - the retention clean-up then never removes this result's pictures
// (technician and above, audited evidence.pin / evidence.unpin). r.pinned is null when the station cannot tell.
function keepButton(r) {
  if (r.pinned === null || r.pinned === undefined || !r.images.length) return null;
  const label = r.pinned ? "Kept: allow clean-up" : "Keep these pictures";
  return button(label, async (e, b) => {
    const res = await act(b, () => api("POST", "/api/ops/retention/pin", { inspection_id: r.id, pinned: !r.pinned }),
      r.pinned ? "The clean-up may remove these pictures again after the retention time" : "Kept: the clean-up will not remove these pictures");
    if (res) { r.pinned = !!res.pinned; render(r); }
  }, { disabled: !can("technician"), why: needRole("technician"),
    title: r.pinned ? "These pictures are kept forever. Click to let the retention clean-up remove them when they are old." :
      "Keep these pictures forever: the retention clean-up (Health page) will not remove them." });
}

function render(r) {
  const images = r.images.length ? el("div", { class: "grid-2 collapse-md" }, r.images.map((i) => el("div", {},
    evidenceViewer(i, r.tools),
    el("div", { class: "row small", style: { marginTop: "6px" } }, el("a", { href: i.image_url, target: "_blank", rel: "noopener" }, "Original PNG"),
      el("a", { href: i.overlay_url, target: "_blank", rel: "noopener" }, "With overlay (JPEG)"),
      el("span", { class: "hash", title: "Settings hash" }, i.settings_hash || ""))))) : empty("No evidence images were stored for this inspection.");
  const timings = Object.entries(r.timings_ms || {}).map(([k, v]) => ({ k, v }));
  mount(root, el("div", { class: "stack" },
    header(r),
    r.cosmetic_shadow ? card("Cosmetic AI · shadow only",
      el("div", {}, r.cosmetic_shadow.status === "complete"
        ? r.cosmetic_shadow.model + " " + r.cosmetic_shadow.model_version + " · anomaly score " + fmtNum(r.cosmetic_shadow.anomaly_score, 3)
        : r.cosmetic_shadow.status.replaceAll("_", " ")),
      r.cosmetic_shadow.status === "complete" ? el("a", { class: "small", href: "/api/results/" + r.id + "/shadow-crop.jpg" },
        "View aligned crop and AI regions") : null,
      r.cosmetic_shadow.status === "pending" ? button("Refresh AI result", load) : null) : null,
    card(cardHead("Evidence images", r.pinned ? el("span", { class: "badge s-info", title: "The retention clean-up skips these pictures" }, "kept") : null, keepButton(r)), images),
    card(cardHead("Checks", el("span", { class: "small muted" }, "hover a row to highlight it on the images")), checksTable(r)),
    el("div", { class: "grid-2 collapse-md" },
      card("Traceability", kv([
        ["Inspection", r.id], [r.source === "plc" ? "PLC part sequence" : "Part sequence", r.part_seq],
        ...Object.entries(r.context || {}).map(([k, v]) => [k[0].toUpperCase() + k.slice(1), v]),
        ["Program", progRev(r.program_number, r.program_revision) + (r.program.name ? " - " + r.program.name : "") + (r.program.found ? "" : " (not found)")],
        ["Signature", el("span", { class: "mono" }, fmtSig(r.program_signature))], ["Variant", r.variant],
        ["Started", fmtTime(r.started_at)], ["Finished", fmtTime(r.finished_at)], ["Source", r.source],
        ["Camera serials", Object.entries(r.camera_serials).map(([k, v]) => k + ": " + v).join(", ")],
        ["Settings hashes", el("span", { class: "hash" }, Object.entries(r.settings_hashes).map(([k, v]) => k + ": " + v).join("  "))],
        ["Reason code", r.reason_code === null ? "-" : r.reason_code],
      ])),
      card("Timings", table([{ label: "Step", render: (x) => x.k }, { label: "ms", cls: "num", render: (x) => x.v === null ? "-" : fmtNum(x.v, 1) }], timings)))));
  root.querySelectorAll("table.t tbody tr").forEach((tr, i) => {
    const t = r.tools[i];
    if (!t) return;
    tr.addEventListener("mouseenter", () => highlight(root, t.tool_id));
    tr.addEventListener("mouseleave", () => highlight(root, null));
  });
}

async function load() {
  try { render(await api("GET", "/api/results/" + id, undefined, { quiet: true })); }
  catch (err) {
    mount(root, err.status === 404 ? empty("Inspection " + id + " does not exist.", "It may have been archived. Search on the Results page.", el("a", { class: "btn", href: "/results" }, "Results"))
      : errorBox(err, load));
  }
}
load();
