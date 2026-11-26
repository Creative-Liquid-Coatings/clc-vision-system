"""Lane TIDYA: Keep these pictures (pin), favicon, fake challenge window, app confirm boxes."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "clcvision" / "web" / "static" / "js"


def _hdr(role: str) -> dict[str, str]:
    return {"Cookie": f"clcv_user=Ann%7C{role}"}


def test_result_detail_says_whether_pictures_are_kept_and_pin_flips_it(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    c = TestClient(create_app(ctx, version="t"))
    rid = c.get("/api/results?limit=1", headers=_hdr("technician")).json()["items"][0]["id"]
    d = c.get(f"/api/results/{rid}", headers=_hdr("technician")).json()
    assert "pinned" in d
    if d["pinned"] is None:          # no operations part in this context: the flag is simply unknown
        return
    assert d["pinned"] is False
    r = c.post("/api/ops/retention/pin", headers=_hdr("technician"), json={"inspection_id": rid, "pinned": True})
    assert r.status_code == 200 and r.json()["pinned"] is True
    assert c.get(f"/api/results/{rid}", headers=_hdr("operator")).json()["pinned"] is True
    assert c.post("/api/ops/retention/pin", headers=_hdr("operator"), json={"inspection_id": rid}).status_code == 403


def test_result_page_has_the_keep_button():
    js = (JS / "page-result.js").read_text(encoding="utf-8")
    assert '"/api/ops/retention/pin"' in js and "Keep these pictures" in js and 'needRole("technician")' in js


def test_favicon_ico_is_not_a_404():
    c = TestClient(create_app(build_fake_context(), version="t"))
    r = c.get("/favicon.ico", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/static/img/favicon.png"
    assert c.get("/favicon.ico").status_code == 200


def test_fake_challenge_good_part_alone_does_not_restart_the_window():
    ctx = build_fake_context()
    ch = ctx.challenges
    before = ch.status() if hasattr(ch, "status") else None
    last = ch._last_pass
    assert last is not None and not ch.required()[0]
    prog = ctx.programs.active()
    spec = prog.challenge_parts[0]
    import datetime as dt
    from clcvision.web.fakes import CHALLENGE_DEFECTS
    at = dt.datetime.now(dt.timezone.utc)
    r = ch.station.make(prog, 3999, at, defect=CHALLENGE_DEFECTS[spec.id], source="challenge", challenge=spec)
    ch._record(prog, spec, "q.user", r, at)
    assert ch._last_pass == last, "one good challenge part outside a due window must not stamp a new full pass"
    del before


def test_no_native_confirm_left_in_programs_and_challenge():
    for page in ("page-programs.js", "page-challenge.js"):
        src = (JS / page).read_text(encoding="utf-8")
        assert "confirmBox(" in src and "!confirm(" not in src, page


def test_fake_demo_program_uses_real_engine_tool_types_where_it_can():
    from clcvision.engine import catalog
    from clcvision.web.fakes import demo_program
    real = {t["type"] for t in catalog.tool_types()}
    types = {t.id: t.type for t in demo_program().tools}
    assert types["locator"] == "locate.pattern" and types["brightness"] == "quality.image"
    assert {v for k, v in types.items() if k != "color"} <= real


def test_studio_parameter_labels_and_limits_table_fit():
    tools = (ROOT / "clcvision" / "web" / "static" / "studio" / "tools.js").read_text(encoding="utf-8")
    assert "export function plainParam" in tools and "p.label || plainParam(p.name)" in tools
    css = (ROOT / "clcvision" / "web" / "static" / "studio" / "studio.css").read_text(encoding="utf-8")
    assert ".pf-limits:not(.pf-reasons) { table-layout: fixed; }" in css


def test_run_program_picker_keeps_the_short_lock_word_whole():
    css = (ROOT / "clcvision" / "web" / "static" / "css" / "shell.css").read_text(encoding="utf-8")
    assert ".run-bar .rb-pickwhy.lock, .run-bar .rb-pickwhy.short { flex: none; overflow: visible; }" in css
    assert '" short" : "") : " lock")' in (JS / "page-run.js").read_text(encoding="utf-8")


def test_plc_cards_share_the_width_and_setup_live_backs_off():
    css = (ROOT / "clcvision" / "web" / "static" / "css" / "shell.css").read_text(encoding="utf-8")
    assert ".page-plc .grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in css
    setup = (JS / "page-setup.js").read_text(encoding="utf-8")
    assert "[2000, 4000, 8000, 15000][Math.min(3, S.live.fails - 1)]" in setup and "res.status === 403" in setup
