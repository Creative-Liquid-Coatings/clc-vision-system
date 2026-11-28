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

Teaching (teach_expected): a field becomes expected when it is not VARYING, at least TEACH_SHARE (60 %) of the good
rounds give the same value under the compare rule (a round that read nothing counts against it), the label's code
agrees where it carries the field, and the value has at least 2 characters (the hand excepted). Everything else is
recorded only, with the reason. A colour name (FUZZY_FIELDS) of 6+ letters also matches with one wrong letter.
"""
from __future__ import annotations

import math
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


FUZZY_FIELDS = ("colour_name",)   # words a letter of which may be misread (MIONIGHT): one wrong letter forgiven
FUZZY_MIN_LEN = 6
TEACH_SHARE = 0.6                  # a field is taught when at least this share of the good rounds agree
CODE_TWINS = {"prod_date": "code_date", "serial": "code_serial", "part_number": "code_part_number",
              "hand": "code_hand", "colour_name": "code_colour"}


def _edit1(a: str, b: str) -> bool:
    """At most one substitution, insertion or deletion between a and b."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def match(field: str, a: Any, b: Any) -> bool:
    """same() under OCR_RULE; for a word field (FUZZY_FIELDS, FUZZY_MIN_LEN+ letters) one wrong letter is forgiven
    (live label at 17-18 px letters read MIDNIGHT as MIONIGHT on 1 of 20 frames). Part number and hand stay exact."""
    if same(a, b):
        return True
    if field not in FUZZY_FIELDS:
        return False
    ca, cb = canon(a), canon(b)
    return min(len(ca), len(cb)) >= FUZZY_MIN_LEN and _edit1(ca, cb)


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
        hit = next((r for r in reads if match(k, r, want)), None)
        judged = k not in skip
        rows.append({"field": k, "name": FIELD_NAMES.get(k, k.replace("_", " ")), "expected": want,
                     "read": hit if hit is not None else (reads[0] if reads else None),
                     "ok": (hit is not None) if judged else None, "judged": judged, "reads": reads[:4]})
    return rows


def teach_expected(rounds: list[dict[str, str]], not_judged: list[str] | tuple[str, ...] = VARYING
                   ) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Expected fields from the readings of good rounds (one {field: value} per round, value = that round's chosen
    reading). Returns ({field: value}, notes [{field, value, judged, why}]) - see the module text for the rule.

    lane LABEL (2026-11-28): a field is taught when at least TEACH_SHARE of the good rounds agree under match() (a
    round that read nothing counts against the share but does not block it; live: 1 of 5 build rounds read nothing and
    nothing was taught); the most common reading of the agreeing rounds is taught. When the label's code carries the
    same field (CODE_TWINS) and agrees on the rounds, it must agree with the printed value."""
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
        groups: list[list[str]] = []
        for v in got:
            g = next((g for g in groups if match(k, g[0], v)), None)
            if g is None:
                groups.append([v])
            else:
                g.append(v)
        best_g = max(groups, key=len) if groups else []
        need = max(1, math.ceil(TEACH_SHARE * n - 1e-9))
        if len(best_g) < need:
            seen = " / ".join(sorted(set(got))[:4])
            notes.append({"field": k, "value": first, "judged": False,
                          "why": f"read the same in {len(best_g)} of {n} good rounds only (need {need}"
                                 + (f"; read {seen}" if seen else "") + "): recorded, not judged"})
            continue
        best = Counter(best_g).most_common(1)[0][0]
        if len(canon(best)) < 2 and k != "hand":
            notes.append({"field": k, "value": best, "judged": False,
                          "why": "one character only (too easy to misread or match by chance): recorded, not judged"})
            continue
        twin = CODE_TWINS.get(k)
        tv = [r.get(twin) for r in rounds if twin and r.get(twin)]
        if tv and not any(match(k, t, best) for t in tv):
            notes.append({"field": k, "value": best, "judged": False,
                          "why": f"the label's code says {tv[0]}, the print {best}: recorded, not judged"})
            continue
        expected[k] = best
        notes.append({"field": k, "value": best, "judged": True,
                      "why": f"the same on {len(best_g)} of {n} good rounds"
                             + (f" ({n - len(got)} read nothing)" if len(got) < n else "")})
    return expected, notes


def expected_list(expected: dict[str, str]) -> list[str]:
    """{field: value} -> the tool's 'field=value' list (stable order: part, hand, colour first)."""
    first = ("part_number", "hand", "colour_name")
    keys = [k for k in first if k in expected] + sorted(k for k in expected if k not in first)
    return [f"{k}={expected[k]}" for k in keys]
