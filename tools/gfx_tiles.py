#!/usr/bin/env python3
"""Write tiles of the graphics ROMs as a PNG sheet.

usage: gfx_tiles.py ROMSET.zip SIZE FIRST COUNT OUT.png [MAINCPU.BIN PALETTE_ADDRESS]

SIZE is 8, 16 or 32 (pixels a side): 8 for the scroll 1 tiles (the text), 16 for sprites and scroll 2,
32 for scroll 3. FIRST and COUNT are tile codes in hex as the program uses them (the text tiles are
0x4400 plus the character). tools/cps1gfx.py describes the layout.
Without a palette the 15 visible pixel values are grey steps; with MAINCPU.BIN and an address, the 16
words there are the colours. See-through pixels get the sheet background."""
import sys
import cps1gfx

romset, size, first, count, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3], 16), int(sys.argv[4], 16), sys.argv[5]
gfx = cps1gfx.load_gfx(romset)
colours = [(17 * v, 17 * v, 17 * v) for v in range(15)] + [(64, 0, 64)]
if len(sys.argv) > 7:
    colours[:15] = cps1gfx.palette(open(sys.argv[6], "rb").read(), int(sys.argv[7], 16))[:15]
columns = 32 if size == 8 else 16      # sprite and scroll tiles of one picture follow each other in rows of 16 codes
lines = (count + columns - 1) // columns
cell = size + 1
width, height = columns * cell + 1, lines * cell + 1
image = [bytearray(colours[15] * width) for _ in range(height)]
for n in range(count):
    x0, y0 = 1 + (n % columns) * cell, 1 + (n // columns) * cell
    for y, row in enumerate(cps1gfx.tile(gfx, size, first + n)):
        for x, value in enumerate(row):
            image[y0 + y][3 * (x0 + x):3 * (x0 + x) + 3] = bytes(colours[value])
cps1gfx.write_png(out, image)
