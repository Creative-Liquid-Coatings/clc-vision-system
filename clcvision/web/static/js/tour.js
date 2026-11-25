// Guided tours (lane HELP, 2026-11-25): a small tour engine. Each step highlights one element of the screen with a
// short text and Back / Next / Skip. Finished and skipped tours are remembered per browser (localStorage); the help
// panel restarts them. Tour definitions: clcvision/help/content/tours.json (served in /api/help/index).
//   step = { selector, title, text, text_match?: "words the element's text must contain", before?: [{ click, text_match? }] }
// A step whose element is not on the screen (yet) is still shown, centred, with a short note - a tour never gets stuck.

const KEY = "clcv_help_v1";
export function helpState() {
  try { return JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch { return {}; }
}
export function saveHelpState(st) {
  try { localStorage.setItem(KEY, JSON.stringify(st)); } catch { /* private mode */ }
}

const visible = (n) => {
  if (!n || !n.isConnected) return false;
  const r = n.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  const cs = getComputedStyle(n);
  return cs.visibility !== "hidden" && cs.display !== "none";
};

/** The element a step points at: the first visible match of selector whose text contains text_match. */
export function findTarget(step) {
  let nodes;
  try { nodes = [...document.querySelectorAll(step.selector)]; } catch { return null; }
  if (step.text_match) {
    const want = step.text_match.toLowerCase();
    nodes = nodes.filter((n) => (n.textContent || "").toLowerCase().includes(want) || (n.getAttribute("aria-label") || "").toLowerCase().includes(want));
    // prefer the innermost match (a button, not the whole page that also contains the words)
    nodes = nodes.filter((n) => !nodes.some((m) => m !== n && n.contains(m)));
  }
  return nodes.find(visible) || nodes[0] || null;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitTarget(step, ms) {
  const end = Date.now() + ms;
  for (;;) {
    const t = findTarget(step);
    if ((t && visible(t)) || Date.now() > end) return t;
    await sleep(120);
  }
}
async function runBefore(step) {
  for (const act of step.before || []) {
    if (!act.click) continue;
    const t = await waitTarget({ selector: act.click, text_match: act.text_match }, 2000);
    if (t) { t.click(); await sleep(250); }
  }
}

/** For tests: resolve every step (running its 'before' clicks) and report which selectors exist on this page. */
export async function tourCheck(tour, waitMs = 6000) {
  const steps = [];
  const deadline = Date.now() + waitMs;
  for (let i = 0; i < tour.steps.length; i++) {
    const step = tour.steps[i];
    await runBefore(step);
    const t = await waitTarget(step, Math.max(300, deadline - Date.now()));
    steps.push({ i: i + 1, selector: step.selector, text_match: step.text_match || null, found: !!t, visible: visible(t) });
  }
  return { tour: tour.id, page: document.body.dataset.page, path: location.pathname, ok: steps.every((s) => s.found), steps };
}

let active = null;

export function tourActive() { return !!active; }

export function startTour(tour, opts = {}) {
  endTour(false);
  const root = document.createElement("div");
  root.id = "tour-root";
  root.innerHTML = '<div class="tour-block"></div>' +
    '<div class="tour-dim" data-d="t"></div><div class="tour-dim" data-d="b"></div><div class="tour-dim" data-d="l"></div><div class="tour-dim" data-d="r"></div>' +
    '<div class="tour-spot" hidden></div>' +
    '<div class="tour-pop" role="dialog" aria-modal="false" aria-live="polite">' +
    '<div class="tour-count"></div><h3 class="tour-title"></h3><p class="tour-text"></p><p class="tour-miss" hidden>This part is not on the screen right now.</p>' +
    '<div class="tour-btns"><button type="button" class="btn sm" data-t="skip">Skip tour</button><span class="spacer"></span>' +
    '<button type="button" class="btn sm" data-t="back">Back</button><button type="button" class="btn sm primary" data-t="next">Next</button></div></div>';
  document.body.append(root);
  active = { tour, i: 0, root, target: null, opts, seq: 0 };
  root.querySelector('[data-t="skip"]').addEventListener("click", () => endTour(true, "skipped"));
  root.querySelector('[data-t="back"]').addEventListener("click", () => go(active.i - 1));
  root.querySelector('[data-t="next"]').addEventListener("click", () => {
    if (active.i >= active.tour.steps.length - 1) endTour(true, "done"); else go(active.i + 1);
  });
  root.querySelector(".tour-block").addEventListener("click", () => root.querySelector('[data-t="next"]').focus());
  window.addEventListener("keydown", onKey, true);
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, true);
  go(0);
}

function onKey(ev) {
  if (!active) return;
  const k = ev.key;
  if (k === "Escape") endTour(true, "skipped");
  else if (k === "ArrowRight" || k === "PageDown") active.root.querySelector('[data-t="next"]').click();
  else if (k === "ArrowLeft" || k === "PageUp") { if (active.i > 0) go(active.i - 1); }
  else return;
  ev.preventDefault(); ev.stopPropagation(); ev.stopImmediatePropagation();     // the Run screen's arrow keys stay quiet
}

async function go(i) {
  if (!active) return;
  const { tour, root } = active;
  i = Math.max(0, Math.min(i, tour.steps.length - 1));
  active.i = i;
  const seq = ++active.seq;
  const step = tour.steps[i];
  root.querySelector(".tour-count").textContent = tour.title + " \u00b7 step " + (i + 1) + " of " + tour.steps.length;
  root.querySelector(".tour-title").textContent = step.title;
  root.querySelector(".tour-text").textContent = step.text;
  root.querySelector('[data-t="back"]').disabled = i === 0;
  root.querySelector('[data-t="next"]').textContent = i === tour.steps.length - 1 ? "Done" : "Next";
  root.dataset.step = String(i + 1);
  await runBefore(step);
  const target = await waitTarget(step, 2500);
  if (!active || seq !== active.seq) return;
  active.target = target && visible(target) ? target : null;
  root.querySelector(".tour-miss").hidden = !!active.target;
  if (active.target) {
    const r = active.target.getBoundingClientRect();
    if (r.top < 60 || r.bottom > window.innerHeight - 20 || r.left < 0 || r.right > window.innerWidth) active.target.scrollIntoView({ block: "center", inline: "nearest" });
  }
  place();
  root.querySelector('[data-t="next"]').focus({ preventScroll: true });
}

function place() {
  if (!active) return;
  const { root, target } = active;
  const spot = root.querySelector(".tour-spot"), pop = root.querySelector(".tour-pop");
  const vw = window.innerWidth, vh = window.innerHeight, pad = 6;
  const pw = Math.min(360, vw - 24);
  pop.style.width = pw + "px";
  const ph = pop.offsetHeight || 160;
  const dim = (d, l, t, wd, ht) => Object.assign(root.querySelector('.tour-dim[data-d="' + d + '"]').style,
    { left: l + "px", top: t + "px", width: Math.max(0, wd) + "px", height: Math.max(0, ht) + "px" });
  if (!target || !target.isConnected) {
    dim("t", 0, 0, vw, vh); dim("b", 0, 0, 0, 0); dim("l", 0, 0, 0, 0); dim("r", 0, 0, 0, 0);     // no target: dim it all
    spot.hidden = true;
    pop.style.left = Math.round((vw - pw) / 2) + "px"; pop.style.top = Math.round((vh - ph) / 2) + "px";
    pop.dataset.at = "centre";
    return;
  }
  const r = target.getBoundingClientRect();
  const x = Math.max(2, r.left - pad), y = Math.max(2, r.top - pad);
  const w = Math.min(vw - 4, r.right + pad) - x, hgt = Math.min(vh - 4, r.bottom + pad) - y;
  spot.hidden = false;
  Object.assign(spot.style, { left: x + "px", top: y + "px", width: w + "px", height: hgt + "px" });
  dim("t", 0, 0, vw, y); dim("b", 0, y + hgt, vw, vh - y - hgt);                         // four panes dim all but the target
  dim("l", 0, y, x, hgt); dim("r", x + w, y, vw - x - w, hgt);
  let left, top, at;
  if (y + hgt + 12 + ph < vh) { top = y + hgt + 12; left = r.left; at = "below"; }
  else if (y - 12 - ph > 0) { top = y - 12 - ph; left = r.left; at = "above"; }
  else if (x + w + 12 + pw < vw) { left = x + w + 12; top = r.top; at = "right"; }
  else if (x - 12 - pw > 0) { left = x - 12 - pw; top = r.top; at = "left"; }
  else { left = (vw - pw) / 2; top = vh - ph - 16; at = "inside"; }       // target fills the screen: dock at the bottom
  left = Math.max(12, Math.min(left, vw - pw - 12));
  top = Math.max(12, Math.min(top, vh - ph - 12));
  pop.style.left = Math.round(left) + "px"; pop.style.top = Math.round(top) + "px";
  pop.dataset.at = at;
}

export function endTour(remember = true, how = "done") {
  if (!active) return;
  const { tour, root } = active;
  window.removeEventListener("keydown", onKey, true);
  window.removeEventListener("resize", place);
  window.removeEventListener("scroll", place, true);
  root.remove();
  active = null;
  if (remember) {
    const st = helpState();
    st.done = { ...(st.done || {}), [tour.id]: { at: Date.now(), how } };
    saveHelpState(st);
  }
}
