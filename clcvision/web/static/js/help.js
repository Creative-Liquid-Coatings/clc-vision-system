// Built-in help (lane HELP, 2026-11-25). Loaded on every page from shell.html, after shell.js.
// - "?" icons: helpIcon(topic, entry) / withHelp(node, topic, entry) for setting renderers (Studio parameters, camera
//   settings). Hover or focus shows the one-sentence tip; "More" (or a click) opens the help panel at that entry.
// - Help panel (slides in from the right): this screen's topic, search over every topic (client-side index), guided
//   tours. Opened by the ? button in the top bar or F1 (F1 over a setting opens that setting's help).
// - Guided tours (tour.js): the first visit of each role offers its tour; ?clcv_tour=<id> starts one after navigation;
//   ?clcv_tourcheck=<id> resolves every step selector and writes the result into the page (tests/test_help_tours.py).
// Content: clcvision/help/content (GET /api/help/index, ETag-cached).
import { startTour, tourCheck, helpState, saveHelpState } from "/static/js/tour.js";

const ROLE = document.body.dataset.role || "operator";
const PAGE = document.body.dataset.page || "";
const SNAPSHOT = sessionStorage.getItem("clcv_snapshot") === "1";
let indexPromise = null;
let IDX = null;            // {topics, byId, pages, tours, anchors}

