"""Night UI2 (2026-11-22): the screen problems lane UI left open, front end only; how parts are judged is unchanged.

1. Studio Verify / Approve / Activate (and Save / Diff) and Cameras "Apply profile" no longer sit greyed out with the reason
   in a hover tooltip a touch screen cannot show: a tap says why (toast) and, where a higher role would unlock it, offers
   the sign-in - the same behaviour as the locked buttons elsewhere (ui.js lockButton / button(..., {why})).
2. Programs rows are one line: the main action is a button, the rest sit in a small "More" menu (keyboard and touch).
3. Studio notices are one short line each, side by side, with the full text behind the "?" helper.
4. The Run page program picker asks "Put P<n> r<rev> (<state>) on trial?" (OK / Cancel, Escape cancels) before
   POST /api/station/trial.
The venv has no JS engine, so most checks are static; with node on PATH the changed modules are syntax-checked and the
pure helpers are run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"
STATIC = WEB / "static"
CSS = STATIC / "css" / "shell.css"
CHANGED = ["js/ui.js", "js/page-run.js", "js/page-programs.js", "js/page-cameras.js", "studio/studio.js"]
NODE = shutil.which("node")


def src(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


def client_for(tmp_path: Path, role: str) -> TestClient:
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    client.cookies.set("clcv_user", quote(f"night.ui2|{role}", safe=""))
    return client


# ------------------------------------------------------------------------------------------------ 1. tap says why
def test_ui_has_one_explain_helper_for_refused_buttons() -> None:
    ui = src("js/ui.js")
    body = between(ui, "export function explain(b, why, minRole)", "\n}\n")
    assert "b.disabled = false;" in body                                   # stays tappable (a disabled button gets no click)
    assert 'b.setAttribute("aria-disabled", "true")' in body                # but is announced as unavailable
    assert 'toast(w, "info")' in body and "signIn(r, w)" in body             # tap: the reason, or the sign-in
    assert "{ capture: true }" in body and "e.stopImmediatePropagation();" in body   # the real action never runs
    assert 'b.classList.toggle("locked", byRole);' in body and 'b.classList.toggle("blocked", !!why && !byRole);' in body
    assert "if (!b.dataset.explainWired)" in body                            # re-render safe: one listener per button
    # button(..., {disabled, why, explain: true}) uses it; role reasons still go to lockButton as before
    btn = between(ui, "export function button(label, onclick, opts = {})", "\n}\n")
    assert "if (need) return lockButton(b, need[1], opts.why);" in btn
    assert "opts.explain" in btn and "return explain(b, opts.why);" in btn


def test_sign_in_dialog_shows_the_reason_it_was_opened_for() -> None:
    ui = src("js/ui.js")
    assert "export function signIn(minRole, why)" in ui
    assert "reasonText(why) ||" in ui
    assert "signIn(minRole, why); }, { capture: true });" in ui            # lockButton passes its reason on


def test_studio_lifecycle_buttons_explain_instead_of_disabling() -> None:
    studio = src("studio/studio.js")
    assert 'import { explain, helpTip, signIn } from "/static/js/ui.js";' in studio
    gate = between(studio, "function gate(btn, name, blocked)", "\n}\n")
    assert "explain(btn, why);" in gate and ".disabled" not in gate
    rev = between(studio, "function renderRevbar()", "\nfunction renderBanners()")
    for name in ("verify", "approve", "activate"):
        assert 'gate($("btn-' + name + '"), "' + name + '", blocked);' in rev
    assert "save.disabled" not in rev and "explain(save," in rev
    assert "diff.disabled" not in rev and "explain(diff," in rev
    # lifecycle() still re-checks the permission before any request (the server enforces it again)
    life = between(studio, "async function lifecycle(action)", "\n}\n")
    assert "if (!perm.ok) { toast(perm.why, \"warn\"); return; }" in life


def test_cameras_apply_profile_says_why_on_a_tap() -> None:
    cams = src("js/page-cameras.js")
    at = cams.index('button("Apply profile"')
    call = cams[at:cams.index(")) },", at)]
    assert "explain: true" in call and "is not used by the active program" in call
    assert call.count('needRole("technician")') == 1                         # below technician: the sign-in (lockButton)
    # a technician whose camera is merely unknown is no longer told to sign in as technician
    live = cams[cams.index('button("Live view", () => { const c = camOf(b.serial)'):][:400]
    assert "!TECH() ? needRole(\"technician\") :" in live and "explain: true" in live


@pytest.mark.parametrize("role", ["operator", "technician", "engineer", "quality"])
def test_every_role_reason_the_studio_server_gives_is_recognised(role: str) -> None:
    """The Studio refusals come from the server (routes/studio.py permissions); the sign-in offer depends on ui.js
    recognising the role named in them. Run the JS regex over the real strings."""
    from clcvision.web.routes.studio import permissions
    perms = permissions({"role": role, "name": "night.ui2"}, None)
    whys = {k: v["why"] for k, v in perms.items() if not v["ok"]}
    ui = src("js/ui.js")
    line = next(x for x in ui.splitlines() if x.startswith("const ROLE_WHY = "))
    pattern = line[len("const ROLE_WHY = /"):line.rindex("/")]
    import re
    rx = re.compile(pattern, re.I)
    for name, why in whys.items():
        named = re.search(r"\b(operator|technician|engineer|quality|admin) role\b", why)
        if named:
            m = rx.search(why)
            assert m and (m.group(1) or m.group(2)).lower() == named.group(1), (role, name, why)


# ------------------------------------------------------------------------------------------------ 2. compact rows
def test_programs_rows_have_one_main_action_and_a_more_menu() -> None:
    prog = src("js/page-programs.js")
    acts = between(prog, "function actions(p, withRevs)", "\n}\n")
    assert 'const main = items.find((x) => x.ready) || items[0];' in acts
    assert 'menuButton("More", rest.map((x) => x.node(false))' in acts
    assert 'class: "row gap-s row-actions"' in acts
    items = between(prog, "function actionItems(p, withRevs)", "\nfunction actions(")
    for label in ('"Open in Studio"', 'button("Approve"', 'button("Activate"', 'button("Trial on station"', '"Hide revisions" : "Revisions"'):
        assert label in items, label                                          # every action is still reachable
    assert 'render: (p) => actions(p, withRevs) }' in prog
    assert '"row wrap gap-s"' not in prog                                      # no wrapping button rows left
    css = CSS.read_text(encoding="utf-8")
    assert ".row-actions { flex-wrap: nowrap;" in css


def test_more_menu_works_by_keyboard_and_touch_and_is_not_clipped() -> None:
    ui = src("js/ui.js")
    menu = between(ui, "export function menuButton(label, items, opts = {})", "\n}\n")
    assert 'el("details", { class: "menu" }, sum, panel)' in menu             # summary: focusable, Enter/Space toggles
    assert '"aria-haspopup": "true"' in menu
    assert 'panel.addEventListener("click", (e) => { if (e.target.closest("button,a")) setTimeout(() => { d.open = false; }, 0); }, true);' in menu
    esc = ui[ui.index('  if (e.key !== "Escape") return;\n  document.querySelectorAll("details.menu[open]")'):][:400]
    assert 'details.menu[open]' in esc and 'd.querySelector("summary").focus();' in esc   # Escape closes, focus returns
    assert 'document.querySelectorAll("details.help[open], details.menu[open]")' in ui   # a tap elsewhere closes
    css = CSS.read_text(encoding="utf-8")
    assert "details.menu .menu-panel { position: fixed;" in css               # a .tbl-wrap with overflow cannot clip it
    assert "details.menu .menu-panel .btn {" in css and "min-height: 36px" in css   # touch-sized items


def test_long_revision_notes_are_clamped_but_open_on_tap() -> None:
    prog = src("js/page-programs.js")
    note = between(prog, "function revNote(text)", "\n}\n")
    assert 'n.addEventListener("click", flip);' in note and 'e.key === "Enter"' in note
    assert "-webkit-line-clamp: 2" in CSS.read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ 3. Studio notices
def test_studio_notices_are_one_line_with_details_behind_help() -> None:
    studio = src("studio/studio.js")
    ban = between(studio, "function renderBanners()", "\nfunction renderAll()")
    assert 'helpTip("", full)' in ban and 'class: "st-bn-text", title: full' in ban
    # the full texts are kept (behind "?"), the visible line is short
    assert "The inspection engine is not loaded on this server: tools can be edited and saved, but not run or taught." in ban
    assert '"Engine not loaded: edit and save only"' in ban
    assert 'signIn("engineer", permission("edit").why)' in ban               # read-only notice offers the sign-in
    css = src("studio/studio.css")
    night = css[css.index("Night UI2"):]
    assert ".st-banners { flex-direction: row; flex-wrap: wrap; }" in night
    assert ".st-bn-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" in night


def test_studio_page_still_renders_for_both_roles(tmp_path: Path) -> None:
    for role in ("technician", "engineer"):
        html = client_for(tmp_path / role, role).get("/programs/117/studio").text
        assert 'id="st-banners"' in html and 'id="btn-approve"' in html and "/static/studio/studio.js" in html, role


# ------------------------------------------------------------------------------------------------ 4. trial question
def test_run_picker_asks_once_before_starting_a_trial() -> None:
    run = src("js/page-run.js")
    sw = between(run, "async function switchProgram(sel)", "\nfunction syncTick(")
    ask = sw.index("await confirmBox(")
    post = sw.index('api("POST", "/api/station/trial", { number, revision })')
    assert ask < post                                                          # the question comes first
    assert "if (!ok) { pickKey = \"\"; render(); return; }" in sw              # Cancel: no request, picker shows the truth
    assert sw.index("if (!ok)") < post
    assert "if (!sel.value || asking) return;" in sw                           # asked once, not stacked
    assert 'const trialQuestion = (c) => "Put No." + String(c.number).padStart(3, "0") + " rev " + c.revision + " (" + (c.state || "?") + ") on trial?";' in run
    assert "pickList = choices;" in run


def test_confirm_box_resolves_false_on_cancel_close_and_escape() -> None:
    ui = src("js/ui.js")
    box = between(ui, "export function confirmBox(", "\n}\n")
    assert 'ok.addEventListener("click", () => { answer = true; dlg.close(); });' in box
    assert 'no.addEventListener("click", () => dlg.close());' in box
    assert 'dlg.addEventListener("cancel", () => { answer = false; });' in box    # Escape on a modal <dialog>
    assert 'dlg.addEventListener("close", () => resolve(answer));' in box
    assert "let answer = false;" in box
    assert "dialog.confirm { max-width: min(480px, 94vw); }" in CSS.read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ judging unchanged
def test_no_python_or_api_paths_were_touched_by_the_front_end_changes() -> None:
    run = src("js/page-run.js")
    assert run.count('api("POST", "/api/station/trial"') == 1                  # same single call site, same body
    studio = src("studio/studio.js")
    assert 'api("POST", "/api/studio/programs/" + p.number + "/" + p.revision + "/" + action)' in studio


# ------------------------------------------------------------------------------------------------ with node
@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
@pytest.mark.parametrize("rel", CHANGED)
def test_changed_modules_parse(rel: str, tmp_path: Path) -> None:
    copy = tmp_path / (Path(rel).stem + ".mjs")
    copy.write_text(src(rel), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(NODE is None, reason="node is not on PATH")
def test_role_in_and_trial_question_run(tmp_path: Path) -> None:
    ui = src("js/ui.js")
    roles = next(x for x in ui.splitlines() if x.startswith("export const ROLES = "))
    code = ui[ui.index("const ROLE_WHY = "):ui.index("// Night UI2 (2026-11-22): a control that cannot act now")]
    run = src("js/page-run.js")
    q = next(x for x in run.splitlines() if x.startswith("const trialQuestion = "))
    harness = (roles.replace("export ", "") + "\n" + code.replace("export ", "") + "\n" + q + "\n" +
               "console.log(JSON.stringify({ roles: ['Requires engineer or above (switch user, top right).', 'Verification needs the engineer role.',"
               " 'Approval needs the quality role.', 'Editing programs needs the engineer role (top-right user menu).',"
               " 'You (x) are the author of revision 3; a different person must approve it.', 'Revision 13 is draft; only an approved revision can be activated.',"
               " 'Needs the wizard role.', null].map(roleIn),"
               " q: trialQuestion({ number: 118, revision: 3, state: 'verified' }) }));\n")
    script = tmp_path / "h.mjs"
    script.write_text(harness, encoding="utf-8")
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["roles"] == ["engineer", "engineer", "quality", "engineer", "", "", "", ""]
    assert out["q"] == "Put No.118 rev 3 (verified) on trial?"


def test_no_template_literals_in_changed_modules() -> None:
    for rel in CHANGED:
        assert "\x60" not in src(rel), rel
