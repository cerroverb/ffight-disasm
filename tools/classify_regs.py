#!/usr/bin/env python3
"""Turn the logs of bot/reg_taps.lua into tools/operand_kinds.txt.

usage: classify_regs.py LOG... > tools/operand_kinds.txt

A log line is "ADDRESS REGISTER VALUE BYTE12 BYTE13". For each instruction and register the values of all
logs are put into kinds: an object slot by its pool (the type is BYTE13 of the slot), a named work area
that tools/object_fields.txt or tools/gen.py gives a scope, or something else (video RAM, ROM, other RAM).
A line is written only when every value seen has a kind and the kinds agree: "player", the common fields
of the object families ("common"), "handler", "child", "obj40", "unique", or the scope of the area. The
type of a slot is not used: code that was seen with one type only may serve others."""
import collections, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# pool start, slot count, slot size, family (tools/ram.txt)
POOLS = ((0xff8568, 2, 0xc0, "player"), (0xff86e8, 13, 0xc0, "enemy"), (0xff90a8, 6, 0xc0, "weapon"),
         (0xff9528, 8, 0xc0, "boss"), (0xff9b28, 30, 0xc0, "handler"), (0xffb228, 1, 0xc0, "unique"),
         (0xffb2e8, 16, 0xc0, "container"), (0xffbee8, 10, 0xc0, "item"), (0xffc668, 30, 0x40, "obj40"),
         (0xff3000, 0x10e, 0x40, "child"))
OBJECTS = ("player", "enemy", "weapon", "boss", "container", "item")     # families that share the common fields

ram = {}
for line in open(os.path.join(ROOT, "tools", "ram.txt")):
    parts = line.split("#")[0].split()
    if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]{6}", parts[0]):
        ram[parts[1]] = int(parts[0], 16)
areas = {}                                      # address of a work area -> scope
gen = open(os.path.join(ROOT, "tools", "gen.py")).read()
for name, scope in re.findall(r'"(ram_\w+)": "(\w+)"', gen[gen.index("AREA_FAMILIES = {"):gen.index("A6_AREA")]):
    areas[ram[name]] = scope
for line in open(os.path.join(ROOT, "tools", "object_fields.txt")):
    parts = line.split("#")[0].split()
    if parts[:1] == ["@pool"]:
        areas[ram[parts[1]]] = parts[2]


def kind_of(value, type_byte):
    for start, count, size, family in POOLS:
        if start <= value < start + count * size:
            return (family, type_byte) if (value - start) % size == 0 else None
    return ("area", areas[value]) if value in areas else None


seen = collections.defaultdict(set)
for path in sys.argv[1:]:
    for line in open(path):
        a, reg, value, _, type_byte = line.split()
        seen[(int(a, 16), reg)].add(kind_of(int(value, 16), int(type_byte, 16)))
print("# What an address register pointed to at an instruction in MAME runs (bot/reg_taps.lua), written by")
print("# tools/classify_regs.py. ADDRESS REGISTER KIND  # how many kinds of slot were seen.")
print("# tools/gen.py uses a line only for operands that its own rules left as numbers.")
for (a, reg), kinds in sorted(seen.items()):
    if None in kinds:
        continue
    families = {family for family, _ in kinds}
    if families == {"area"}:
        scopes = {scope for _, scope in kinds}
        kind = scopes.pop() if len(scopes) == 1 else None
    elif families == {"player"}:
        kind = "player"
    elif families <= set(OBJECTS):
        kind = "common"
    elif len(families) == 1 and families <= {"handler", "child", "obj40", "unique"}:
        kind = families.pop()
    else:
        kind = None
    if kind:
        print(f"{a:06X} {reg} {kind}  # {len(kinds)} seen")
