"""find_defects on synthetic textured surfaces against the brief's targets (lane DEFECT): at default sensitivity,
detection >= 95% for scratches and spots (pooled over noise, gradient, grain and glossy surfaces) and at most one
false alarm on every clean picture. Stains and dents are checked at a lower bar (fewer samples, harder kinds)."""
import pytest

from clcvision.inspect.defects import find_defects
from tests.fixtures.defects import surfaces as S

SURFACES = {
    "noise": dict(grain=0, gradient=0, noise=2.5),
    "gradient": dict(grain=0, gradient=60, noise=2.0),
    "grain": dict(grain=5, gradient=30, noise=2.0),
    "glossy": dict(grain=3, gradient=30, gloss=90, noise=2.0),
}
SEEDS = range(4)


@pytest.fixture(scope="module")
def results():
    out = {"scratch": [0, 0], "spot": [0, 0], "stain": [0, 0], "dent": [0, 0], "clean_fa": [], "scene_fa": 0}
    for name, kw in SURFACES.items():
        for seed in SEEDS:
            color = seed % 2 == 1
            sc = S.random_scene(seed + 200, color=color, n_scratch=4, n_spot=4, n_stain=2 if color else 0,
                                n_dent=1, **kw)
            found = find_defects(sc.image)
            for kind in ("scratch", "spot", "stain", "dent"):
                r = S.score(found, sc.truths, (kind,))
                out[kind][0] += r["detected"]
                out[kind][1] += r["n"]
            out["scene_fa"] += len(S.score(found, sc.truths)["false"])
            clean = S.quantize(S.make_surface(960, 720, seed=seed + 300, color=color, **kw))
            out["clean_fa"].append((name, seed, len(find_defects(clean))))
    return out


@pytest.mark.parametrize("kind", ["scratch", "spot"])
def test_detection_at_least_95_percent(results, kind):
    det, n = results[kind]
    assert n == len(SURFACES) * len(SEEDS) * 4
    assert det / n >= 0.95, f"{kind}: {det}/{n}"


def test_stains_and_dents_mostly_found(results):
    for kind, bar in (("stain", 0.9), ("dent", 0.6)):
        det, n = results[kind]
        assert n and det / n >= bar, f"{kind}: {det}/{n}"


def test_at_most_one_false_alarm_per_clean_picture(results):
    worst = max(results["clean_fa"], key=lambda r: r[2])
    assert worst[2] <= 1, results["clean_fa"]


def test_few_false_alarms_beside_real_defects(results):
    scenes = len(SURFACES) * len(SEEDS)
    assert results["scene_fa"] <= scenes, results["scene_fa"]
