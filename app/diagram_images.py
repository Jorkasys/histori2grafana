"""Статическая графика схем. Исходные файлы и пути не сохраняются."""
import base64
import binascii
import re
import struct
import xml.etree.ElementTree as ET
import zlib

MAX_BYTES = 64 * 1024
MAX_TOTAL = 256 * 1024  # включая кодирование для JSON
SVG = "data:image/svg+xml;base64,"
PNG = "data:image/png;base64,"
NS = "{http://www.w3.org/2000/svg}"
NUMBER = r"[-+]?(?:[0-9]{1,6}(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][-+]?[0-9]{1,2})?"
SHAPES = {
    "svg": {"viewBox", "width", "height"},
    "g": set(), "path": {"d"}, "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"}, "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "y1", "x2", "y2"}, "polygon": {"points"}, "polyline": {"points"},
}
ATTRS = {
    "fill": r"#[a-fA-F0-9]{3,8}|[a-zA-Z]{1,24}", "stroke": r"#[a-fA-F0-9]{3,8}|[a-zA-Z]{1,24}",
    "stroke-linecap": "round|butt|square", "stroke-linejoin": "round|miter|bevel",
    "fill-rule": "evenodd|nonzero", "stroke-width": NUMBER, "opacity": NUMBER,
    "fill-opacity": NUMBER, "stroke-opacity": NUMBER,
}
SPECIAL = {"d": r"[MmZzLlHhVvCcSsQqTtAa0-9eE+., \t\r\n-]+",
           "points": r"[0-9eE+., \t\r\n-]+", "viewBox": r"[0-9eE+., \t\r\n-]+"}


def static_svg(raw: bytes) -> bytes:
    text = raw.decode("utf-8-sig").strip()
    text = re.sub(r"^<\?xml\s+[^?]*\?>", "", text, count=1)
    if "<!" in text or "<?" in text or "\x00" in text or "&" in text:
        raise ValueError("В SVG разрешена только статическая геометрия")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("Ошибка разметки SVG") from exc
    if sum(1 for _ in root.iter()) > 256:
        raise ValueError("В SVG допускается до 256 элементов")

    def clean(node, depth):
        tag = node.tag.removeprefix(NS)
        if (depth > 8 or tag not in SHAPES or (depth == 0) != (tag == "svg")
                or (node.text or "").strip() or (node.tail or "").strip()):
            raise ValueError("Используйте SVG с простыми фигурами без текста и вложений")
        out = ET.Element(tag)
        for key, value in node.attrib.items():
            if key not in ATTRS and key not in SHAPES[tag]:
                raise ValueError("В SVG есть неподдерживаемые атрибуты или ссылки")
            if not re.fullmatch(ATTRS.get(key, SPECIAL.get(key, NUMBER)), value):
                raise ValueError("Недопустимый параметр SVG")
            out.set(key, value)
        for child in node:
            out.append(clean(child, depth + 1))
        return out

    safe = clean(root, 0)
    if safe.get("viewBox") is None:
        safe.set("viewBox", f"0 0 {safe.get('width', '180')} {safe.get('height', '90')}")
    coords = re.split(r"[\s,]+", safe.get("viewBox").strip())
    if (len(coords) != 4 or any(not re.fullmatch(NUMBER, x) for x in coords)
            or not all(0 < float(x) <= 100000 for x in coords[2:])):
        raise ValueError("Проверьте размер viewBox")
    safe.attrib.pop("width", None)
    safe.attrib.pop("height", None)
    safe.set("xmlns", NS[1:-1])
    return ET.tostring(safe, encoding="utf-8")


def static_png(raw: bytes) -> bytes:
    """PNG после canvas. Оставляем только однокадровое RGB/RGBA без метаданных."""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Некорректный PNG")
    pos = 8
    stride = 0
    compressed = bytearray()
    while pos + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, pos)
        end = pos + 8 + size
        if end+4 > len(raw) or zlib.crc32(raw[pos+4:end]) != int.from_bytes(raw[end:end+4], "big"):
            break
        data = raw[pos+8:end]
        pos = end+4
        if kind == b"IHDR" and len(data) == 13 and pos == 33:
            width, height, bits, mode, algorithm, filters, interlace = struct.unpack(">IIBBBBB", data)
            if (not 0 < width <= 512 or not 0 < height <= 512 or bits != 8 or
                    mode not in (2, 6) or algorithm or filters or interlace):
                break
            stride = 1 + width * (3 if mode == 2 else 4)
        elif kind == b"IDAT" and stride:
            compressed.extend(data)
        elif kind == b"IEND" and not size and compressed and pos == len(raw):
            decoder = zlib.decompressobj()
            pixels = decoder.decompress(compressed, stride * height + 1)
            if (len(pixels) != stride * height or not decoder.eof or decoder.unused_data
                    or max(pixels[::stride]) > 4):
                break
            block = b"IDAT" + zlib.compress(pixels)
            return (raw[:33] + struct.pack(">I", len(block)-4) + block +
                    struct.pack(">I", zlib.crc32(block)) + raw[-12:])
        elif kind not in (b"sRGB", b"gAMA", b"pHYs", b"cHRM"):
            break
    raise ValueError("Неподдерживаемый PNG")


def normalize_image(value: str) -> str:
    prefix = next((p for p in (PNG, SVG) if value.startswith(p)), None)
    if not prefix or len(value) > 90000:
        raise ValueError("Допустимы только встроенные PNG или SVG до 64 КиБ")
    try:
        raw = base64.b64decode(value[len(prefix):], validate=True)
        if len(raw) > MAX_BYTES:
            raise ValueError("Размер изображения превышает 64 КиБ")
        clean = static_svg(raw) if prefix == SVG else static_png(raw)
    except (binascii.Error, UnicodeError, zlib.error) as exc:
        raise ValueError("Не удалось прочитать изображение") from exc
    if len(clean) > MAX_BYTES:
        raise ValueError("После обработки изображение превышает 64 КиБ")
    return prefix + base64.b64encode(clean).decode("ascii")
