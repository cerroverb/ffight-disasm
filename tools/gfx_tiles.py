#!/usr/bin/env python3
"""Write tiles of the graphics ROMs as a PNG sheet.

usage: gfx_tiles.py ROMSET.zip SIZE FIRST COUNT OUT.png [MAINCPU.BIN PALETTE_ADDRESS]

SIZE is 8, 16 or 32 (pixels a side): 8 for the scroll 1 tiles (the text), 16 for sprites and scroll 2,
32 for scroll 3. FIRST and COUNT are tile codes in hex as the program uses them (the text tiles are
0x4400 plus the character). A tile of SIZE pixels starts at byte code * SIZE * SIZE / 4 for 16 and 32,
and code * 64 for 8 (an 8-pixel tile uses the first 4 bytes of each 8-byte row).
The four ROMs ff-5m.7a, ff-7m.9a, ff-1m.3a and ff-3m.5a give 2 bytes each in turn (8 bytes a group). In a
row, every 4 bytes hold 8 pixels: byte p is bit plane p, the highest bit the leftmost pixel. This layout
was checked on the text tiles, which show their letters when read this way. Pixel value 15 is see-through
in the game and drawn as the sheet background here.
Without a palette the 15 other values are grey steps. With MAINCPU.BIN and an address, the 16 words
there are used as colours: bits 12-15 brightness, then 4 bits each of red, green and blue, each colour
value times (brightness * 2 + 15) / 45, as MAME's CPS1 video code computes it (not checked on hardware)."""
import struct, sys, zipfile, zlib

romset, size, first, count, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3], 16), int(sys.argv[4], 16), sys.argv[5]
archive = zipfile.ZipFile(romset)
gfx = bytearray(0x200000)
for k, name in enumerate(("ff-5m.7a", "ff-7m.9a", "ff-1m.3a", "ff-3m.5a")):
    data = archive.read(name)
    gfx[2 * k::8] = data[0::2]
    gfx[2 * k + 1::8] = data[1::2]
colours = [(17 * v, 17 * v, 17 * v) for v in range(15)] + [(64, 0, 64)]
if len(sys.argv) > 7:
    rom = open(sys.argv[6], "rb").read()
    address = int(sys.argv[7], 16)
    for i in range(15):
        word = rom[address + 2 * i] << 8 | rom[address + 2 * i + 1]
        bright = (word >> 12) * 2 + 15
        colours[i] = tuple(((word >> shift) & 15) * 17 * bright // 45 for shift in (8, 4, 0))


def pixel_rows(code):
    """size rows of size pixel values of one tile."""
    start, row_bytes = (code * 64, 8) if size == 8 else (code * size * size // 4, size // 2)
    rows = []
    for y in range(size):
        row = gfx[start + y * row_bytes:start + (y + 1) * row_bytes]
        rows.append([sum(((row[4 * (x // 8) + p] >> (7 - x % 8)) & 1) << p for p in range(4)) for x in range(size)])
    return rows


columns = 32 if size == 8 else 16      # sprite and scroll tiles of one picture follow each other in rows of 16 codes
lines = (count + columns - 1) // columns
cell = size + 1
width, height = columns * cell + 1, lines * cell + 1
image = [bytearray(colours[15] * width) for _ in range(height)]
for n in range(count):
    x0, y0 = 1 + (n % columns) * cell, 1 + (n // columns) * cell
    for y, row in enumerate(pixel_rows(first + n)):
        for x, value in enumerate(row):
            image[y0 + y][3 * (x0 + x):3 * (x0 + x) + 3] = bytes(colours[value])


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) \
    + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(row) for row in image), 9)) + chunk(b"IEND", b"")
open(out, "wb").write(png)
