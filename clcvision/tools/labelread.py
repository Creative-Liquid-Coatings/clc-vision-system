"""label.read - read a part label's contents (printed text + its 1-D / 2-D code) and check the fields (lane LABEL).

1. Find the paper label in the ROI (text.find_labels: bright paper on a darker part); the largest one is read.
2. Measure the printed letters (dark connected parts of letter shape, median height = letter_px). Print below
   min_letter_px (8 px) is not read at all: 'not readable', with the zoom advice. Measured on the live HD Camera
   close-ups 2026-11-28: 15 px letters read every judged field, 10-12 px misread the part number or colour, 8 px read
   only the hand, 6 px nothing - the builder plans 18 px and teaches only fields that read the same on every round.
3. Upscale so letters are about char_height_px tall (Tesseract's sweet spot), read two print sizes in ONE Tesseract
   call (block of text, psm 6); only when an expected field is still missing, one more call in sparse mode (psm 11).
   Upside down: when the first read gives no field, the label is read once more turned 180 degrees.
4. Decode the code on the label (zxing, 1x / 2x / 3x) and split a known layout into fields (labelfields.code_fields).
5. Fields (labelfields.parse_lines) from every view; a field matches its expected value when any view gives it under
   labelfields.OCR_RULE. Fields in not_judged (date, lot, serial by default) are only recorded.
6. Cross-checks with earlier tools: the hand on the label against the part tool's hand (locate.cad), the label's part
   number against the drawing it is taught for (part_labels 'drawing=label part number'), the colour name on the label
   against the colour the colour tool measured (colour family, color.colour_family / name_family). A mismatch is NG
   with the plain reason; a check whose input is missing is left out and said so in the values.
Unreadable (no label, letters too small, nothing legible): NG 'Label not readable' with what was seen, or NOT
EVALUATED (ERROR) when unreadable = not_evaluated.
"""
from __future__ import annotations

import json
from typing import Any

import cv2
import numpy as np

from ..model.status import ToolStatus
from . import labelfields as lf
from .base import ToolContext
from .color import colour_family, families_agree, name_family
from .common import (
    BaseTool,
    FrameImage,
    ParamSpec,
    ResultBuilder,
    ToolFailure,
    ValueSpec,
    register_tool,
)
from .text import find_labels, find_tesseract, run_tesseract, stack_views, upright

R_NO_LABEL = 30
R_UNREADABLE = 31
R_WRONG = 32
R_HAND = 33
R_PART = 34
R_COLOUR = 35
UNREADABLE_MODES = ("ng", "not_evaluated")
SHOWN = ("part_number", "hand", "colour_name", "prod_date", "serial", "lot", "tool", "mfg", "code_part", "code_paint")


def letter_height(patch: np.ndarray) -> tuple[float | None, int]:
    """Median height (px) of the letter-like dark marks of a label patch, and how many were found."""
    if patch.size == 0:
        return None, 0
    b = cv2.adaptiveThreshold(patch, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 12)
    n, _lab, st, _c = cv2.connectedComponentsWithStats(b, 8)
    h_max = 0.15 * patch.shape[0]
    hs = [int(st[i, 3]) for i in range(1, n)
          if 3 <= st[i, 3] <= h_max and st[i, 2] <= 1.5 * st[i, 3] and st[i, 4] >= 6]
    return (float(np.median(hs)) if len(hs) >= 4 else None), len(hs)


def _view(patch: np.ndarray, k: float) -> np.ndarray:
    v = cv2.resize(patch, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA)
    v = cv2.createCLAHE(2.0, (8, 8)).apply(v)
    return cv2.copyMakeBorder(v, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)


def _lines(words: list[Any], top: int, bottom: int) -> list[str]:
    mine = [w for w in words if top <= w.top + w.height / 2.0 < bottom]
    groups: dict[tuple[int, int, int], list[Any]] = {}
    for w in mine:
        groups.setdefault(w.line, []).append(w)
    ordered = sorted(groups.values(), key=lambda ws: (min(w.top for w in ws), min(w.left for w in ws)))
    return [" ".join(w.text for w in sorted(ws, key=lambda w: w.left)) for ws in ordered]


def read_patch(patch: np.ndarray, letter_px: float, target_px: float, timeout_s: float,
               psm: int = 6, scales: tuple[float, ...] = (1.0, 1.25)) -> tuple[list[list[str]], float]:
    """OCR views of an upright label patch at the given print sizes, one Tesseract call: lines per view, ms."""
    k = float(np.clip(target_px / max(letter_px, 1.0), 0.4, 6.0))
    views = [_view(patch, k * s) for s in scales]
    pic, spans = stack_views(views)
    words, ms = run_tesseract(pic, psm, "", timeout_s)
    return [_lines(words, t, b) for t, b in spans], ms