export function loadHelpIndex() {
  if (!indexPromise) {
    indexPromise = fetch("/api/help/index", { credentials: "same-origin" })
      .then((r) => { if (!r.ok) throw new Error("help index " + r.status); return r.json(); })
      .then((data) => {
        const byId = new Map(data.topics.map((t) => [t.id, t]));
        for (const t of data.topics) {
          t.entryMap = new Map(t.entries.map((e) => [e.name, e]));
          if (!t.text) t.text = [t.title, t.tip, t.keywords.join(" "), (t.html || "").replace(/<[^>]+>/g, " ").replace(/&[a-z#0-9]+;/g, " ")].join(" ");
        }
        IDX = { ...data, byId };
        return IDX;
      })
      .catch((err) => { indexPromise = null; throw err; });
  }
  return indexPromise;
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// QA3: replaceChildren() writes a null entry as the text "null" (seen in every help topic without a tour)
// QA4: search results showed "[[Space]]" raw; a tip's [[Key]] becomes a key cap like on the topic pages
const tipKids = (s) => String(s ?? "").split(/\[\[([^\]]+)\]\]/).map((p, i) => (i % 2 ? h("kbd", {}, p) : p)).filter((p) => p !== "");
function put(node, ...kids) { node.replaceChildren(...kids.filter((k) => k !== null && k !== undefined && k !== false)); }

function h(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v; else if (k === "html") n.innerHTML = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null) n.append(k.nodeType ? k : document.createTextNode(String(k)));
  return n;
}

// ------------------------------------------------------------------------------------------------ "?" icons
/** A small "?" button for a setting. textContent stays empty (the ? is drawn by CSS) so label texts do not change. */
export function helpIcon(topic, entry, label) {
  return h("button", { type: "button", class: "hq", "data-help-topic": topic, "data-help-entry": entry || null,
    "aria-label": "Help: " + (label || entry || topic), tabindex: "0" });
}

/** Put a "?" after the label text of a rendered setting row (label.f, .ctl-name, label.pf-check ...); returns node. */
export function withHelp(node, topic, entry) {
  try {
    if (!node || !node.querySelector) return node;
    const host = node.querySelector(".ctl-name") || (node.matches("label") ? node : node.querySelector("label")) || node;
    const icon = helpIcon(topic, entry);
    const first = host.firstChild;
    if (!first || (first.nodeType === 1 && /^(INPUT|SELECT|TEXTAREA)$/.test(first.tagName))) host.append(icon);
    else if (first.nodeType === 3) {          // bare label text (Studio label.f is a grid): keep text and ? on one line
      const wrap = document.createElement("span");
      wrap.className = "hq-l";
      first.replaceWith(wrap);
      wrap.append(first, icon);
    } else first.after(icon);
  } catch (err) { console.warn("help icon", err); }
  return node;
}

let pop = null, popFor = null, popTimer = 0, popPinned = false;
function ensurePop() {
  if (pop) return pop;
  pop = h("div", { id: "help-pop", class: "help-pop", role: "tooltip", hidden: true });
  pop.addEventListener("mouseenter", () => clearTimeout(popTimer));
  pop.addEventListener("mouseleave", () => { if (!popPinned) hidePopSoon(); });
  document.body.append(pop);
  return pop;
}
function hidePop() { if (pop) pop.hidden = true; popFor = null; popPinned = false; }
function hidePopSoon() { clearTimeout(popTimer); popTimer = setTimeout(hidePop, 250); }

async function showPop(icon, pinned) {
  clearTimeout(popTimer);
  const topicId = icon.dataset.helpTopic, entry = icon.dataset.helpEntry || "";
  ensurePop();
  popFor = icon; popPinned = !!pinned;
  pop.innerHTML = '<span class="muted">Loading help...</span>';
  pop.hidden = false; placePop(icon);
  let idx;
  try { idx = await loadHelpIndex(); } catch { pop.textContent = "Help is not available right now."; return; }
  if (popFor !== icon) return;
  const t = idx.byId.get(topicId);
  const e = t && entry ? t.entryMap.get(entry) : null;
  const title = e ? e.name : (t ? t.title : topicId);
  const tip = e ? e.tip : (t ? t.tip : "No help text for this setting yet.");
  pop.replaceChildren(
    h("b", {}, title), h("p", {}, tip),
    h("button", { type: "button", class: "btn sm", onclick: () => { hidePop(); openHelp(topicId, e ? e.anchor : null); } }, "More"));
  placePop(icon);
}
function placePop(icon) {
  const r = icon.getBoundingClientRect(), pw = Math.min(320, window.innerWidth - 16);
  pop.style.maxWidth = pw + "px";
  const ph = pop.offsetHeight || 80;
  let left = Math.min(Math.max(8, r.left - 12), window.innerWidth - pw - 8);
  let top = r.bottom + 6;
  if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - ph - 6);
  pop.style.left = left + "px"; pop.style.top = top + "px";
}

document.addEventListener("mouseover", (ev) => {
  const icon = ev.target.closest && ev.target.closest(".hq");
  if (icon && icon !== popFor) { clearTimeout(popTimer); popTimer = setTimeout(() => showPop(icon, false), 120); }
  else if (!icon && popFor && !popPinned && !(pop && pop.contains(ev.target))) hidePopSoon();
});
document.addEventListener("focusin", (ev) => { if (ev.target.classList && ev.target.classList.contains("hq")) showPop(ev.target, false); });
document.addEventListener("click", (ev) => {
  const icon = ev.target.closest && ev.target.closest(".hq");
  if (icon) {
    ev.preventDefault(); ev.stopPropagation();          // never toggles the checkbox or focuses the input of its label
    if (popFor === icon && popPinned) hidePop(); else showPop(icon, true);
    return;
  }
  if (pop && !pop.hidden && !pop.contains(ev.target)) hidePop();
  const link = ev.target.closest && ev.target.closest("a[data-help-topic]");
  if (link && panel && panel.contains(link)) { ev.preventDefault(); openHelp(link.dataset.helpTopic, link.dataset.helpAnchor || null); }
}, true);

// ------------------------------------------------------------------------------------------------ help panel
let panel = null, panelBody = null, panelSearch = null, panelTopic = null;

/** The topic of the screen we are on: a path rule (Studio, result record, why) wins over the page key. */
export function currentTopicId(idx) {
  for (const t of idx.topics) {
    if (t.match) { try { if (new RegExp(t.match).test(location.pathname)) return t.id; } catch { /* bad rule */ } }
  }
  return idx.pages[PAGE] || "page.help";
}

function ensurePanel() {
  if (panel) return panel;
  panelSearch = h("input", { type: "search", class: "help-search", placeholder: "Search help (words, settings, tools)", "aria-label": "Search help" });
  panelSearch.addEventListener("input", () => renderSearch(panelSearch.value));
  panelBody = h("div", { class: "help-body", tabindex: "-1" });
  panel = h("aside", { id: "help-panel", class: "help-panel", role: "dialog", "aria-label": "Help", "aria-modal": "false", hidden: true },
    h("div", { class: "help-head" },
      h("strong", {}, "Help"),
      h("div", { class: "help-tabs", role: "tablist" },
        h("button", { type: "button", class: "btn sm", "data-ht": "page", onclick: () => openHelp() }, "This screen"),
        h("button", { type: "button", class: "btn sm", "data-ht": "tours", onclick: () => renderTours() }, "Tours"),
        h("a", { class: "btn sm", href: "/help", "data-ht": "all" }, "All topics")),
      h("button", { type: "button", class: "help-x", "aria-label": "Close help", title: "Close (Esc)", onclick: closeHelp }, "\u00d7")),
    h("div", { class: "help-searchrow" }, panelSearch),
    panelBody);
  // preventDefault: Escape in the search box would otherwise clear it, and the input event would re-open the panel
  panel.addEventListener("keydown", (ev) => { if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeHelp(); } });
  document.body.append(panel);
  return panel;
}
function setTab(name) { for (const b of panel.querySelectorAll("[data-ht]")) b.classList.toggle("on", b.dataset.ht === name); }

