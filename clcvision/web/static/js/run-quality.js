import { api, el } from "/static/js/common.js";
import { act, button, can } from "/static/js/ui.js";

const fields = { job: "Job", lot: "Lot", cell: "Cell", cavity: "Cavity", shift: "Shift" };
let lastKey;
let generation = 0;

export async function refreshQuality(key, force = false) {
  const panel = document.getElementById("run-quality");
  if (!panel || (!force && key === lastKey)) return;
  lastKey = key;
  const request = ++generation;
  try {
    const data = await api("GET", "/api/quality", undefined, { quiet: true });
    if (request !== generation || !data.available) return;
    panel.hidden = !can("technician") && !data.alerts.length;
    panel.open = panel.open || data.alerts.some((a) => !a.response);
    const summary = el("summary", {}, data.alerts.length
      ? (data.is_test ? "Test quality advisories" : "Quality advisories") + " (" + data.alerts.length + ")"
      : "Batch and quality");
    const cards = data.alerts.map((a) => {
      const note = el("input", { type: "text", maxlength: 300, placeholder: "Action taken", "aria-label": "Action taken for " + a.check });
      return el("div", { class: "run-advisory" },
        el("strong", {}, a.check + " · " + a.count + " consecutive"),
        el("div", { class: "small" }, a.action),
        el("a", { href: "/results/" + a.inspection_id, class: "small" }, "Open evidence"),
        a.response ? el("div", { class: "small muted" }, a.response.by + ": " + a.response.note)
          : can("technician") ? el("form", { class: "row gap-s", onsubmit: async (event) => {
              event.preventDefault();
              if (await act(event.submitter, () => api("POST", "/api/quality/response", { id: a.id, note: note.value })))
                refreshQuality(key, true);
            } }, note, el("button", { type: "submit", class: "btn sm" }, "Record response")) : null);
    });
    const inputs = Object.entries(fields).map(([name, label]) => [name, label, el("input", {
      type: "text", value: data.context[name] || "", maxlength: 80,
    })]);
    const batch = can("technician") ? el("div", { class: "run-batch" },
      inputs.map(([, label, input]) => el("label", { class: "f small" }, label, input)),
      button("Save batch", async (e, b) => {
        const context = Object.fromEntries(inputs.map(([name, , input]) => [name, input.value]));
        if (await act(b, () => api("PUT", "/api/quality/context", context), "Batch saved for future triggers"))
          refreshQuality(key, true);
      }, { kind: "sm" })) : null;
    // Do not throw away edits when a PLC trigger completes while the operator is typing.
    if (!force && panel.contains(document.activeElement) && document.activeElement.matches("input")) {
      panel.addEventListener("focusout", () => setTimeout(() => refreshQuality(key), 0), { once: true });
      lastKey = undefined;
      return;
    }
    panel.replaceChildren(summary, ...cards, batch || document.createTextNode(""));
  } catch {
    if (request === generation) lastKey = undefined; // retry after the next status update
  }
}