def decode_label_code(patch: np.ndarray, formats: list[str]) -> tuple[str | None, str | None]:
    """(text, format) of the first code that decodes in the label patch (1x, 2x, 3x)."""
    from .code import _decode_crop, _formats
    try:
        found, _ms, _how = _decode_crop(patch, _formats(formats), True)
    except Exception:  # noqa: BLE001 - no code is a reading without a code, not an error
        return None, None
    for b in found:
        txt = getattr(b, "text", None)
        if txt:
            fmt = getattr(getattr(b, "format", None), "name", None) or str(getattr(b, "format", ""))
            return str(txt), fmt
    return None, None


def read_label(gray: np.ndarray, params: dict[str, Any]) -> dict[str, Any]:
    """Everything label.read sees in a grey ROI (no judging): label box, letter_px, lines, field reads, code."""
    regions = find_labels(gray, params["min_label_px"], 4)
    regions = [r for r in regions if r.length <= 4.5 * max(r.width, 1.0)]
    out: dict[str, Any] = {"regions": len(regions), "region": None, "letter_px": None, "letters": 0, "views": [],
                           "values": {}, "code": None, "code_format": None, "ocr_ms": 0.0, "turned": 0}
    if not regions:
        return out
    reg = max(regions, key=lambda r: r.length * r.width)
    out["region"] = reg
    patch = upright(gray, reg, 0, 2.0)
    lp, n = letter_height(patch)
    out["letter_px"], out["letters"] = lp, n
    if params["read_code"]:
        out["code"], out["code_format"] = decode_label_code(patch, params["formats"])
    if lp is None or lp < params["min_letter_px"] or find_tesseract() is None:
        out["values"] = lf.vote([lf.code_fields(out["code"])]) if out["code"] else {}
        return out
    expected = lf.parse_expected(params.get("expected"))
    skip = {s.strip().lower() for s in params.get("not_judged") or []}
    wanted = {k: v for k, v in expected.items() if not k.startswith("code") and k not in skip}
    readings: list[dict[str, str]] = []
    views: list[list[str]] = []
    for turn in (0, 180):
        p = patch if turn == 0 else cv2.rotate(patch, cv2.ROTATE_180)
        lines, ms = read_patch(p, lp, params["char_height_px"], params["timeout_s"], params["psm"], (1.0,))
        out["ocr_ms"] += ms
        got = [lf.parse_lines(v) for v in lines]
        if any(got) or turn == 180:
            readings, views, out["turned"] = got, lines, turn
            patch = p
            break
    # more looks only while a field that must match is still not read right (teaching: always 3 looks, for votes):
    # a bigger print size, then sparse text (psm 11) which catches lines the block read joined
    for scale, psm in ((1.33, params["psm"]), (1.1, 11)):
        vals = lf.vote(readings)
        missing = [k for k, want in wanted.items() if not any(lf.same(r, want) for r in vals.get(k, []))]
        if wanted and not missing or not any(readings):
            break
        lines, ms = read_patch(patch, lp, params["char_height_px"], params["timeout_s"], psm, (scale,))
        out["ocr_ms"] += ms
        readings += [lf.parse_lines(v) for v in lines]
        views += lines
    if out["code"]:
        readings.append(lf.code_fields(out["code"]))
    out["values"] = lf.vote(readings)
    out["views"] = views
    return out


