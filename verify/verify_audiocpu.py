#!/usr/bin/env python3
# Verifies the rebuilt Z80 sound ROM against the SHA-1 of ff_09.12b in the MAME ffight set
# (zip CRC32 b8367eb5). Compare with the ff_09.12b line of MAME cps1.cpp ROM_START( ffight ) when updating.
import hashlib, sys
EXPECT = "ec3db29fdd6200e9a8f4f8073a7e34aef731354f"
# SHA-256 computed from a file with that SHA-1 (MAME lists none): a second hash of the same bytes
EXPECT256 = "07c0fdf83581da618a730a3de88aa44f7fedea1c283979ac73a1449b1b39ee17"
b = open(sys.argv[1], "rb").read()
if len(b) != 0x10000: sys.exit(f"FAIL size {len(b):#x}")
h, h256 = hashlib.sha1(b).hexdigest(), hashlib.sha256(b).hexdigest()
match = h == EXPECT and h256 == EXPECT256
print(f"{'OK  ' if match else 'FAIL'} ff_09.12b {h} sha256 {h256}")
sys.exit(0 if match else 1)
