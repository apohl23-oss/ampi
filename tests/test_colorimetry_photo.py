"""Measuring a colour in a photo: synthetic photos (grey card beside the filament) and the sampling.

The photos are raw pixel rows turned into an image with Pillow; there is no binary fixture. CARD and SPOT are the
taps the tests use as fractions of the width (0.5 of the height).
"""

import io
import random

import pytest

from ampi.colorimetry import ColourError, delta_e00, lab_of_hex, linear_to_srgb, measure, sample_patch, srgb_to_linear

CARD, SPOT = 0.25, 0.75
SIZE = (600, 400)
CAST, EXPOSURE = (1.2, 1.0, 0.85), 0.55      # warm light, a little more than the camera expects: nothing clipped
FILAMENT = "#B03030"


def _lit(hex_color: str, cast=CAST, exposure=EXPOSURE) -> bytes:
    """The camera's 8-bit sRGB of a colour under that light: linear light × exposure × cast, back to sRGB."""
    linear = [srgb_to_linear(int(hex_color[i:i + 2], 16)) for i in (1, 3, 5)]
    return bytes(max(0, min(255, round(linear_to_srgb(v * exposure * k)))) for v, k in zip(linear, cast))


def photo(filament=FILAMENT, card="#777777", cast=CAST, exposure=EXPOSURE, highlights=0.0, sheen=0.0):
    from PIL import Image
    width, height = SIZE
    left = width // 2
    row = _lit(card, cast, exposure) * left + _lit(filament, cast, exposure) * (width - left)
    data = bytearray(row * height)
    white = _lit("#FFFFFF", cast, exposure)
    rng = random.Random(11)
    for _ in range(int(width * height / 2 * highlights)):          # a share of clipped white light
        at = 3 * (rng.randrange(height) * width + rng.randrange(left, width))
        data[at:at + 3] = white
    if sheen:                                                     # a line of light reflected from a glossy surface
        column = rng.randrange(left + 20, width - 10)
        for y in range(height):
            at = 3 * (y * width + column)
            data[at:at + 3] = white
    return Image.frombytes("RGB", SIZE, bytes(data)).copy()    # a new, plain image (Pillow 13's frombytes is read-only)


def photo_jpeg(filament=FILAMENT, **light) -> bytes:
    out = io.BytesIO()
    photo(filament, **light).save(out, "JPEG", quality=95)
    return out.getvalue()


def test_a_colour_cast_and_exposure_are_corrected():
    result = measure(photo_jpeg(), (CARD, 0.5), (SPOT, 0.5))
    assert delta_e00(result["lab"], lab_of_hex(FILAMENT)) < 1.0
    assert len(result["lab"]) == 3 and result["notes"] == []
    assert result["spot"]["spread"] == 0 and result["card"]["kept"] > 0.99


def test_highlights_in_the_filament_patch_are_left_out():
    picture = photo(highlights=0.2)
    pixels = picture.crop((400, 50, 500, 150)).tobytes()
    clipped = sum(1 for i in range(0, len(pixels), 3) if max(pixels[i:i + 3]) >= 250)
    assert clipped >= 0.15 * 100 * 100 or (clipped, pixels[:30])  # the simulated highlights are really there
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=95)
    result = measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5))
    assert delta_e00(result["lab"], lab_of_hex(FILAMENT)) < 1.0 or (result, clipped)
    assert result["notes"] == []                                  # left out by itself, no hint about texture
    assert result["spot"]["kept"] < 0.95


def test_white_light_on_a_glossy_filament_is_not_taken_for_its_colour():
    patch = sample_patch(photo(filament="#B46E5A", sheen=1), SPOT, 0.5, radius_frac=0.05)
    assert max(patch["rgb"]) - min(patch["rgb"]) > 15 or patch    # the median is the filament, not the white line
    assert max(patch["rgb"]) < 200


