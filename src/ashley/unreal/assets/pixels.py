"""Decode Windows texture formats with Pillow's maintained DDS codecs."""

import io
import struct

from ashley.core.binary import FormatError

BLOCK_FORMATS = {
    "PF_DXT1": (8, b"DXT1", None),
    "PF_DXT3": (16, b"DXT3", None),
    "PF_DXT5": (16, b"DXT5", None),
    "PF_BC4": (8, b"DX10", 80),
    "PF_BC5": (16, b"DX10", 83),
    "PF_BC7": (16, b"DX10", 98),
}
RAW_FORMATS = {
    "PF_B8G8R8A8": (4, "RGBA", "BGRA"),
    "PF_R8G8B8A8": (4, "RGBA", "RGBA"),
    "PF_G8": (1, "L", "L"),
    "PF_A8": (1, "L", "L"),
}


def decode_mip(mip, pixel_format):
    from PIL import Image

    width, height, data = mip.width, mip.height, mip.data
    if width * height > 64 * 1024 * 1024 or mip.depth != 1:
        raise FormatError("Texture exceeds 2D image allocation limit")
    if pixel_format in RAW_FORMATS:
        stride, mode, raw_mode = RAW_FORMATS[pixel_format]
        if len(data) != width * height * stride:
            raise FormatError("Raw texture byte count disagrees with dimensions")
        image = Image.frombytes(mode, (width, height), data, "raw", raw_mode)
        if pixel_format == "PF_A8":
            alpha = image
            image = Image.new("RGBA", (width, height), (255, 255, 255, 0))
            image.putalpha(alpha)
        return image
    if pixel_format not in BLOCK_FORMATS:
        raise FormatError(f"Unsupported texture pixel format: {pixel_format}")
    stride, fourcc, dxgi = BLOCK_FORMATS[pixel_format]
    expected = max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * stride
    if len(data) != expected:
        raise FormatError("Block texture byte count disagrees with dimensions")
    fields = [124, 0x81007, height, width, len(data), 0, 1] + [0] * 11
    fields += [32, 4, int.from_bytes(fourcc, "little"), 0, 0, 0, 0, 0]
    fields += [0x1000, 0, 0, 0, 0]
    dds = b"DDS " + struct.pack("<31I", *fields)
    if dxgi is not None:
        dds += struct.pack("<5I", dxgi, 3, 0, 1, 0)
    try:
        with Image.open(io.BytesIO(dds + data)) as image:
            return image.convert("RGBA")
    except (OSError, ValueError) as error:
        raise FormatError(f"Failed to decode {pixel_format} mip") from error