export function closeHelp() {
  if (!panel || panel.hidden) return;
  panel.classList.remove("open");
  setTimeout(() => { if (!panel.classList.contains("open")) panel.hidden = true; }, 180);
  document.getElementById("tb-help")?.setAttribute("aria-expanded", "false");
}
export function helpIsOpen() { return !!panel && !panel.hidden && panel.classList.contains("open"); }

export async function openHelp(topicId, anchor) {
  ensurePanel();
  panel.hidden = false;
  requestAnimationFrame(() => panel.classList.add("open"));
  document.getElementById("tb-help")?.setAttribute("aria-expanded", "true");
  let idx;
  try { idx = await loadHelpIndex(); } catch { panelBody.textContent = "Help could not be loaded. Is the station running?"; return; }
  const id = topicId || currentTopicId(idx);
  renderTopic(idx.byId.get(id) || idx.byId.get("page.help"), anchor);
  if (!panel.contains(document.activeElement)) panelBody.focus({ preventScroll: true });   // keyboard users land in the panel
  setTab(topicId && topicId !== currentTopicId(idx) ? "" : "page");
}

function renderTopic(t, anchor) {
  panelTopic = t ? t.id : null;
  panelSearch.value = "";
  if (!t) { panelBody.textContent = "No help for this yet."; return; }
  const tours = (IDX.tours || []).filter((tr) => tr.topic === t.id);
  put(panelBody,
    h("div", { class: "help-kind" }, kindLabel(t.kind)),
    h("h2", {}, t.title),
    h("p", { class: "help-lead" }, t.tip),
    tours.length ? h("div", { class: "help-tourline" }, ...tours.map((tr) => h("button", { type: "button", class: "btn sm primary", onclick: () => launchTour(tr) }, "Tour: " + tr.title))) : null,
    h("div", { class: "help-md", html: t.html }),
    h("p", { class: "help-foot" }, h("a", { href: "/help?topic=" + encodeURIComponent(t.id) }, "Open on the help page")));
  panelBody.scrollTop = 0;
  if (anchor) {
    const target = panelBody.querySelector("#" + CSS.escape(anchor));
    if (target) { target.scrollIntoView({ block: "start" }); target.classList.add("help-flash"); setTimeout(() => target.classList.remove("help-flash"), 1600); }
  }
}
const kindLabel = (k) => ({ page: "Screen", tool: "Tool", camera: "Camera", feature: "Feature", glossary: "Glossary" }[k] || k);

