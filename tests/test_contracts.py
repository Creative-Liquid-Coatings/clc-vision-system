import hashlib
import math

import numpy as np

from clcvision.model.geometry import Pose2D, RectROI, roi_mask
from clcvision.model.program import Program, ToolSpec, format_signature, signature_from_sha256
from clcvision.model.status import ToolStatus, TotalStatus, value_is_valid


def test_signature_test_vector():
    sig = signature_from_sha256(hashlib.sha256(b"abc").digest())
    assert sig == -1166534977
    assert format_signature(sig) == "16#BA7816BF"
    assert sig.to_bytes(4, "little", signed=True) == bytes([0xBF, 0x16, 0x78, 0xBA])


def test_pose_round_trip_and_handedness():
    pose = Pose2D(100.0, 50.0, math.radians(30), 4.0)
    pts = np.array([[0.0, 0.0], [10.0, 0.0], [0.0, 5.0]])
    assert np.allclose(pose.inverse_apply(pose.apply(pts)), pts)
    p = pose.apply([[1.0, 0.0]])[0]
    assert p[1] > 50.0          # clockwise-positive on screen: +x turns toward +y (down)


def test_rect_mask_area():
    pose = Pose2D.identity(1.0)
    roi = RectROI(50, 40, 20, 10)
    m = roi_mask((100, 120), roi.polygon_px(pose))
    assert abs(int((m > 0).sum()) - 200) <= 40


def test_program_hash_ignores_approval_fields():
    p = Program(number=1, name="demo", tools=[ToolSpec(id="locator", type="locate.shape", fixture=None)])
    h = p.content_sha256()
    q = p.model_copy(update={"state": "approved", "approved_by": "quality"})
    assert q.content_sha256() == h
    r = p.model_copy(update={"max_cycle_ms": 999})
    assert r.content_sha256() != h


def test_status_codes():
    assert int(ToolStatus.NOT_EXECUTED) == 0 and int(ToolStatus.NG) == 2 and int(ToolStatus.REPORT_ONLY) == 4
    assert int(TotalStatus.CHALLENGE_FAIL) == 8
    assert value_is_valid(ToolStatus.OK) and not value_is_valid(ToolStatus.NOT_EXECUTED)
