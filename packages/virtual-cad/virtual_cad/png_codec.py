"""Small deterministic RGBA PNG encoder and bounded decal decoder."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = 64 * 1024 * 1024
MAX_DECAL_DIMENSION = 4096


class PngError(ValueError):
    """PNG data is malformed, unsupported, or outside deterministic bounds."""


@dataclass(frozen=True)
class RgbaImage:
    width: int
    height: int
    pixels: bytes


def encode_rgba_png(width: int, height: int, pixels: bytes) -> bytes:
    if (
        isinstance(width, bool)
        or isinstance(height, bool)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or not 1 <= width <= 4096
        or not 1 <= height <= 4096
    ):
        raise PngError("PNG dimensions are invalid")
    if not isinstance(pixels, bytes) or len(pixels) != width * height * 4:
        raise PngError("RGBA pixel buffer length is invalid")
    raw = b"".join(
        b"\x00" + pixels[row * width * 4 : (row + 1) * width * 4]
        for row in range(height)
    )
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return PNG_SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw, 9)) + _chunk(b"IEND", b"")


def decode_png(data: bytes) -> RgbaImage:
    if not isinstance(data, bytes) or not data.startswith(PNG_SIGNATURE) or len(data) > MAX_PNG_BYTES:
        raise PngError("PNG signature or byte bound is invalid")
    position = len(PNG_SIGNATURE)
    header: tuple[int, ...] | None = None
    compressed = bytearray()
    saw_end = False
    while position < len(data):
        if position + 12 > len(data):
            raise PngError("PNG chunk is truncated")
        length = struct.unpack_from(">I", data, position)[0]
        chunk_type = data[position + 4 : position + 8]
        end = position + 12 + length
        if length > MAX_PNG_BYTES or end > len(data):
            raise PngError("PNG chunk violates its bound")
        payload = data[position + 8 : position + 8 + length]
        expected_crc = struct.unpack_from(">I", data, position + 8 + length)[0]
        if zlib.crc32(chunk_type + payload) & 0xFFFFFFFF != expected_crc:
            raise PngError("PNG chunk CRC is invalid")
        if chunk_type == b"IHDR":
            if header is not None or length != 13:
                raise PngError("PNG IHDR is invalid")
            header = struct.unpack(">IIBBBBB", payload)
        elif chunk_type == b"IDAT":
            compressed.extend(payload)
            if len(compressed) > MAX_PNG_BYTES:
                raise PngError("PNG compressed data exceeds its bound")
        elif chunk_type == b"IEND":
            if payload or end != len(data):
                raise PngError("PNG IEND is invalid")
            saw_end = True
        elif chunk_type[0] & 0x20 == 0:
            raise PngError("PNG contains an unsupported critical chunk")
        position = end
    if header is None or not saw_end:
        raise PngError("PNG is missing IHDR or IEND")
    width, height, depth, color_type, compression, filtering, interlace = header
    if (
        not 1 <= width <= MAX_DECAL_DIMENSION
        or not 1 <= height <= MAX_DECAL_DIMENSION
        or depth != 8
        or color_type not in {2, 6}
        or compression != 0
        or filtering != 0
        or interlace != 0
    ):
        raise PngError("PNG format is unsupported for a bounded decal")
    channels = 4 if color_type == 6 else 3
    expected = height * (1 + width * channels)
    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(bytes(compressed), expected + 1)
        raw += decompressor.flush()
    except zlib.error as exc:
        raise PngError("PNG image data could not be decompressed") from exc
    if len(raw) != expected or decompressor.unused_data or decompressor.unconsumed_tail:
        raise PngError("PNG decompressed data length is invalid")
    decoded = _unfilter(raw, width, height, channels)
    if channels == 3:
        rgba = bytearray(width * height * 4)
        for source in range(0, len(decoded), 3):
            target = source // 3 * 4
            rgba[target : target + 3] = decoded[source : source + 3]
            rgba[target + 3] = 255
        decoded = bytes(rgba)
    return RgbaImage(width=width, height=height, pixels=decoded)


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def _unfilter(raw: bytes, width: int, height: int, channels: int) -> bytes:
    stride = width * channels
    result = bytearray(height * stride)
    source = 0
    for row in range(height):
        filter_type = raw[source]
        source += 1
        if filter_type not in {0, 1, 2, 3, 4}:
            raise PngError("PNG uses an unsupported scanline filter")
        for column in range(stride):
            value = raw[source]
            source += 1
            left = result[row * stride + column - channels] if column >= channels else 0
            above = result[(row - 1) * stride + column] if row > 0 else 0
            upper_left = (
                result[(row - 1) * stride + column - channels]
                if row > 0 and column >= channels
                else 0
            )
            if filter_type == 1:
                value = (value + left) & 0xFF
            elif filter_type == 2:
                value = (value + above) & 0xFF
            elif filter_type == 3:
                value = (value + ((left + above) // 2)) & 0xFF
            elif filter_type == 4:
                value = (value + _paeth(left, above, upper_left)) & 0xFF
            result[row * stride + column] = value
    return bytes(result)


def _paeth(left: int, above: int, upper_left: int) -> int:
    estimate = left + above - upper_left
    distances = (abs(estimate - left), abs(estimate - above), abs(estimate - upper_left))
    if distances[0] <= distances[1] and distances[0] <= distances[2]:
        return left
    if distances[1] <= distances[2]:
        return above
    return upper_left
