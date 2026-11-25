"""Built-in GigE Vision driver: pixel formats (PFNC codes, packed layouts, Bayer orientation)."""
import cv2
import numpy as np
import pytest

from clcvision.acquisition.gige import pixels
from clcvision.acquisition.gige.pixels import (
    BY_CODE,
    BY_NAME,
    PixelFormatError,
    convert,
    deep_values,
    encode,
)


def test_pfnc_codes_carry_their_bits_per_pixel():
    # PFNC: bits 16-23 of the code are the effective bits per pixel on the wire
    for pf in BY_CODE.values():
        assert (pf.code >> 16) & 0xFF == pf.bits_per_pixel, pf.name
    assert BY_NAME["Mono8"].code == 0x01080001 and BY_NAME["BayerRG8"].code == 0x01080009
    assert BY_NAME["YUV422Packed"] is BY_NAME["YUV422_8_UYVY"] and BY_NAME["RGB8Packed"].code == 0x02180014
    assert pixels.payload_bytes("Mono12Packed", 4, 2) == 12 and pixels.payload_bytes("Mono10p", 4, 1) == 5


def test_mono12packed_bytes_follow_gige_vision_layout():
    # pixel 0 = 0xABC, pixel 1 = 0x123 -> byte0 = AB, byte1 = (p1 low nibble << 4) | p0 low nibble, byte2 = 12
    data = bytes([0xAB, 0x3C, 0x12])
    assert deep_values(data, 2, 1, "Mono12Packed").tolist() == [[0xABC, 0x123]]
    assert encode(np.array([[0xABC, 0x123]]), "Mono12Packed") == data


def test_mono10packed_bytes_follow_gige_vision_layout():
    # pixel 0 = 0x2AB (bits 9..2 = 0xAA, low 2 = 3), pixel 1 = 0x155 (bits 9..2 = 0x55, low 2 = 1)
    data = bytes([0xAA, 0x13, 0x55])
    assert deep_values(data, 2, 1, "Mono10Packed").tolist() == [[0x2AB, 0x155]]
    assert encode(np.array([[0x2AB, 0x155]]), "Mono10Packed") == data


def test_pfnc_p_formats_are_lsb_first_bit_streams():
    # Mono12p: p0 = 0xABC, p1 = 0x123 -> BC, 3A, 12
    assert deep_values(bytes([0xBC, 0x3A, 0x12]), 2, 1, "Mono12p").tolist() == [[0xABC, 0x123]]
    # Mono10p: 4 pixels 0x3FF, 0x000, 0x155, 0x2AA -> bit stream little-endian
    stream = 0x3FF | (0x000 << 10) | (0x155 << 20) | (0x2AA << 30)
    data = stream.to_bytes(5, "little")
    assert deep_values(data, 4, 1, "Mono10p").tolist() == [[0x3FF, 0x000, 0x155, 0x2AA]]
    assert encode(np.array([[0x3FF, 0, 0x155, 0x2AA]]), "Mono10p") == data


@pytest.mark.parametrize("name", sorted(n for n in BY_NAME if not n.endswith("Packed") or n.startswith(("Mono", "Bayer"))))
def test_every_format_round_trips(name):
    pf = BY_NAME[name]
    rng = np.random.default_rng(7)
    if pf.colour and pf.bayer is None:
        values = rng.integers(0, 256, (6, 8, 3), dtype=np.uint8)
        data = encode(values, name)
        assert len(data) == pixels.payload_bytes(name, 8, 6)
        image, depth = convert(data, 8, 6, name)
        assert image.shape == (6, 8, 3) and image.dtype == np.uint8 and depth == 8
        if pf.storage in ("rgb8", "bgr8"):
            assert np.array_equal(image, values)
        return
    values = rng.integers(0, 1 << pf.bits, (6, 8)).astype(np.uint16)
    data = encode(values, name)
    assert len(data) == pixels.payload_bytes(name, 8, 6)
    assert np.array_equal(deep_values(data, 8, 6, name).astype(np.uint16), values)
    image, depth = convert(data, 8, 6, name)
    assert depth == pf.bits
    if pf.bayer is not None:
        assert image.shape == (6, 8, 3) and image.dtype == np.uint8
    elif pf.bits == 8:
        assert image.dtype == np.uint8 and np.array_equal(image, values)
    else:
        assert image.dtype == np.uint16 and np.array_equal(image >> (16 - pf.bits), values)


@pytest.mark.parametrize("pattern", ["RG", "GR", "GB", "BG"])
@pytest.mark.parametrize("bits", [8, 12])
def test_bayer_orientation_gives_the_true_colour(pattern, bits):
    # a flat orange patch sampled with the GenICam pattern must demosaic back to orange (B 40, G 120, R 220)
    bgr = np.zeros((16, 16, 3), np.uint8)
    bgr[:] = (40, 120, 220)
    raw = pixels.mosaic(bgr, pattern).astype(np.uint32)
    name = f"Bayer{pattern}{bits}"
    if bits == 12:
        raw = raw * 4095 // 255
    image, _ = convert(encode(raw, name), 16, 16, name)
    centre = image[6:10, 6:10].reshape(-1, 3).mean(axis=0)
    assert np.allclose(centre, (40, 120, 220), atol=3), (pattern, centre)


def test_uyvy_and_yuyv_decode_to_the_colour_they_encode():
    bgr = np.zeros((4, 8, 3), np.uint8)
    bgr[:] = (30, 160, 90)
    for name in ("YUV422_8_UYVY", "YUV422_8"):
        image, _ = convert(encode(bgr, name), 8, 4, name)
        assert np.allclose(image.reshape(-1, 3).mean(axis=0), (30, 160, 90), atol=4), name
    uyvy = cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV_UYVY)
    assert encode(bgr, "YUV422Packed") == uyvy.tobytes()


def test_line_padding_and_short_payloads():
    values = np.arange(12, dtype=np.uint8).reshape(3, 4)
    padded = b"".join(values[r].tobytes() + b"\xEE\xEE" for r in range(3))
    image, _ = convert(padded, 4, 3, "Mono8", padding_x=2)
    assert np.array_equal(image, values)
    with pytest.raises(PixelFormatError):
        convert(b"\x00" * 11, 4, 3, "Mono8")
    with pytest.raises(PixelFormatError):
        convert(b"\x00" * 12, 4, 3, 0x7F7F7F7F)
    with pytest.raises(PixelFormatError):
        deep_values(b"\x00" * 10, 3, 1, "Mono10p")