def _pairs(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for it in items or []:
        if "=" in str(it):
            k, v = str(it).split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out


@register_tool
class LabelRead(BaseTool):
    """label.read - read a part label (printed fields + its code) and check the fields that must match.

    expected: 'field=value' entries that must match (part_number, hand, colour_name, tool, code_part, ...), taught by
    the one-click builder from good rounds or typed by an engineer in Studio. not_judged: fields only recorded (date,
    lot, serial by default). Compare rule: labelfields.OCR_RULE (O/0, I/1, B/8, S/5 and separators forgiven).
    Cross-checks (each needs the named earlier tool; left out when it is missing): part_tool (locate.cad: hand and
    drawing), part_labels ('drawing=label part number'), colour_tool (color.id / color.paint: measured L*a*b*),
    colour_families ('name=family' pairs taught on the good part, e.g. MIDNIGHT=black).
    Reasons: 30 no label found; 31 label not readable; 32 a field reads differently from the expected value; 33 the
    label's hand is not the part's hand; 34 the label is for another part; 35 the label's colour is not the paint's.
    """

    TYPE = "label.read"
    LABEL = "Label contents"
    CATEGORY = "identify"
    DESCRIPTION = ("Reads a part label - printed fields and its code - checks the fields that must match and cross-checks "
                   "the label with the part found and the paint measured.")
    PARAMS = (
        ParamSpec("expected", "str_list", [], "Fields that must match, one 'field=value' per line (part_number, hand, "
                  "colour_name, tool, code_part, ...)"),
        ParamSpec("not_judged", "str_list", list(lf.VARYING), "Fields read and recorded but never judged (they change "
                  "from part to part)"),
        ParamSpec("unreadable", "enum", "ng", "No label or nothing legible: ng = NG 'Label not readable'; "
                  "not_evaluated = the part is NOT EVALUATED", choices=UNREADABLE_MODES),
        ParamSpec("read_code", "bool", True, "Also decode the code on the label (Data Matrix, QR, Code 128)"),
        ParamSpec("formats", "str_list", ["DataMatrix", "QRCode", "Code128"], "Code formats to try (zxing-cpp names)"),
        ParamSpec("part_tool", "str", "locator", "Earlier tool that found the part (hand, drawing): '' = no cross-check",
                  nullable=True),
        ParamSpec("part_labels", "str_list", [], "Drawing part number = the part number its label carries, one "
                  "'drawing=label part number' per line"),
        ParamSpec("colour_tool", "str", "paint", "Earlier colour tool whose measured colour the label's colour name "
                  "must match: '' = no cross-check", nullable=True),
        ParamSpec("colour_families", "str_list", [], "Colour name = colour family pairs (e.g. MIDNIGHT=black), taught "
                  "on the good part; built-in words (BLACK, WHITE, SILVER, ...) are known already"),
        ParamSpec("char_height_px", "float", 30.0, "Letter height the print is scaled to before OCR", "px",
                  minimum=16.0, maximum=60.0),
        ParamSpec("min_letter_px", "float", 8.0, "Smallest printed letter height (in the picture) that is read; "
                  "smaller print is 'not readable: zoom in'", "px", minimum=6.0, maximum=40.0),
        ParamSpec("min_label_px", "float", 40.0, "Smallest label width (short side) searched for", "px", minimum=8.0),
        ParamSpec("psm", "int", 6, "Tesseract page mode of the main read (6 = block of text)", minimum=3, maximum=13),
        ParamSpec("timeout_s", "float", 8.0, "Longest OCR call before the read fails", "s", minimum=0.5, maximum=30.0),
    )
    VALUES = (
        ValueSpec("text", "", "Every line read on the label (' / ' between lines)", numeric=False),
        ValueSpec("fields", "", "Fields read (JSON: field -> value)", numeric=False),
        ValueSpec("part_number", "", "Part number read on the label", numeric=False),
        ValueSpec("hand", "", "Hand read on the label (RH / LH)", numeric=False),
        ValueSpec("colour_name", "", "Colour name read on the label", numeric=False),
        ValueSpec("prod_date", "", "Production date read (recorded, not judged)", numeric=False),
        ValueSpec("serial", "", "Serial number read (recorded, not judged)", numeric=False),
        ValueSpec("code", "", "Text of the code on the label", numeric=False),
        ValueSpec("checks", "", "Each expected field: expected / read / OK (JSON)", numeric=False),
        ValueSpec("matched", "", "Judged fields that match"),
        ValueSpec("judged", "", "Fields judged"),
        ValueSpec("letter_px", "px", "Height of the printed letters in the picture"),
        ValueSpec("ocr_ms", "ms", "Time of the Tesseract calls"),
        ValueSpec("cross_checks", "", "Cross-checks done / left out, in words", numeric=False),
    )
    REASONS = {
        R_NO_LABEL: ("No label found", "Label missing, or the close-up is off the label: check the part and the aim."),
        R_UNREADABLE: ("Label not readable",
                       "Print too small, blurred, covered or damaged: check the label and the close-up picture."),
        R_WRONG: ("Wrong label contents",
                  "A field on the label is not what this part's label carries: check the part and its label."),
        R_HAND: ("Label hand does not match the part",
                 "The label says one hand, the part is the other: check part and label."),
        R_PART: ("Label is for another part", "The label's part number belongs to another part: check part and label."),
        R_COLOUR: ("Label colour does not match the paint",
                   ("The colour named on the label is not the colour measured on the part: check the part's colour "
                    "and its label.")),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        gray = img.gray_u8(region.box)
        x0, y0 = region.box[0], region.box[1]
        seen = read_label(gray, params)
        unread = ToolStatus.ERROR if params["unreadable"] == "not_evaluated" else ToolStatus.NG
        out.set("ocr_ms", seen["ocr_ms"])
        if seen["region"] is None:
            raise ToolFailure(unread, R_NO_LABEL, "no paper label in the close-up")
        reg = seen["region"]
        lp = seen["letter_px"]
        if lp is not None:
            out.set("letter_px", round(lp, 1))
        vals: dict[str, list[str]] = seen["values"]
        best = {k: v[0] for k, v in vals.items() if v}
        first_view = seen["views"][0] if seen["views"] else []
        text = " / ".join(first_view)
        out.set("text", text[:400])
        out.set("fields", json.dumps(best, sort_keys=True))
        for k in SHOWN:
            if k in best:
                out.set(k, best[k])
        if seen["code"]:
            out.set("code", seen["code"])
        out.draw("polygon", reg.corners() + np.array([x0, y0]), (best.get("part_number") or best.get("code") or
                                                                "label")[:40])
        expected = lf.parse_expected(params["expected"])
        if lp is None or lp < params["min_letter_px"]:
            fields_needed = [k for k in expected if not k.startswith("code") and k not in params["not_judged"]]
            if fields_needed or not seen["code"]:
                size = "no letters found" if lp is None else f"letters {lp:.0f} px tall, at least " \
                       f"{params['min_letter_px']:.0f} px needed: zoom in closer"
                raise ToolFailure(unread, R_UNREADABLE, f"label not readable ({size})"
                                  + (f"; the code reads {seen['code']}" if seen["code"] else ""))
        if not best:
            raise ToolFailure(unread, R_UNREADABLE, "label not readable: nothing legible on it")
        rows = lf.judge(vals, expected, params["not_judged"])
        out.set("checks", json.dumps([{k: r[k] for k in ("field", "expected", "read", "ok")} for r in rows]))
        judged = [r for r in rows if r["judged"]]
        out.set("judged", len(judged))
        out.set("matched", sum(1 for r in judged if r["ok"]))
        notes: list[str] = []
        bad = [r for r in judged if not r["ok"]]
        unread_rows = [r for r in bad if r["read"] is None]
        wrong_rows = [r for r in bad if r["read"] is not None]
        # cross-checks
        failures: list[tuple[int, str]] = []
        up = ctx.upstream or {}
        pt = (params.get("part_tool") or "").strip()
        part = up.get(pt) if pt else None
        pv = (part.values or {}) if part is not None else {}
        hand_read = best.get("hand")
        if pt:
            if part is None or not pv.get("hand"):
                notes.append(f"hand vs part: left out ('{pt}' gave no hand)")
            elif hand_read:
                if lf.same(hand_read, pv["hand"]):
                    notes.append(f"hand {hand_read} = part {pv['hand']}")
                else:
                    failures.append((R_HAND, f"label says {hand_read}, the part found is {pv.get('part_number', '')} "
                                             f"{pv['hand']}".replace("  ", " ")))
            labels = _pairs(params["part_labels"])
            pn = pv.get("part_number")
            pn_read = vals.get("part_number") or []
            if pn and pn in labels and pn_read:
                if any(lf.same(r, labels[pn]) for r in pn_read):
                    notes.append(f"label part number = {labels[pn]} for {pn}")
                else:
                    other = next((d for d, lab in labels.items() if d != pn and any(lf.same(r, lab) for r in pn_read)),
                                 None)
                    failures.append((R_PART, f"label part number {pn_read[0]} " + (
                        f"belongs to {other}" if other else f"is not {labels[pn]}") + f", the part found is {pn}"))
            elif labels and pn and pn not in labels:
                notes.append(f"label part number vs part: left out (no label part number taught for {pn})")
        ct = (params.get("colour_tool") or "").strip()
        if ct:
            col = up.get(ct)
            cv = (col.values or {}) if col is not None else {}
            name = best.get("colour_name")
            fam_said = name_family(name, _pairs(params["colour_families"])) if name else None
            if not all(isinstance(cv.get(k), (int, float)) for k in ("L", "a", "b")):
                notes.append(f"colour vs paint: left out ('{ct}' gave no measured colour)")
            elif not name:
                notes.append("colour vs paint: left out (no colour name read on the label)")
            elif fam_said is None:
                notes.append(f"colour vs paint: left out ('{name}' is not a known colour name)")
            else:
                fam = colour_family(float(cv["L"]), float(cv["a"]), float(cv["b"]))
                if families_agree(fam_said, fam):
                    notes.append(f"colour {name} ({fam_said}) = paint measured {fam}")
                else:
                    said = (f"label says {name} ({fam_said}), the paint measures {fam} "
                            f"(L* {cv['L']:.0f}, a* {cv['a']:.0f}, b* {cv['b']:.0f})")
                    failures.append((R_COLOUR, said))
        out.set("cross_checks", "; ".join(notes)[:300])
        if wrong_rows:
            raise ToolFailure(ToolStatus.NG, R_WRONG, "; ".join(
                f"label {r['name']} reads {r['read']!r}, expected {r['expected']!r}" for r in wrong_rows))
        if failures:
            code, _ = failures[0]
            raise ToolFailure(ToolStatus.NG, code, "; ".join(t for _c, t in failures))
        if unread_rows:
            raise ToolFailure(unread, R_UNREADABLE, "label not fully readable: " + "; ".join(
                f"{r['name']} not read (expected {r['expected']!r})" for r in unread_rows)
                + (f"; read: {text[:120]}" if text else ""))