// ------------------------------------------------------------------------------------------------ search
/** Client-side search: every word must appear; title and entry names weigh most. */
export function searchHelp(idx, query, limit = 20) {
  const words = String(query || "").toLowerCase().split(/[^a-z0-9\u00c0-\u024f.*/]+/).filter((w) => w.length > 0);
  if (!words.length) return [];
  const hits = [];
  for (const t of idx.topics) {
    const title = t.title.toLowerCase(), tip = t.tip.toLowerCase(), kw = t.keywords.join(" ").toLowerCase(), text = t.text.toLowerCase();
    let score = 0, all = true;
    for (const w of words) {
      let s = 0;
      if (title.includes(w)) s += title.startsWith(w) ? 12 : 8;
      if (kw.includes(w)) s += 5;
      if (tip.includes(w)) s += 3;
      if (text.includes(w)) s += 1;
      if (!s) { all = false; break; }
      score += s;
    }
    if (all) hits.push({ topic: t, entry: null, score: score + (t.kind === "page" ? 1 : 0) });
    for (const e of t.entries) {
      const name = e.name.toLowerCase(), etip = e.tip.toLowerCase();
      let es = 0, eall = true;
      for (const w of words) {
        let s = 0;
        if (name.includes(w)) s += name === w ? 14 : 9;
        if (etip.includes(w)) s += 3;
        if (!s && (title.includes(w) || kw.includes(w))) s += 1;
        if (!s) { eall = false; break; }
        es += s;
      }
      if (eall) hits.push({ topic: t, entry: e, score: es });
    }
  }
  hits.sort((a, b) => b.score - a.score || a.topic.title.localeCompare(b.topic.title));
  return hits.slice(0, limit);
}

function renderSearch(q) {
  if (!IDX) return;
  if (!q.trim()) { if (helpIsOpen()) { renderTopic(IDX.byId.get(panelTopic) || IDX.byId.get("page.help")); setTab("page"); } return; }
  setTab("");
  const hits = searchHelp(IDX, q, 25);
  put(panelBody,
    h("div", { class: "help-kind" }, hits.length ? hits.length + " results" : "No results"),
    h("ul", { class: "help-results" }, ...hits.map((hit) => h("li", {},
      h("button", { type: "button", onclick: () => renderTopic(hit.topic, hit.entry ? hit.entry.anchor : null) },
        h("b", {}, hit.entry ? hit.entry.name : hit.topic.title),
        h("small", {}, hit.entry ? " \u2014 " + hit.topic.title : " \u2014 " + kindLabel(hit.topic.kind)),
        h("span", {}, tipKids(hit.entry ? hit.entry.tip : hit.topic.tip)))))),
    hits.length ? null : h("p", { class: "muted" }, "Try other words, or open the glossary."));
}

// ------------------------------------------------------------------------------------------------ tours
// The server marks tours of pages that are not on this build yet (requires: route / static) as not available.
async function tourAvailable(tour) { return tour.available !== false; }

async function resolvePath(path) {
  if (!path.includes("{active}")) return path;
  try {
    const r = await fetch("/api/programs", { credentials: "same-origin" });
    const data = await r.json();
    const list = Array.isArray(data) ? data : (data.programs || data.items || []);
    const num = (p) => p.number ?? p.no ?? p.program_number ?? p.program;
    const pick = list.find((p) => /active/i.test(String(p.state || p.status || ""))) || list[0];
    if (pick && num(pick) != null) return path.replace("{active}", String(num(pick)));
  } catch { /* fall through */ }
  return "/programs";
}

function onTourPage(tour, path) {
  const want = String(path || "").split("?")[0];
  const t = IDX && IDX.byId.get(tour.topic);
  if (t && t.match) { try { if (new RegExp(t.match).test(location.pathname)) return true; } catch { /* below */ } }
  // QA3: two screens can share a nav page ("Build a full program" sits under Programs): a concrete tour path decides,
  // else the tour started on the Programs list with every step "not on the screen right now".
  if (want && !String(tour.path || "").includes("{")) return location.pathname === want;
  if (tour.page === PAGE) return true;
  return location.pathname === want;
}

export async function launchTour(tour) {
  closeHelp();
  const path = await resolvePath(tour.path);
  if (!onTourPage(tour, path)) {
    location.href = path + (path.includes("?") ? "&" : "?") + "clcv_tour=" + encodeURIComponent(tour.id);
    return;
  }
  startTour(tour, { openHelp });
}

