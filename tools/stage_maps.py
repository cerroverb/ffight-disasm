#!/usr/bin/env python3
"""Draw the block maps of the stages and list the tiles they use.

usage: stage_maps.py ROMSET.zip MAINCPU.BIN OUTDIR

For each stage 0 to 9 and each of the layers scroll 2 and scroll 3 the program has a block map
(scroll2_block_map_stage_N, scroll3_block_map_stage_N): one byte per block of 256 by 256 pixels, the
number of a block of tile entries. A scroll 2 block is 0x400 bytes at scroll2_tile_blocks (0x090000):
16 rows of 16 entries; a scroll 3 block is 0x100 bytes at scroll3_tile_blocks (0x080000): 8 rows
of 8 entries. An entry is a tile word and an attribute word; the tile number is the word plus 0x3000
(scroll 2, 16 pixels) or plus 0x980 (scroll 3, 32 pixels), attribute bits 0-4 pick one of the 32
palettes of the layer, bits 5 and 6 flip the tile in x and y (scroll2_draw_column, scroll3_draw_column;
the attribute bits as in MAME's CPS1 video code). The palettes are the 32 of the stage entry of
stage_palettes_scroll2_data and stage_palettes_scroll3_data.
The map byte of a position is picked by the routine of layer_map_block that the stage word of
scroll2_layer_stage_data or scroll3_layer_stage_data selects: byte = row * width + column, with column
and row the position divided by 256 under the masks of that routine (SHAPES below: width and rows).
The row comes from the inverted y of the layer (scroll2_edge_xy), so row 0 is the top row of the picture.
OUTDIR gets stage_N_scroll2.png and stage_N_scroll3.png (map rows that hold only block 0 are left
out) and stage_maps.txt with the blocks of each map and the tiles of each block."""
import os, sys
import cps1gfx

LAYERS = {  # name: (block size in entries, tile size, tile base, block data, block bytes, palette table, maps)
    "scroll2": (16, 16, 0x3000, 0x090000, 0x400, 0x0645CE,
                (0x0C8DE0, 0x0C8DF0, 0x0C8E10, 0x0C8E30, 0x0C8F30, 0x0C8F70, 0x0C9370, 0x0C9380, 0x0C9390, 0x0C93D0, 0x0C93E0)),
    "scroll3": (8, 32, 0x980, 0x080000, 0x100, 0x064612,
                (0x0C93E0, 0x0C93F0, 0x0C95F0, 0x0C9610, 0x0C9650, 0x0C9660, 0x0C9760, 0x0C9770, 0x0C9780, 0x0C97C0, 0x0C9800)),
}
SHAPES = {0x00: (16, 1), 0x02: (16, 2), 0x04: (16, 16), 0x06: (32, 1), 0x08: (32, 4), 0x0a: (8, 8),
          0x0c: (64, 1), 0x0e: (32, 8), 0x10: (64, 16), 0x12: (128, 4)}      # layer_map_block_14_NN: width, rows
SHAPE_WORDS = {"scroll2": 0x0624D6, "scroll3": 0x062530}                      # scrollN_layer_stage_data
gfx = cps1gfx.load_gfx(sys.argv[1])
rom = open(sys.argv[2], "rb").read()
out = sys.argv[3]
os.makedirs(out, exist_ok=True)
word = lambda a: rom[a] << 8 | rom[a + 1]
report = []
for layer, (entries, size, base, blocks, block_bytes, palette_table, maps) in LAYERS.items():
    used_by = {}
    for stage in range(10):
        start, end = maps[stage], maps[stage + 1]
        table = int.from_bytes(rom[palette_table + 4 * stage:palette_table + 4 * stage + 4], "big")
        palettes = [cps1gfx.palette(rom, table + 32 * n) for n in range(32)]
        width, rows = SHAPES[word(SHAPE_WORDS[layer] + 2 * stage)]
        if width * rows > end - start:
            sys.exit(f"stage {stage} {layer}: the map is shorter than its shape")
        lines = [rom[start + r * width:start + (r + 1) * width] for r in range(rows)]
        lines = [line for line in lines if any(line)]
        side = entries * size
        image = [bytearray(3 * width * side) for _ in range(len(lines) * side)]
        numbers = []
        for row, line in enumerate(lines):
            for column, number in enumerate(line):
                if number not in numbers:
                    numbers.append(number)
                for ex in range(entries):
                    for ey in range(entries):
                        entry = blocks + number * block_bytes + ey * 4 * entries + ex * 4
                        code, attribute = word(entry) + base, word(entry + 2)
                        used_by.setdefault(code, set()).add(stage)
                        colours = palettes[attribute & 0x1f]
                        pixels = cps1gfx.tile(gfx, size, code)
                        if attribute & 0x40:
                            pixels = pixels[::-1]
                        for y, pixel_row in enumerate(pixels):
                            if attribute & 0x20:
                                pixel_row = pixel_row[::-1]
                            target = image[row * side + ey * size + y]
                            x0 = 3 * (column * side + ex * size)
                            target[x0:x0 + 3 * size] = b"".join(bytes(colours[v]) if v != 15 else b"\0\0\0" for v in pixel_row)
        if lines:
            cps1gfx.write_png(os.path.join(out, f"stage_{stage}_{layer}.png"), image)
        report.append(f"stage {stage} {layer}: map 0x{start:06X} to 0x{end - 1:06X}, {width} blocks wide, {len(lines)} rows with blocks, "
                      f"{len(numbers)} different blocks: " + " ".join(f"{n:02x}" for n in numbers))
        for number in sorted(numbers):
            a = blocks + number * block_bytes
            codes = sorted({word(a + 4 * i) + base for i in range(entries * entries)})
            report.append(f"    block {number:02x} at 0x{a:06X}: {len(codes)} different tiles, 0x{codes[0]:04x} to 0x{codes[-1]:04x}")
    report.append(f"{layer}: {len(used_by)} different tiles in the maps of all stages")
    for code in sorted(used_by):
        report.append(f"    tile 0x{code:04x}: stages " + " ".join(str(s) for s in sorted(used_by[code])))
open(os.path.join(out, "stage_maps.txt"), "w").write("\n".join(report) + "\n")
