"""Blog image upload and serving: re-encoding without metadata, content-addressed names, headers."""

import asyncio
import hashlib
import io
import struct
import zlib
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1.blog import router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.security import create_access_token

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
URL_RE = r"^/api/v1/blog/media/[0-9a-f]{64}\.(webp|png)$"
HOSTILE_PATHS = ("..%2Fetc%2Fpasswd", "%2e%2e%2f%2e%2e%2fsecret.png", "x.png", "a" * 64 + ".svg")


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "blog_media_dir", tmp_path)
    return tmp_path


@pytest.fixture
async def api(usage_world, media_dir):
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(usage_world):
    user_id = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name, is_admin) "
                "VALUES (:id, :email, 'synthetic', 'Real Name', true)"
            ),
            {"id": user_id, "email": f"{uuid4().hex}@example.invalid"},
        )
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


def encode(fmt, size=(40, 30), **save):
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, fmt, **save)
    return buffer.getvalue()


def png_declaring(width, height):
    """A tiny valid PNG whose header claims a huge canvas (a decompression bomb)."""
    data = bytearray(encode("PNG"))
    data[16:24] = struct.pack(">II", width, height)
    data[29:33] = struct.pack(">I", zlib.crc32(bytes(data[12:29])))
    return bytes(data)


def exif_with_gps():
    exif = Image.Exif()
    exif[0x010F] = "SecretCameraMaker"
    exif[0x8825] = {1: "N", 2: (55.0, 45.0, 21.0), 3: "E", 4: (37.0, 37.0, 4.0)}
    return exif


def upload(api, admin, data, name="pic.png", mime="image/png"):
    return api.post("/api/v1/blog/media", files={"file": (name, data, mime)}, headers=admin)


def stored(media_dir, url):
    return (media_dir / url.rsplit("/", 1)[1]).read_bytes()


def assert_no_metadata(data):
    image = Image.open(io.BytesIO(data))
    assert not image.getexif()
    assert not set(image.info) & {"exif", "xmp", "icc_profile", "comment", "XML:com.adobe.xmp"}
    for marker in (b"Exif", b"SecretCameraMaker", b"ns.adobe.com", b"GPS"):
        assert marker not in data


async def test_png_with_exif_is_reencoded_without_metadata_and_named_by_hash(api, admin, media_dir):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (1, 2, 3)).save(buffer, "PNG", exif=exif_with_gps())
    response = await upload(api, admin, buffer.getvalue())
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"url", "width", "height"}
    assert (body["width"], body["height"]) == (40, 30)
    data = stored(media_dir, body["url"])
    assert body["url"].endswith(hashlib.sha256(data).hexdigest() + ".png")
    assert_no_metadata(data)
    again = await upload(api, admin, buffer.getvalue())
    assert again.json()["url"] == body["url"]
    assert len(list(media_dir.iterdir())) == 1


async def test_jpeg_with_gps_exif_becomes_webp_without_any_metadata(api, admin, media_dir):
    data = encode("JPEG", exif=exif_with_gps())
    assert b"SecretCameraMaker" in data
    response = await upload(api, admin, data, "p.jpg", "image/jpeg")
    assert response.status_code == 201
    url = response.json()["url"]
    assert url.endswith(".webp")
    assert_no_metadata(stored(media_dir, url))


async def test_exif_orientation_is_applied_before_metadata_is_dropped(api, admin, media_dir):
    exif = Image.Exif()
    exif[0x0112] = 6
    response = await upload(api, admin, encode("JPEG", (40, 30), exif=exif), "r.jpg", "image/jpeg")
    assert (response.json()["width"], response.json()["height"]) == (30, 40)


async def test_gif_keeps_first_frame_as_webp(api, admin, media_dir):
    frames = [Image.new("RGB", (20, 20), c) for c in ((255, 0, 0), (0, 255, 0))]
    buffer = io.BytesIO()
    frames[0].save(buffer, "GIF", save_all=True, append_images=frames[1:])
    response = await upload(api, admin, buffer.getvalue(), "a.gif", "image/gif")
    assert response.status_code == 201
    assert response.json()["url"].endswith(".webp")


async def test_rejected_inputs(api, admin, media_dir):
    # Reject TIFF even when the caller labels it as an allowed format.
    assert (await upload(api, admin, encode("TIFF"), "fake.png")).status_code == 415
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    assert (await upload(api, admin, svg, "x.svg", "image/svg+xml")).status_code == 415
    assert (await upload(api, admin, b"just text", "fake.png")).status_code == 415
    assert (await upload(api, admin, encode("PNG", (60, 60))[:-40])).status_code == 400
    assert (await upload(api, admin, b"0" * (5 * 1024 * 1024 + 1))).status_code == 413
    assert (await upload(api, admin, png_declaring(50_000, 50_000))).status_code == 400
    assert (await upload(api, admin, png_declaring(7_000, 7_000))).status_code == 400
    assert list(media_dir.iterdir()) == []


async def test_upload_requires_admin(api, usage_world):
    anonymous = await api.post("/api/v1/blog/media", files={"file": ("a.png", encode("PNG"))})
    assert anonymous.status_code in (401, 403)
    plain = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name) "
                "VALUES (:id, :email, 'synthetic', 'P')"
            ),
            {"id": plain, "email": f"{uuid4().hex}@example.invalid"},
        )
    headers = {"Authorization": f"Bearer {create_access_token(str(plain))}"}
    response = await upload(api, headers, encode("PNG"))
    assert response.status_code == 403


async def test_serving_headers_and_content(api, admin):
    url = (await upload(api, admin, encode("PNG"))).json()["url"]
    response = await api.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        response.headers["content-security-policy"]
        == "default-src 'none'; frame-ancestors 'none'; sandbox"
    )
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("name", HOSTILE_PATHS)
async def test_hostile_or_unknown_names_are_404(api, name):
    assert (await api.get(f"/api/v1/blog/media/{name}")).status_code == 404


async def test_valid_name_without_file_is_404(api):
    assert (await api.get(f"/api/v1/blog/media/{'b' * 64}.png")).status_code == 404


async def test_media_row_is_recorded_without_uploader_in_any_response(api, admin, usage_world):
    body = (await upload(api, admin, encode("PNG", (8, 8)))).json()
    sha = body["url"].rsplit("/", 1)[1].split(".")[0]
    async with usage_world.maker() as db:
        row = (
            (
                await db.execute(
                    text(
                        "SELECT ext, mime, width, height, uploaded_by "
                        "FROM blog_media WHERE sha256 = :s"
                    ),
                    {"s": sha},
                )
            )
            .mappings()
            .one()
        )
    assert (row["ext"], row["mime"], row["width"], row["height"]) == ("png", "image/png", 8, 8)
    assert row["uploaded_by"] is not None
    assert "uploaded_by" not in body


async def test_concurrent_identical_uploads_do_not_collide(api, admin, media_dir):
    data = encode("PNG", (30, 30))
    responses = await asyncio.gather(*(upload(api, admin, data) for _ in range(8)))
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["url"] for r in responses}) == 1
    assert [p.name for p in media_dir.iterdir() if p.name.endswith(".tmp")] == []
