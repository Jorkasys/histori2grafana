import base64
from dataclasses import replace
import struct
import zlib

import pytest
from pydantic import ValidationError

from app.diagram_images import normalize_image, PNG, SVG
from app.diagrams import Drawing, Scene
from app.main import create_app
from conftest import admin_client


def uri(data, prefix=SVG):
    return prefix + base64.b64encode(data).decode()


def raster():
    def chunk(key, data):
        return struct.pack(">I", len(data)) + key + data + struct.pack(">I", zlib.crc32(key + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\xff\xff\xff\xff")) + chunk(b"IEND", b""))


ICON = uri(b'<svg xmlns="http://www.w3.org/2000/svg" width="72" height="36">'
           b'<g fill="#509"><path d="M1 1L12 3Z"/></g></svg>')
NODE = dict(id=1, label="A", x=1, y=1, kind="image")


@pytest.mark.parametrize("bad", [
    "https://example.invalid/a.png", PNG + "?", uri(raster()[:-1], PNG), uri(raster()+b"X", PNG),
    uri(b'<svg><script/></svg>'), uri(b'<svg><path onclick="x"/></svg>'),
    uri(b'<svg><image href="a"/></svg>'), uri(b'<svg><rect fill="url(#a)"/></svg>'),
    uri(b'<!DOCTYPE svg><svg/>'), uri(b'<svg><style/></svg>'), uri(b'<svg><foreignObject/></svg>'),
    uri(b'<svg><g>' + 256*b'<rect/>' + b'</g></svg>'), uri(b'<svg viewBox="0 0 0 0"/>'),
])
def test_reject_unsupported_image_in_versions_and_drafts(bad):
    for model in [Scene, Drawing]:
        with pytest.raises(ValidationError):
            model(name="A", nodes=[{**NODE,"image":bad}])


def test_image_constraints():
    assert Drawing(name="A", nodes=[NODE])
    with pytest.raises(ValidationError):
        Scene(name="A", nodes=[NODE])
    with pytest.raises(ValidationError):
        Scene(name="A", nodes=[{**NODE,"kind":"ellipse","image":ICON}])
    with pytest.raises(ValidationError):
        Drawing(name="A", nodes=[{**NODE, "id":i+1, "image":uri(
            b'<svg><path d="M0 0'+b'L1 2'*14000+b'"/></svg>')} for i in range(4)])
    for value in (ICON, uri(raster(), PNG)):
        assert normalize_image(normalize_image(value)) == normalize_image(value)


def test_local_image_roundtrip(test_settings, tmp_path):
    base = "/api/v2/diagrams"
    with admin_client(create_app(replace(test_settings, dashboards_dir=str(tmp_path/"boards")))) as client:
        assert client.post(base+"/images", json={"image":uri(b"<svg><a/></svg>")}).status_code == 422
        image = client.post(base+"/images", json={"image":ICON}).json()["image"]
        assert image == normalize_image(ICON)
        scene = {"name":"A","nodes":[{**NODE,"image":image}]}
        result = client.post(base,json={"scene":scene}).json()
        key = result["diagram_id"]
        saved = client.get(f"{base}/{key}").json()
        assert saved["scene"]["nodes"][0]["image"] == image
        preview = client.post("/api/v2/dashboards/preview",
                              json={"template":"diagram","diagram_id":key,"diagram_version":1})
        assert preview.is_success and image not in preview.text
        assert "Изображения" in preview.json()["limitations"]