async function renderTours() {
  ensurePanel();
  const idx = await loadHelpIndex();
  setTab("tours");
  const st = helpState();
  const rows = [];
  for (const tour of idx.tours) {
    const ok = await tourAvailable(tour);
    const done = st.done && st.done[tour.id];
    rows.push(h("li", { class: ok ? "" : "off" },
      h("div", {}, h("b", {}, tour.title), " ", h("small", { class: "muted" }, roleName(tour.role) + " \u00b7 " + tour.steps.length + " steps" + (done ? " \u00b7 done" : ""))),
      h("p", {}, tour.summary || ""),
      ok ? h("button", { type: "button", class: "btn sm" + (tour.role === ROLE ? " primary" : ""), onclick: () => launchTour(tour) }, done ? "Restart" : "Start")
         : h("small", { class: "muted" }, "Not on this station yet.")));
  }
  panelBody.replaceChildren(h("div", { class: "help-kind" }, "Guided tours"), h("ul", { class: "help-tours" }, ...rows),
    h("p", {}, h("button", { type: "button", class: "btn sm", onclick: () => { saveHelpState({ done: {}, offered: {} }); renderTours(); } }, "Forget finished tours"),
      " ", h("small", { class: "muted" }, "Offers each role's tour again on its next visit.")));
}
const roleName = (r) => ({ operator: "Operator", technician: "Technician", engineer: "Engineer", quality: "Quality", admin: "Admin" }[r] || r);

// First visit of a role on this browser: offer that role's tour once (never in snapshot mode, kiosk or the lock screen).
async function maybeOffer() {
  if (SNAPSHOT || document.documentElement.getAttribute("data-kiosk") === "1" || document.body.dataset.locked) return;
  if (PAGE === "help" || sessionStorage.getItem("clcv_help_later") === ROLE) return;
  const st = helpState();
  if (st.offered && st.offered[ROLE]) return;
  const idx = await loadHelpIndex();
  let tour = null;
  for (const t of idx.tours) if ((t.offer_for || []).includes(ROLE) && await tourAvailable(t)) { tour = t; break; }
  if (!tour) return;
  const mark = () => { const s = helpState(); s.offered = { ...(s.offered || {}), [ROLE]: Date.now() }; saveHelpState(s); };
  const card = h("div", { id: "help-offer", class: "help-offer", role: "dialog", "aria-label": "Guided tour" },
    h("b", {}, "New here? Take the tour: " + tour.title),
    h("p", {}, tour.summary + " (" + tour.steps.length + " short steps)"),
    h("div", { class: "row gap-s" },
      h("button", { type: "button", class: "btn primary", onclick: () => { mark(); card.remove(); launchTour(tour); } }, "Start tour"),
      h("button", { type: "button", class: "btn", onclick: () => { sessionStorage.setItem("clcv_help_later", ROLE); card.remove(); } }, "Later"),
      h("button", { type: "button", class: "btn", onclick: () => { mark(); card.remove(); } }, "No thanks")),
    h("small", { class: "muted" }, "Tours are always in Help (? or F1)."));
  document.body.append(card);
}

// ------------------------------------------------------------------------------------------------ F1 and the ? button
let lastPointerTarget = null;
document.addEventListener("pointermove", (ev) => { lastPointerTarget = ev.target; }, { passive: true });

/** Topic for the element under the mouse (or focused): an explicit ? icon / data-help-topic, then the anchors. */
function contextTopic(idx) {
  for (const start of [lastPointerTarget, document.activeElement]) {
    if (!start || !start.closest || (panel && panel.contains(start))) continue;
    const row = start.closest("[data-help-topic]") || start.closest("label, .ctl-row, .ctl")?.querySelector(".hq");
    if (row && row.dataset.helpTopic) {
      const t = idx.byId.get(row.dataset.helpTopic);
      const e = t && row.dataset.helpEntry ? t.entryMap.get(row.dataset.helpEntry) : null;
      return { id: row.dataset.helpTopic, anchor: e ? e.anchor : null };
    }
    for (const a of idx.anchors || []) {
      try { if (start.closest(a.selector)) { const [id, anchor] = a.topic.split("#"); return { id, anchor: anchor || null }; } } catch { /* bad selector */ }
    }
  }
  return null;
}

