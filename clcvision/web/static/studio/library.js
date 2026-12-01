// Image library picker (collections, thumbnails, OK / NG marking into the program's regression set) and the
// regression panel (OK / NG sets, live run of the unsaved program over both sets, formal Verify).
// Regression membership lives in the program (resources.regression) so it is versioned and approved with it;
// the library's own label is shown as a hint only.
import { api, el } from "/static/js/common.js";
import { S, on, emit, canonical, commit, regression, regressionLabel, setRegression, sampleId, canEdit } from "./store.js";

export const thumbUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + "/thumb.jpg";
export const imageUrl = (id) => "/api/library/images/" + encodeURIComponent(id) + ".png";

const FILTERS = [["all", "All images"], ["reg", "In this program's regression set"], ["ok", "Library label OK"],
  ["ng", "Library label NG"], ["none", "Unlabelled"]];

function pill(text, cls, title) { return el("span", { class: "badge " + cls, title: title || null }, text); }

export class LibraryPane {
  constructor(host, regHost, regCount) {
    this.host = host;
    this.regHost = regHost;
    this.regCount = regCount;
    this.collection = "";
    this.filter = "all";
    this.text = "";
    this.collections = [];
    this.images = [];
    this.error = null;
    this.loaded = false;
    this.regResult = null;
    this.regCanon = "";
    this.regRunning = false;
    this.sig = "";
    this.userPicked = false;
    this.colSel = el("select", { title: "Image collection", onchange: () => { this.userPicked = true; this.collection = this.colSel.value; this.load(); } });
    this.filtSel = el("select", { title: "Filter", onchange: () => { this.filter = this.filtSel.value; this.refresh(); } },
      FILTERS.map(([v, l]) => el("option", { value: v }, l)));
    this.search = el("input", { type: "search", placeholder: "Filter by file name", oninput: () => {
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => { this.text = this.search.value; this.refresh(); }, 200);
    } });
    this.info = el("div", { class: "pf-small" });
    this.grid = el("div", { class: "lib-grid" });
    host.append(el("div", { class: "lib-filters" }, this.colSel, this.filtSel, this.search), this.info, this.grid);
    on("program", () => { if (!this.userPicked && this.loaded && !this.collection && this.defaultCollection()) this.load(); else this.refresh(); });
    on("image", () => this.refresh());
    on("role", () => this.refresh());
  }

  async load() {
    const q = this.collection ? "?collection=" + encodeURIComponent(this.collection) : "";
    try {
      const data = await api("GET", "/api/studio/library" + q, undefined, { quiet: true });
      this.collections = data.collections || [];
      this.images = data.images || [];
      this.error = null;
      if (!this.userPicked && !this.collection) {
        const want = this.defaultCollection();
        if (want) { this.collection = want; return this.load(); }
      }
    } catch (err) {
      this.error = err;
      this.images = [];
    }
    this.loaded = true;
    for (const m of this.images) S.libraryById[m.id] = m;
    this.colSel.replaceChildren(el("option", { value: "" }, "All collections"),
      ...this.collections.map((c) => el("option", { value: c.id }, (c.label || c.id) + " (" + (c.count === undefined ? "?" : c.count) + ")")));
    this.colSel.value = this.collection;
    this.sig = "";
    this.refresh();
    emit("library", this.images);
  }

  // First visit: open the collection the program's own images live in (its regression OK set, else NG set),
  // or the legacy captures for a program imported from the legacy app, instead of "All collections".
  defaultCollection() {
    const reg = regression() || {};
    const idOf = (x) => (typeof x === "string" ? x : Object.values(x || {})[0]);
    const ok = (reg.ok || []).map(idOf), ng = (reg.ng || []).map(idOf);
    const hit = this.images.find((m) => ok.includes(m.id)) || this.images.find((m) => ng.includes(m.id));
    if (hit && hit.collection) return hit.collection;
    const res = (S.program && S.program.resources) || {};
    if (res.legacy_recipe_key && this.collections.some((c) => c.id === "legacy-good")) return "legacy-good";
    return "";
  }

  // Rebuild only when something shown here changed: thumbnails are not recreated on every program edit.
  refresh() {
    const sig = JSON.stringify([regression(), S.images[S.role] || "", this.filter, this.text, this.collection, this.images.length,
      canEdit(), this.regRunning, !!this.regResult, this.loaded, !!this.error]);
    if (sig === this.sig) return;
    this.sig = sig;
    this.renderGrid();
    this.renderRegression();
  }

  visible() {
    const text = this.text.trim().toLowerCase();
    return this.images.filter((m) => {
      if (text && !String(m.filename || m.id).toLowerCase().includes(text)) return false;
      const lab = m.label || "";
      if (this.filter === "reg") return regressionLabel(m.id) !== "";
      if (this.filter === "ok") return lab === "ok";
      if (this.filter === "ng") return lab === "ng";
      if (this.filter === "none") return !lab;
      return true;
    });
  }

  pick(id) {
    if (!id || S.images[S.role] === id) return;
    S.images[S.role] = id;
    emit("image", id);
  }

  step(d) {
    const list = this.visible();
    if (!list.length) return;
    const i = list.findIndex((m) => m.id === S.images[S.role]);
    const next = i < 0 ? (d > 0 ? list[0] : list[list.length - 1]) : list[(i + d + list.length) % list.length];
    this.pick(next.id);
  }

  firstImage() {
    const r = regression();
    const ok = r.ok.map(sampleId).find((id) => S.libraryById[id]);
    return ok || (this.images[0] && this.images[0].id) || null;
  }

  renderGrid() {
    const ed = canEdit();
    const r = regression();
    this.info.textContent = this.loaded ? this.images.length + " image(s); regression set " + r.ok.length + " OK / " + r.ng.length + " NG" : "Loading...";
    if (this.error) {
      this.grid.replaceChildren(el("div", { class: "st-empty" }, "Could not load the image library: " + this.error.message));
      return;
    }
    if (this.loaded && !this.images.length) {
      this.grid.replaceChildren(el("div", { class: "st-empty", style: { gridColumn: "1 / -1" } },
        this.collection ? "This collection is empty." : "The image library is empty.", el("br"),
        "Import legacy images or upload good and bad part images on the ", el("a", { href: "/library" }, "Library page"),
        ", then come back to teach. Teaching needs several OK images and, ideally, a few NG images."));
      return;
    }
    const list = this.visible();
    if (!list.length) {
      this.grid.replaceChildren(el("div", { class: "st-empty", style: { gridColumn: "1 / -1" } }, "No image matches the filter."));
      return;
    }
    this.grid.replaceChildren(...list.map((m) => {
      const reg = regressionLabel(m.id);
      const mark = (label) => el("button", { class: "mark-btn" + (reg === label ? " on-" + label : ""), type: "button", disabled: !ed,
        title: reg === label ? "Remove from the " + label.toUpperCase() + " regression set" : "Add to the " + label.toUpperCase() + " regression set (must " + (label === "ok" ? "pass" : "fail") + ")",
        onclick: (e) => { e.stopPropagation(); setRegression(m.id, reg === label ? "" : label); } }, label.toUpperCase());
      return el("div", { class: "lib-item" + (S.images[S.role] === m.id ? " current" : ""), title: (m.filename || m.id) + (m.collection ? " - " + m.collection : ""),
        onclick: () => this.pick(m.id) },
        el("img", { src: thumbUrl(m.id), alt: "", loading: "lazy", draggable: "false" }),
        m.label ? el("span", { class: "lab" }, pill(m.label.toUpperCase(), m.label === "ok" ? "s-ok" : "s-ng", "Library label (hint only)")) : null,
        el("span", { class: "marks" }, mark("ok"), mark("ng")),
        el("div", { class: "cap" }, m.filename || m.id));
    }));
  }

  renderRegression() {
    const r = regression();
    this.regCount.textContent = "(" + r.ok.length + "/" + r.ng.length + ")";
    const h = this.regHost;
    const engine = S.boot.engine.run;
    const total = r.ok.length + r.ng.length;
    const runBtn = el("button", { class: "btn sm primary", type: "button", disabled: !engine || this.regRunning || !total,
      title: engine ? "Run the current (unsaved) program on every OK and NG image" : "No engine on this server",
      onclick: () => this.runSet() }, this.regRunning ? "Running..." : "Run set");
    const verifyBtn = el("button", { class: "btn sm", type: "button",
      title: "Formal verification of the SAVED revision by the program service; the result is recorded", onclick: () => emit("verify") }, "Verify (formal)");
    const rowsBy = {};
    if (this.regResult) for (const row of this.regResult.rows) rowsBy[row.expected + "|" + row.image_id] = row;
    const parts = [el("div", { class: "row gap-s wrap" }, runBtn, verifyBtn),
      el("p", { class: "pf-small" }, "OK images must pass and NG images must fail. Mark images with the OK / NG buttons on the thumbnails; the sets are saved with the program and used by Verify.")];
    if (this.orientationRole()) {
      parts.push(el("p", { class: "pf-small" }, "Orientation approval needs good captures at different placements, " +
        "plus separate Opposite hand and Wrong orientation NG captures. Set each challenge below."));
    }
    if (this.regResult) {
      parts.push(this.summary(this.regResult.summary));
      if (this.regCanon !== canonical(S.program)) parts.push(el("div", { class: "pf-small s-warn" }, "The program changed since this run; run the set again."));
    }
    for (const [label, list] of [["ok", r.ok], ["ng", r.ng]]) {
      parts.push(el("h4", { class: "pf-small", style: { margin: "6px 0 2px" } }, label.toUpperCase() + " set (" + list.length + ")"));
      parts.push(list.length ? el("div", { class: "reg-list" }, list.map((s) => this.regRow(s, label, rowsBy[label + "|" + sampleId(s)])))
        : el("div", { class: "pf-small faint" }, "empty"));
    }
    h.replaceChildren(...parts);
  }

  orientationRole() {
    const check = Object.values(S.program?.resources?.required_checks || {})
      .find((rule) => rule?.fixed_params?.orientation_required === true);
    return check?.camera_role;
  }

  orientationTag(sample) {
    const role = this.orientationRole();
    const id = typeof sample === "string" ? sample : sample?.[role];
    if (!id || !role) return null;
    const selected = S.program.resources.regression?.orientation_ng?.[id] || "";
    const select = el("select", { title: "Orientation challenge", "aria-label": "Orientation challenge",
      disabled: !canEdit(), onclick: (e) => e.stopPropagation(), onchange: (e) => {
        const kind = e.target.value;
        commit("classify orientation challenge", (p) => {
          const reg = p.resources.regression;
          const tags = { ...(reg.orientation_ng || {}) };
          if (kind) tags[id] = kind;
          else delete tags[id];
          reg.orientation_ng = tags;
        }, { rerun: false });
      } }, [["", "Other NG"], ["opposite_hand", "Opposite hand"], ["wrong_orientation", "Wrong orientation"]]
        .map(([value, text]) => el("option", { value }, text)));
    select.value = selected;
    return select;
  }

  regRow(sample, label, row) {
    const id = sampleId(sample);
    const m = S.libraryById[id];
    let res = null;
    if (row) {
      const title = row.error ? row.error : row.total_name + (row.first_fail ? ", first fail " + row.first_fail : "") +
        (row.worst ? ", worst margin " + Math.round(row.worst.margin_frac * 100) + "% (" + row.worst.tool_id + "." + row.worst.value + ")" : "");
      res = row.error ? pill("ERROR", "s-fault", title) : !row.pass ? pill(label === "ng" ? "ESCAPE" : "FAIL", "s-ng", title)
        : row.near ? pill("NEAR", "s-warn", "Correct verdict, but near a limit: " + title) : pill("PASS", "s-ok", title);
    }
    return el("div", { class: "reg-row" + (S.images[S.role] === id ? " current" : ""), title: m ? m.filename || id : id, onclick: () => this.pick(id) },
      el("img", { src: thumbUrl(id), alt: "", loading: "lazy" }),
      el("span", { class: "nm" }, m ? m.filename || id : id),
      el("span", { class: "row gap-s" }, res, label === "ng" ? this.orientationTag(sample) : null, canEdit() ? el("button", { class: "btn sm", type: "button", title: "Remove from the set",
        onclick: (e) => { e.stopPropagation(); setRegression(id, ""); } }, "x") : null));
  }

  summary(s) {
    return el("div", { class: "reg-summary" },
      pill(s.verdict, s.verdict === "PASS" ? "s-ok" : "s-ng"),
      el("span", {}, "OK " + s.ok_pass + "/" + s.ok_total), el("span", {}, "NG caught " + s.ng_caught + "/" + s.ng_total),
      s.escapes.length ? pill(s.escapes.length + " escape(s)", "s-ng", "NG images that pass: these defects would reach the customer") : null,
      s.false_rejects.length ? pill(s.false_rejects.length + " false reject(s)", "s-warn", "OK images that fail") : null,
      s.near.length ? pill(s.near.length + " near limit", "s-warn", "Correct verdict, but a judged value is within 10 % of its limit") : null,
      s.errors.length ? pill(s.errors.length + " error(s)", "s-fault") : null);
  }

  async runSet() {
    this.regRunning = true;
    this.refresh();
    const canon = canonical(S.program);
    try {
      this.regResult = await api("POST", "/api/studio/regression", { program: S.program });
      this.regCanon = canon;
    } catch (err) {
      // api() already showed the error with its corrective action
    } finally {
      this.regRunning = false;
      this.sig = "";
      this.refresh();
    }
  }
}
