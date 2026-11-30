#!/usr/bin/env python3
"""Encode PNG frames into a compact looping GIF.

- One shared palette for all frames (no colour flicker).
- Each frame stores only the bounding box of pixels that changed, and unchanged
  pixels inside that box are written as a transparent index, which LZW
  compresses to almost nothing (similar to `gifsicle -O3`).

Pillow does the LZW encoding of each cropped frame; this script stitches the
frames into one GIF with the right offsets, delays and transparency.

Usage: python3 encode.py <frames_dir> <out.gif> [fps=12.5]
Requires Pillow + numpy.
"""
import io
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image

frames_dir = Path(sys.argv[1])
out = Path(sys.argv[2])
fps = float(sys.argv[3]) if len(sys.argv) > 3 else 12.5
TRANSPARENT = 255

paths = sorted(frames_dir.glob("f*.png"))
imgs = [Image.open(p).convert("RGB") for p in paths]
W, H = imgs[0].size

# Shared 255-colour palette from a mosaic of evenly spaced frames; index 255 is reserved for "unchanged".
sample = imgs[:: max(1, len(imgs) // 28)]
mosaic = Image.new("RGB", (W, H * len(sample)))
for i, im in enumerate(sample):
    mosaic.paste(im, (0, i * H))
pal_img = mosaic.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
palette = (pal_img.getpalette()[: 255 * 3] + [0, 0, 0] * 256)[: 256 * 3]
pal_img.putpalette(palette)

idx = [np.asarray(im.quantize(palette=pal_img, dither=Image.Dither.NONE)) for im in imgs]


def lzw_image_data(arr: np.ndarray) -> bytes:
    """Return the LZW-coded image data block (min code size + sub-blocks) for a palette array."""
    im = Image.fromarray(arr.astype(np.uint8), mode="P")
    im.putpalette(palette)
    buf = io.BytesIO()
    im.save(buf, format="GIF", optimize=False, interlace=False)
    b = buf.getvalue()
    pos = 13
    flags = b[10]
    if flags & 0x80:
        pos += 3 * (2 ** ((flags & 7) + 1))
    while True:
        tag = b[pos]
        if tag == 0x21:  # extension: skip label + sub-blocks
            pos += 2
            while b[pos]:
                pos += b[pos] + 1
            pos += 1
        elif tag == 0x2C:
            lflags = b[pos + 9]
            pos += 10
            if lflags & 0xC0:
                raise RuntimeError("unexpected local colour table or interlacing")
            start = pos
            pos += 1  # LZW minimum code size
            while b[pos]:
                pos += b[pos] + 1
            return b[start : pos + 1]
        else:
            raise RuntimeError(f"unexpected GIF block 0x{tag:02x}")


delay_cs = round(100 / fps)
frames = []  # (x, y, arr, delay)
prev = None
for cur in idx:
    if prev is None:
        frames.append([0, 0, cur, delay_cs])
        prev = cur
        continue
    diff = cur != prev
    if not diff.any():
        frames[-1][3] += delay_cs  # identical frame: just extend the previous delay
        continue
    ys, xs = np.nonzero(diff)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    crop = cur[y0:y1, x0:x1].copy()
    crop[~diff[y0:y1, x0:x1]] = TRANSPARENT
    frames.append([int(x0), int(y0), crop, delay_cs])
    prev = cur

with open(out, "wb") as f:
    f.write(b"GIF89a")
    f.write(struct.pack("<HHBBB", W, H, 0xF7, 0, 0))  # global colour table, 256 entries
    f.write(bytes(palette))
    f.write(b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00")  # loop forever
    for i, (x, y, arr, delay) in enumerate(frames):
        h, w = arr.shape
        has_t = i > 0
        # Graphic Control Extension: disposal=1 (leave in place), optional transparency
        f.write(struct.pack("<BBBBHBB", 0x21, 0xF9, 4, (1 << 2) | int(has_t), delay, TRANSPARENT, 0))
        f.write(struct.pack("<BHHHHB", 0x2C, x, y, w, h, 0))
        f.write(lzw_image_data(arr))
    f.write(b"\x3B")

print(f"{out}: {len(imgs)} source frames -> {len(frames)} GIF frames, {out.stat().st_size / 1e6:.2f} MB")