document.addEventListener("keydown", async (ev) => {
  if (ev.key === "Escape" && helpIsOpen() && !document.getElementById("tour-root") && !document.querySelector("dialog[open]")) {
    if (pop && !pop.hidden) hidePop();
    closeHelp();                      // Escape closes the panel wherever the focus is; the page still sees the key
    return;
  }
  if (ev.key !== "F1" || ev.ctrlKey || ev.altKey || ev.metaKey) return;
  ev.preventDefault();
  if (helpIsOpen()) { closeHelp(); return; }
  let idx;
  try { idx = await loadHelpIndex(); } catch { openHelp(); return; }
  const ctx = contextTopic(idx);
  openHelp(ctx ? ctx.id : null, ctx ? ctx.anchor : null);
}, true);

document.getElementById("tb-help")?.addEventListener("click", () => { if (helpIsOpen()) closeHelp(); else openHelp(); });

// ------------------------------------------------------------------------------------------------ start-up
window.clcvHelp = { open: openHelp, close: closeHelp, load: loadHelpIndex, search: (q) => IDX && searchHelp(IDX, q), tours: renderTours, launchTour };

(async function boot() {
  const q = new URLSearchParams(location.search);
  const check = q.get("clcv_tourcheck"), start = q.get("clcv_tour");
  if (check || start) {
    let idx;
    try { idx = await loadHelpIndex(); } catch { return; }
    const tour = idx.tours.find((t) => t.id === (check || start));
    if (check) {
      const result = tour ? await tourCheck(tour) : { tour: check, error: "unknown tour" };
      const out = h("script", { type: "application/json", id: "clcv-tourcheck" });
      out.textContent = JSON.stringify(result);
      document.body.append(out);
      return;
    }
    // QA4 (QA3 p4): /programs?clcv_tour=auto-program stayed on Programs with every step "not on this screen": go to
    // the tour's own page first (once: only when that page is another path)
    if (tour) {
      const path = await resolvePath(tour.path);
      if (!onTourPage(tour, path) && path.split("?")[0] !== location.pathname) {
        location.replace(path + (path.includes("?") ? "&" : "?") + "clcv_tour=" + encodeURIComponent(tour.id));
        return;
      }
    }
    q.delete("clcv_tour");
    history.replaceState(null, "", location.pathname + (q.toString() ? "?" + q : "") + location.hash);
    if (tour) startTour(tour, { openHelp });
    return;
  }
  if (!SNAPSHOT) setTimeout(() => { maybeOffer().catch(() => {}); }, 1200);
})();

// ------------------------------------------------------------------------------------------------ the /help page
const GROUPS = [["page", "Screens"], ["feature", "Features"], ["tool", "Tools"], ["camera", "Camera"], ["glossary", "Glossary"]];

