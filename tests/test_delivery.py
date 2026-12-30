"""Check the pixel data we would actually display, not only the response headers."""

from io import BytesIO
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import Response
from PIL import Image

from videoeditor import check_returns, immich

from .test_safety import serving


def test_delivery_images_reject_damaged_pixels() -> None:
    output = BytesIO()
    with Image.linear_gradient("L").convert("RGB") as image:
        image.save(output, format="JPEG")
    jpeg = output.getvalue()
    short = jpeg[: len(jpeg) * 4 // 5]
    # Pillow can parse a partial JPEG header without decoding the missing scan lines.
    with Image.open(BytesIO(short)) as header:
        assert header.size == (256, 256)
    original, damaged = uuid4(), uuid4()
    app = FastAPI()

    @app.get("/api/assets/{asset}/thumbnail")
    def picture(asset: UUID) -> Response:
        if asset == original:
            return Response(jpeg, media_type="image/jpeg")
        if asset == damaged:
            return Response(short, media_type="image/jpeg")
        return Response(status_code=404)

    with serving(app) as address:
        client = immich.Session(address + "/api", {})
        probe = check_returns.Probe(
            "Preview", "thumbnail?size=preview", check_returns.image_available, ()
        )
        assert check_returns.available(client, original, probe)
        assert not check_returns.available(client, damaged, probe)
        assert not check_returns.available(client, uuid4(), probe)
