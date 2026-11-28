"""Label contents: the fields printed on a part label and in its code, how they are compared, and how the expected
contents are taught from good parts (lane LABEL, 2026-11-28). Pure functions, no camera, no OCR call: label.read
(text.py) does the reading and uses these rules.

Fields
    Printed lines are parsed by their key words: part_number (Item # / Part No / P/N, else a part-number-like token),
    hand (RH / LH, also RIGHT / LEFT), colour_name (the words after the hand on its line, or a known colour word),
    prod_date (Prod Date / Mfg Date / Date), serial (Serial #), lot (Lot), tool (Tool #), mfg (MFG indicator).
    A code on the label adds code (its text) and, for a known layout, its parts: code_date, code_plant, code_part,
    code_paint, code_serial (inspect.detect.codes.parse_code).

Judged or recorded
    Fields that change from part to part are read and recorded but never judged: prod_date, serial, lot, code_date,
    code_serial, code (VARYING; the engineer may add more with the tool's not_judged list).
    Every other field is judged when it is in the tool's expected list ("field=value").

The compare rule (OCR_RULE): both texts in capitals, spaces and the separators - _ . / : removed, and the look-alike
characters O->0, Q->0, I->1, |->1, B->8, S->5 made the same on both sides. Nothing else is forgiven: one wrong digit
is a wrong part number. A field matches when ANY of the views read of the label gives it this way (Tesseract misreads
a character in one view and gets it right in another); what was read is reported either way.

Teaching (teach_expected): a field becomes expected when it is not VARYING, was read in EVERY good round, every round
gives the same value under the compare rule, and the value has at least 2 characters (the hand excepted). Everything
else is recorded only, with the reason.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

OCR_RULE = ("capitals; spaces and - _ . / : ignored; O=0, Q=0, I=1, |=1, B=8, S=5 on both sides; anything else must be "
            "the same")
VARYING = ("prod_date", "serial", "lot", "code_date", "code_serial", "code")
FIELD_NAMES = {
    "part_number": "part number", "hand": "hand", "colour_name": "colour name", "prod_date": "production date",
    "serial": "serial number", "lot": "lot", "tool": "tool number", "mfg": "MFG indicator", "code": "code",
    "code_date": "code date", "code_plant": "code plant letter", "code_part": "code part number",
    "code_paint": "code paint code", "code_serial": "code serial",
}
CODE_FIELDS = {"Date code": "code_date", "Plant / maker": "code_plant", "Part": "code_part",
               "Paint code": "code_paint", "Serial": "code_serial"}
COLOUR_WORDS = ("MIDNIGHT", "BLACK", "ONYX", "OBSIDIAN", "JET", "NOIR", "WHITE", "GLACIER", "PEARL", "SNOW", "ARCTIC",
                "IVORY", "GREY", "GRAY", "SILVER", "GRAPHITE", "SLATE", "CHARCOAL", "RED", "BLUE", "GREEN", "YELLOW",
                "ORANGE", "BROWN", "BEIGE", "TAN", "BRONZE", "GOLD", "PURPLE")
NOT_COLOUR = {"PROD", "DATE", "ITEM", "TOOL", "SERIAL", "LOT", "MFG", "INDICATOR", "PART", "NO", "LH", "RH"}
_CANON = str.maketrans({"O": "0", "Q": "0", "I": "1", "|": "1", "B": "8", "S": "5"})
_SEP = re.compile(r"[\s\-_./:]+")

_B = r"(?<![A-Z0-9])"            # a key word starts a word (no 'TOOL' inside 'PTO01...')
_KEYS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("prod_date", re.compile(_B + r"(?:PR[O0]D(?:UCTI[O0]N)?\.?\s*|MFG\.?\s*)?DA[T7]E\s*[:#;.]?\s*"
                             r"([0-9OISB][0-9OISB/\-.]{3,11})")),
    ("serial", re.compile(_B + r"SER[I1L|]A[L1I|]?\s*(?:N[O0]\.?|#|NUMBER)?\s*[:#;.]?\s*([A-Z0-9]{3,})")),
    ("lot", re.compile(_B + r"L[O0]T(?![A-Z])\s*(?:N[O0]\.?|#)?\s*[:#;.]?\s*([A-Z0-9][A-Z0-9\-]{1,})")),
    ("tool", re.compile(_B + r"T[O0][O0][L1I|!](?![A-Z0-9])\s*(?:N[O0]\.?|#)?\s*[:#;.]?\s*([A-Z0-9][A-Z0-9\-.]{2,})")),
    ("mfg", re.compile(_B + r"MFG\s*[I1L]ND[I1L]?\w*\s*[:#;.=]?\s*([A-Z0-9])(?![A-Z0-9])")),
    ("part_number", re.compile(_B + r"(?:[I1L]TEM|PART\s*(?:N[O0]\.?|NUMBER|#)?|P/?N)(?![A-Z])\s*#?\s*[:#;.]?\s*"
                               r"([A-Z0-9][A-Z0-9\-_.]{5,})")),
)
_PN_TOKEN = re.compile(r"(?<![A-Z0-9])([A-Z]{1,3}[0-9OISB]{6,}[A-Z0-9\-_.]*)(?![A-Z0-9])")
_HAND = re.compile(r"(?<![A-Z0-9])(RH|LH|RIGHT|LEFT)(?![A-Z0-9])")


def canon(text: Any) -> str:
    """The compare form of a text (OCR_RULE)."""
    return _SEP.sub("", str(text or "").upper()).translate(_CANON)


def same(a: Any, b: Any) -> bool:
    """Do two readings say the same thing under OCR_RULE (empty never matches)?"""
    ca, cb = canon(a), canon(b)
    return bool(ca) and ca == cb


def _clean(v: str) -> str:
    return v.strip(" :;#,.=-_|'\"")


def parse_lines(lines: list[str]) -> dict[str, str]:
    """Fields of one reading of a label (its text lines, top to bottom)."""
    out: dict[str, str] = {}
    up = [re.sub(r"\s+", " ", ln.upper()).strip() for ln in lines if ln and ln.strip()]
    for ln in up:
        for key, rx in _KEYS:
            if key in out:
                continue
            m = rx.search(ln)
            if m:
                v = _clean(m.group(1))
                if key == "part_number":
                    v = v.split(" ")[0]
                if v:
                    out[key] = v
        if "hand" not in out:
            m = _HAND.search(ln)
            if m:
                out["hand"] = {"RIGHT": "RH", "LEFT": "LH"}.get(m.group(1), m.group(1))
                rest = [w for w in re.findall(r"[A-Z]{3,}", ln[m.end():]) if w not in NOT_COLOUR]
                if rest and "colour_name" not in out:      # first word; a second only when it is a colour word
                    two = len(rest) > 1 and rest[1] in COLOUR_WORDS
                    out["colour_name"] = " ".join(rest[:2] if two else rest[:1])
    if "part_number" not in out:
        for ln in up:
            m = _PN_TOKEN.search(ln)
            if m and sum(ch.isdigit() for ch in canon(m.group(1))) >= 6:
                out["part_number"] = _clean(m.group(1))
                break
    if "colour_name" not in out:
        for ln in up:
            words = [w for w in re.findall(r"[A-Z]{3,}", ln) if w in COLOUR_WORDS]
            if words:
                out["colour_name"] = " ".join(words[:2])
                break
    return out


def code_fields(text: str | None) -> dict[str, str]:
    """Fields of a decoded label code: code (the text) and, for a known layout, its parts."""
    if not text:
        return {}
    out = {"code": str(text)}
    try:
        from ..inspect.detect.codes import parse_code
        parsed = parse_code(text)
    except Exception:  # noqa: BLE001 - an unknown layout keeps just the text
        return out
    for k, v in (parsed.get("fields") or {}).items():
        key = CODE_FIELDS.get(k)
        if key and v not in (None, ""):
            out[key] = str(v)
    return out


def vote(readings: list[dict[str, str]]) -> dict[str, list[str]]:
    """Every value each field was read as, over the views, most frequent (by compare form) first."""
    seen: dict[str, list[str]] = {}
    for r in readings:
        for k, v in r.items():
            seen.setdefault(k, []).append(v)
    out: dict[str, list[str]] = {}
    for k, vs in seen.items():
        counts = Counter(canon(v) for v in vs)
        order = sorted(range(len(vs)), key=lambda i: (-counts[canon(vs[i])], i))
        uniq: list[str] = []
        for i in order:
            if not any(canon(u) == canon(vs[i]) for u in uniq):
                uniq.append(vs[i])
        out[k] = uniq
    return out


def parse_expected(items: list[str] | None) -> dict[str, str]:
    """'field=value' entries -> {field: value}; field names are lower case, unknown names are kept as given."""
    out: dict[str, str] = {}
    for it in items or []:
        if "=" not in str(it):
            continue
        k, v = str(it).split("=", 1)
        k = k.strip().lower().replace(" ", "_")
        if k and v.strip():
            out[k] = v.strip()
    return out


def judge(values: dict[str, list[str]], expected: dict[str, str], not_judged: list[str] | tuple[str, ...]
          ) -> list[dict[str, Any]]:
    """Per expected field: {field, name, expected, read, ok, judged, reads}. A field in not_judged is reported with
    judged False and ok None."""
    skip = {s.strip().lower() for s in not_judged or []}
    rows: list[dict[str, Any]] = []
    for k, want in expected.items():
        reads = values.get(k) or []
        hit = next((r for r in reads if same(r, want)), None)
        judged = k not in skip
        rows.append({"field": k, "name": FIELD_NAMES.get(k, k.replace("_", " ")), "expected": want,
                     "read": hit if hit is not None else (reads[0] if reads else None),
                     "ok": (hit is not None) if judged else None, "judged": judged, "reads": reads[:4]})
    return rows


def teach_expected(rounds: list[dict[str, str]], not_judged: list[str] | tuple[str, ...] = VARYING
                   ) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Expected fields from the readings of good rounds (one {field: value} per round, value = that round's chosen
    reading). Returns ({field: value}, notes [{field, value, judged, why}]) - see the module text for the rule."""
    skip = {s.strip().lower() for s in not_judged or []}
    n = len(rounds)
    keys = sorted({k for r in rounds for k in r})
    expected: dict[str, str] = {}
    notes: list[dict[str, Any]] = []
    for k in keys:
        vals = [r.get(k) for r in rounds]
        got = [v for v in vals if v]
        first = got[0] if got else None
        if k in skip:
            notes.append({"field": k, "value": first, "judged": False,
                          "why": "changes from part to part: read and recorded, not judged"})
            continue
        if len(got) < n:
            notes.append({"field": k, "value": first, "judged": False,
                          "why": f"read in {len(got)} of {n} good rounds only: recorded, not judged"})
            continue
        forms = {canon(v) for v in got}
        if len(forms) > 1:
            notes.append({"field": k, "value": first, "judged": False,
                          "why": "read differently on the good rounds (" + " / ".join(sorted(set(got))[:4])
                                 + "): recorded, not judged"})
            continue
        if len(canon(first)) < 2 and k != "hand":
            notes.append({"field": k, "value": first, "judged": False,
                          "why": "one character only (too easy to misread or match by chance): recorded, not judged"})
            continue
        best = Counter(got).most_common(1)[0][0]
        expected[k] = best
        notes.append({"field": k, "value": best, "judged": True, "why": f"the same on all {n} good rounds"})
    return expected, notes


def expected_list(expected: dict[str, str]) -> list[str]:
    """{field: value} -> the tool's 'field=value' list (stable order: part, hand, colour first)."""
    first = ("part_number", "hand", "colour_name")
    keys = [k for k in first if k in expected] + sorted(k for k in expected if k not in first)
    return [f"{k}={expected[k]}" for k in keys]
