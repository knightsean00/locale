"""Vision path: render -> downscale -> base64 data URL -> OpenAI-compatible
`image_url` content part.

Serves both a scanned/text-less PDF page (already rendered to PNG by
`extract.pdf.render_pdf_page_to_png`) and a standalone image fetched
directly, same functions either way. Host-agnostic by construction
like `extract.llm`: the multimodal content-array shape used here is the
OpenAI spec, not an ollama extension, so nothing in this module names a
specific inference host.
"""

from __future__ import annotations

import base64
import io

from PIL import Image

# Stated maximum dimension (longest side, px) for an image sent to the
# model. This bounds upload size/latency; gemma3:4b resamples
# internally regardless. 1024 keeps a single rendered page comfortably under
# a few hundred KB as PNG.
MAX_IMAGE_DIMENSION = 1024


def downscale_image(image_bytes: bytes, *, max_dimension: int = MAX_IMAGE_DIMENSION) -> bytes:
    """PNG in, PNG out, resized so neither side exceeds `max_dimension`. A
    no-op re-encode if the image is already within bounds."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        width, height = img.size
        scale = min(1.0, max_dimension / max(width, height))
        if scale < 1.0:
            img = img.resize((max(1, round(width * scale)), max(1, round(height * scale))))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()


def image_to_data_url(image_bytes: bytes) -> str:
    """Base64 `data:` URL for the OpenAI-compatible `image_url` content
    part, no upload endpoint, no cloud call, works against any local
    OpenAI-compatible server."""
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def image_url_content_part(data_url: str) -> dict:
    return {"type": "image_url", "image_url": {"url": data_url}}


# Two deliberately different downscale targets for the self-consistency
# guard: re-rendering the SAME page/image at two resolutions
# is cheap ("compute is cheap and we have headroom") and gives the model two
# independently-lossy views to agree or disagree on, rather than calling it
# twice on literally the same bytes at temperature 0 (which mostly just
# repeats the same failure).
SELF_CONSISTENCY_DIMENSIONS: tuple[int, int] = (MAX_IMAGE_DIMENSION, round(MAX_IMAGE_DIMENSION * 0.7))


def render_self_consistency_variants(
    image_bytes: bytes, *, dimensions: tuple[int, int] = SELF_CONSISTENCY_DIMENSIONS,
) -> list[str]:
    """The `image_data_url`s for both self-consistency passes over one
    source image: same image, two render scales."""
    return [image_to_data_url(downscale_image(image_bytes, max_dimension=dim)) for dim in dimensions]