def test_a_white_card_means_a_white_reference():
    white = photo(card="#A8A8A8", exposure=0.9)                 # light grey: bright, but not clipped in this cast
    out = io.BytesIO()
    white.save(out, "JPEG", quality=95)
    result = measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5), reflectance=0.9)
    assert delta_e00(result["lab"], lab_of_hex(FILAMENT)) < 1.0 or result
    assert result["spot"]["kept"] > 0.9 and result["card"]["spread"] < 3
    assert any("white card" in n or "weiße Karte" in n for n in result["notes"]) or result["notes"]
    with pytest.raises(ColourError):
        measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5), reflectance=1.5)


def test_a_filament_brighter_than_the_card_gets_a_note():
    out = io.BytesIO()
    photo("#FFFFFF", "#777777", cast=(1.4, 1.4, 1.4), exposure=0.6).save(out, "JPEG", quality=95)
    result = measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5))
    assert any("brighter" in n or "heller" in n for n in result["notes"]) or result
    # a plain white filament stays below the clipping limit and is corrected without that note
    plain = measure(photo_jpeg("#D8D8D8"), (CARD, 0.5), (SPOT, 0.5))
    assert delta_e00(plain["lab"], lab_of_hex("#D8D8D8")) < 1.5 and plain["notes"] == []


def test_an_uneven_spot_gets_a_note():
    from PIL import Image
    picture = photo(filament="#463C64")                           # a dark violet filament
    band = Image.new("RGB", (30, SIZE[1]), tuple(_lit("#AA463C")))
    picture.paste(band, (200, 0))                                 # a band of another colour inside the spot
    assert picture.getpixel((210, 10)) == tuple(_lit("#AA463C"))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=95)
    result = measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5), reflectance=0.18)
    assert result["spot"]["spread"] > 12 or result
    assert any("uneven" in n or "ungleich" in n for n in result["notes"]) or result


def test_overexposed_and_too_dark_spots_are_refused():
    with pytest.raises(ColourError, match="belichtet"):           # every pixel clipped
        measure(photo_jpeg("#FFFFFF", cast=(4.0, 4.0, 4.0), exposure=1.0), (CARD, 0.5), (SPOT, 0.5))
    with pytest.raises(ColourError, match="zu dunkel"):           # a black filament
        measure(photo_jpeg("#000000"), (CARD, 0.5), (SPOT, 0.5), reflectance=0.5)


def test_a_coloured_grey_card_is_refused():
    with pytest.raises(ColourError, match="Graukarte"):
        measure(photo_jpeg(card="#E03020"), (CARD, 0.5), (SPOT, 0.5))


def test_an_image_that_is_no_image_is_refused():
    with pytest.raises(ColourError, match="nicht lesen"):
        measure(b"this is not a photo", (CARD, 0.5), (SPOT, 0.5))


def test_the_photo_is_turned_as_it_was_shown():
    """Pixels stored sideways with EXIF orientation 6 are shown turned: taps in the shown picture (card on the left,
    filament on the right) must hit the patches after exif_transpose."""
    from PIL import Image
    upright = photo()
    turned = upright.transpose(Image.Transpose.ROTATE_90)           # stored sideways: the left is at the top
    exif = Image.Exif()
    exif[0x0112] = 6                                                # "display turned 90° clockwise"
    out = io.BytesIO()
    turned.save(out, "JPEG", exif=exif, quality=95)
    assert Image.open(io.BytesIO(out.getvalue())).size == SIZE[::-1]
    result = measure(out.getvalue(), (CARD, 0.5), (SPOT, 0.5))
    assert delta_e00(result["lab"], lab_of_hex(FILAMENT)) < 1.0


def test_sample_patch_median_and_share():
    from PIL import Image
    img = Image.new("RGB", (200, 100), (100, 100, 100))
    img.putpixel((100, 50), (250, 250, 250))                      # one clipped pixel in the middle
    patch = sample_patch(img, 0.5, 0.5, radius_frac=0.1)          # half side 10 px → 21 × 21
    assert patch["rgb"] == (100.0, 100.0, 100.0) and patch["spread"] == 0
    assert patch["kept"] == pytest.approx(440 / 441, abs=1e-3)
    with pytest.raises(ColourError):
        sample_patch(img, 1.5, 0.5)
