"""Experiment (GCU_PROBE=1): which tool-result shapes let Gemini see a picture.

Adds a `vision_probe` tool that returns a picture of a random 6-digit
number in one of several shapes. If Gemini reports the right number for a
shape, that shape carries images to the model.
"""

from __future__ import annotations

import base64
import io
import random
import secrets

import mcp.types as types
from PIL import Image, ImageDraw, ImageFont
from starlette.requests import Request
from starlette.responses import Response

_images: dict[str, bytes] = {}


def _make_png(tag: str, log) -> tuple[str, bytes]:
    num = random.randint(100000, 999999)
    img = Image.new("RGB", (800, 400), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 160)
    except OSError:
        font = ImageFont.load_default()
    d.text((60, 110), str(num), fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    iid = secrets.token_urlsafe(12)
    _images[iid] = buf.getvalue()
    log("PROBE variant=%s number=%d image=%s" % (tag, num, iid))
    return iid, buf.getvalue()


def register(mcp, public_url: str, log) -> None:
    @mcp.custom_route("/img/{name}", methods=["GET", "HEAD"])
    async def serve_image(request: Request) -> Response:
        iid = request.path_params["name"].removesuffix(".png")
        png = _images.get(iid)
        log("PROBE image fetch %s from %s -> %s" % (iid, request.client.host if request.client else "?", 200 if png else 404))
        if png is None:
            return Response(status_code=404)
        return Response(content=png, media_type="image/png")

    @mcp.tool(structured_output=False)
    async def vision_probe(variant: str):
        """Test only. Returns a picture showing a 6-digit number, packaged as `variant`: 'image', 'resource', 'link' or 'structured_inline'. Read the number in the picture and report it; if you cannot see a picture, say so."""
        iid, png = _make_png(variant, log)
        b64 = base64.b64encode(png).decode("ascii")
        url = "%s/img/%s.png" % (public_url, iid)
        note = types.TextContent(type="text", text="A picture is attached to this result. Read the 6-digit number in it.")
        structured = None
        if variant == "image":
            content = [note, types.ImageContent(type="image", data=b64, mime_type="image/png")]
        elif variant == "resource":
            blob = types.BlobResourceContents(uri=url, mime_type="image/png", blob=b64)
            content = [note, types.EmbeddedResource(type="resource", resource=blob)]
        elif variant == "link":
            content = [note, types.ResourceLink(type="resource_link", name="picture", uri=url, mime_type="image/png")]
        elif variant == "structured_inline":
            content = [note]
            structured = {"inline_data": {"mime_type": "image/png", "data": b64}}
        else:
            return types.CallToolResult(content=[types.TextContent(type="text", text="Unknown variant")], is_error=True)
        return types.CallToolResult(content=content, structured_content=structured)
