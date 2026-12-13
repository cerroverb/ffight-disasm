"""Graphics ROM helpers shared by tools/gfx_tiles.py and tools/stage_maps.py.

The four ROMs ff-5m.7a, ff-7m.9a, ff-1m.3a and ff-3m.5a give 2 bytes each in turn (8 bytes a group). In a
row of a tile, every 4 bytes hold 8 pixels: byte p is bit plane p, the highest bit the leftmost pixel.
A tile of 16 or 32 pixels starts at byte code * size * size / 2 (size rows of size / 2 bytes); an 8-pixel tile
at code * 64 and uses the first 4 bytes of each 8-byte row. Checked on the text tiles, which show their letters,
and on a MAME snapshot: the sprite tiles of the object list and the scroll 2 tiles of the tilemap, decoded this
way, are the pictures at their screen positions.
Pixel value 15 is see-through in the game.
A palette is 16 words: bits 12-15 brightness, then 4 bits each of red, green and blue; each colour value is
taken times (brightness * 2 + 15) / 45, as MAME's CPS1 video code computes it (not checked on hardware)."""
import struct, zipfile, zlib

ROMS = ("ff-5m.7a", "ff-7m.9a", "ff-1m.3a", "ff-3m.5a")


def load_gfx(romset):
    archive = zipfile.ZipFile(romset)
    gfx = bytearray(0x200000)
    for k, name in enumerate(ROMS):
        data = archive.read(name)
        gfx[2 * k::8] = data[0::2]
        gfx[2 * k + 1::8] = data[1::2]
    return gfx


def tile(gfx, size, code):
    """size rows of size pixel values (0 to 15)."""
    start, row_bytes = (code * 64, 8) if size == 8 else (code * size * size // 2, size // 2)
    rows = []
    for y in range(size):
        row = gfx[start + y * row_bytes:start + (y + 1) * row_bytes]
        rows.append([sum(((row[4 * (x // 8) + p] >> (7 - x % 8)) & 1) << p for p in range(4)) for x in range(size)])
    return rows


def palette(rom, address):
    """The 16 colours of the palette at address of the program ROM as (red, green, blue)."""
    colours = []
    for i in range(16):
        word = rom[address + 2 * i] << 8 | rom[address + 2 * i + 1]
        bright = (word >> 12) * 2 + 15
        colours.append(tuple(((word >> shift) & 15) * 17 * bright // 45 for shift in (8, 4, 0)))
    return colours


def write_png(path, rows):
    """rows: bytearrays of red, green, blue bytes, all of one length."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0)
    open(path, "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                           + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(row) for row in rows), 9))
                           + chunk(b"IEND", b""))