async function helpPage() {
  const list = document.getElementById("help-list"), main = document.getElementById("help-main"), q = document.getElementById("help-q");
  if (!list || !main) return;
  let idx;
  try { idx = await loadHelpIndex(); } catch { list.textContent = "Help could not be loaded."; return; }
  const link = (t) => h("a", { href: "?topic=" + encodeURIComponent(t.id), "data-topic": t.id }, t.title);
  const drawList = () => list.replaceChildren(
    h("ul", {}, h("li", {}, h("a", { href: "?", "data-topic": "" }, "Start: guided tours"))),
    ...GROUPS.map(([kind, label]) => {
      const ts = idx.topics.filter((t) => t.kind === kind);
      return ts.length ? [h("h3", {}, label), h("ul", {}, ...ts.map((t) => h("li", {}, link(t))))] : [];
    }).flat());
  const mark = (id) => { for (const a of list.querySelectorAll("a[data-topic]")) a.classList.toggle("on", a.dataset.topic === id); };

  const showHome = async () => {
    const st = helpState();
    const cards = [];
    for (const tour of idx.tours) {
      const ok = await tourAvailable(tour);
      cards.push(h("div", { class: "help-tourcard" + (ok ? "" : " off") },
        h("b", {}, tour.title), h("div", { class: "muted small" }, roleName(tour.role) + " \u00b7 " + tour.steps.length + " steps" + (st.done && st.done[tour.id] ? " \u00b7 done" : "")),
        h("p", {}, tour.summary || ""),
        ok ? h("button", { type: "button", class: "btn sm" + (tour.role === ROLE ? " primary" : ""), "data-tour": tour.id, onclick: () => launchTour(tour) }, "Start tour")
           : h("small", { class: "muted" }, "Not on this station yet.")));
    }
    main.replaceChildren(h("h1", {}, "Guided tours"), h("p", { class: "muted" }, "Short walk-throughs that point at each part of a screen. Your role's tour is highlighted."),
      h("div", { class: "help-tourgrid" }, ...cards),
      h("h2", {}, "How to get help"),
      h("div", { class: "help-md", html: (idx.byId.get("page.help") || { html: "" }).html }));
    mark("");
  };
  const showTopic = (id, anchor) => {
    const t = idx.byId.get(id);
    if (!t) { showHome(); return; }
    const tours = idx.tours.filter((tr) => tr.topic === t.id);
    put(main, h("div", { class: "help-kind" }, kindLabel(t.kind)), h("h1", {}, t.title), h("p", { class: "help-lead" }, t.tip),
      tours.length ? h("div", { class: "help-tourline" }, ...tours.map((tr) => h("button", { type: "button", class: "btn sm primary", onclick: () => launchTour(tr) }, "Tour: " + tr.title))) : null,
      t.path && t.kind === "page" ? h("p", {}, h("a", { href: t.path }, "Go to this screen")) : null,
      h("div", { class: "help-md", html: t.html }));
    mark(id);
    const target = anchor && main.querySelector("#" + CSS.escape(anchor));
    if (target) { target.scrollIntoView({ block: "start" }); target.classList.add("help-flash"); } else window.scrollTo(0, 0);
  };
  const showSearch = (text) => {
    const hits = searchHelp(idx, text, 40);
    main.replaceChildren(h("h1", {}, "Search: " + text),
      h("p", { class: "muted" }, hits.length ? hits.length + " results" : "No results. Try other words, or open the glossary."),   // QA4 (QA4-C p11)
      h("ul", { class: "help-results" }, ...hits.map((hit) => h("li", {}, h("button", { type: "button", onclick: () => go(hit.topic.id, hit.entry ? hit.entry.anchor : null) },
        h("b", {}, hit.entry ? hit.entry.name : hit.topic.title), h("small", {}, " \u2014 " + (hit.entry ? hit.topic.title : kindLabel(hit.topic.kind))),
        h("span", {}, tipKids(hit.entry ? hit.entry.tip : hit.topic.tip)))))));
    mark(null);
  };
  const go = (id, anchor, push = true) => {
    const url = id ? "?topic=" + encodeURIComponent(id) + (anchor ? "#" + anchor : "") : location.pathname;
    if (push) history.pushState({ id, anchor }, "", url);
    if (id) showTopic(id, anchor); else showHome();
  };
  drawList();
  list.addEventListener("click", (ev) => { const a = ev.target.closest("a[data-topic]"); if (a) { ev.preventDefault(); q.value = ""; go(a.dataset.topic || null, null); } });
  main.addEventListener("click", (ev) => { const a = ev.target.closest("a[data-help-topic]"); if (a) { ev.preventDefault(); go(a.dataset.helpTopic, a.dataset.helpAnchor || null); } });
  let qt = 0;
  q.addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(() => { if (q.value.trim()) showSearch(q.value.trim()); else go(null, null, false); }, 120); });
  window.addEventListener("popstate", () => { const s = new URLSearchParams(location.search); const id = s.get("topic"); if (id) showTopic(id, location.hash.slice(1) || null); else showHome(); });
  const s = new URLSearchParams(location.search);
  if (s.get("q")) { q.value = s.get("q"); showSearch(s.get("q")); }
  else if (s.get("topic")) showTopic(s.get("topic"), location.hash.slice(1) || null);
  else showHome();
}
if (PAGE === "help") helpPage();
