"""Pure tests for image downscale/data-URL packaging. No network, no model."""

from __future__ import annotations

import base64

from PIL import Image

from locale_pipeline.extract.vision import (
    MAX_IMAGE_DIMENSION, downscale_image, image_to_data_url, image_url_content_part,
    render_self_consistency_variants,
)

from .pdf_fixtures import build_small_png


def _dimensions(png_bytes: bytes) -> tuple[int, int]:
    import io

    with Image.open(io.BytesIO(png_bytes)) as img:
        return img.size


def test_downscale_is_a_noop_when_already_within_bounds():
    small = build_small_png((200, 100))
    out = downscale_image(small, max_dimension=1024)
    assert _dimensions(out) == (200, 100)


def test_downscale_shrinks_the_longest_side_to_the_max_dimension():
    big = Image.new("RGB", (4000, 2000), "white")
    import io

    buf = io.BytesIO()
    big.save(buf, format="PNG")
    out = downscale_image(buf.getvalue(), max_dimension=1000)
    width, height = _dimensions(out)
    assert width == 1000
    assert height == 500  # aspect ratio preserved


def test_image_to_data_url_round_trips():
    png_bytes = build_small_png()
    url = image_to_data_url(png_bytes)
    assert url.startswith("data:image/png;base64,")
    decoded = base64.b64decode(url.split(",", 1)[1])
    assert decoded == png_bytes


def test_image_url_content_part_shape_is_openai_compatible():
    part = image_url_content_part("data:image/png;base64,AAAA")
    assert part == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


def test_self_consistency_variants_are_two_distinct_data_urls():
    variants = render_self_consistency_variants(build_small_png((2000, 1000)))
    assert len(variants) == 2
    assert variants[0] != variants[1]
    for v in variants:
        assert v.startswith("data:image/png;base64,")


def test_self_consistency_variants_use_two_different_render_scales():
    variants = render_self_consistency_variants(build_small_png((2000, 1000)))
    sizes = []
    for v in variants:
        decoded = base64.b64decode(v.split(",", 1)[1])
        sizes.append(_dimensions(decoded))
    assert sizes[0] != sizes[1]
    assert sizes[0][0] == MAX_IMAGE_DIMENSION
