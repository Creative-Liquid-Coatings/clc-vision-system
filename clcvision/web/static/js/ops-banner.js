// Disk-space banner on every page (lane OPS): shown while the station disk is low (warning) or almost full (critical:
// the station is NOT READY then). Checks every 60 s; quiet on any error.
const BOX_ID = "ops-banner";

async function check() {
  let data = null;
  try {
    const r = await fetch("/api/ops/banner", { headers: { Accept: "application/json" } });
    if (r.ok) data = await r.json();
  } catch (e) { data = null; }
  const main = document.getElementById("main");
  let box = document.getElementById(BOX_ID);
  if (!data || !main || data.level === "ok" || !data.level) { if (box) box.remove(); return; }
  if (!box) {
    box = document.createElement("div");
    box.id = BOX_ID;
    box.setAttribute("role", data.level === "critical" ? "alert" : "status");
    main.prepend(box);
  }
  box.className = "banner ops-banner " + (data.level === "critical" ? "ng" : "warn");
  box.replaceChildren();
  const t = document.createElement("div");
  const b = document.createElement("strong");
  b.textContent = data.text || "Disk space is low.";
  t.appendChild(b);
  if (data.action) { t.appendChild(document.createTextNode(" " + data.action + " ")); }
  if (data.href && location.pathname !== data.href) {
    const a = document.createElement("a");
    a.href = data.href;
    a.textContent = "Open Health";
    t.appendChild(a);
  }
  box.appendChild(t);
}

check();
setInterval(() => { if (!document.hidden) check(); }, 60000);
