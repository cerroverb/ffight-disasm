#!/usr/bin/env python3
"""List every sprite frame of the 68000 program with the animation scripts that show it and the code or
tables that start those scripts.

usage: frame_catalog.py build/ffight.lst > build/frame_catalog.txt

Reads the assembler listing of the generated source (make writes it), which has the address of every
line, and the comments tools/gen.py writes: "frame 0xADDRESS: format, shape, boxes" at each frame,
"frame data 0xADDRESS" at each script entry (a script runs from its first entry to the next label), and
"animation: ..." at each place that names a script: an instruction with the script as operand, a long
with its address, or a word offset from entry 0 of a table. The user of a script is the routine of the
instruction or the last label before the table. A frame no script entry points to is listed as such."""
import collections, re, sys

frames, script_frames = {}, collections.OrderedDict()
users = collections.defaultdict(set)
address_of, places = {}, []
label, script, routine, table, pending = None, None, None, None, []
for raw in open(sys.argv[1], errors="replace"):
    m = re.match(r"\s*\d+ (?:([0-9a-f]{4,6}) [0-9A-F ]+|\s+)\t(.*)", raw.rstrip("\n"))
    if not m or m.group(2) == "":
        continue
    address, line = m.group(1) and int(m.group(1), 16), m.group(2)
    named = re.match(r"([A-Za-z_]\w*):", line)
    if named:
        label, script = named.group(1), None
        pending.append(label)
        if not re.search(r"_(loop|skip|ret|entry|part|sub|data)(_\d+)?$", label) and not label.startswith("anim_"):
            routine = label
        continue
    if address is None:
        continue
    for name in pending:
        address_of[name] = address
    pending = []
    comment = line.split("|", 1)[1] if "|" in line else ""
    f = re.search(r"frame 0x([0-9A-F]{6}): (format 0x[0-9a-f]+, shape 0x[0-9a-f]+)", comment)
    if f:
        frames[int(f.group(1), 16)] = f.group(2)
    s = re.search(r"animation script 0x([0-9A-F]{6}):", comment)
    if s:
        script = int(s.group(1), 16)
        script_frames[script] = []
    e = re.search(r"frame data 0x([0-9A-F]{6})", comment)
    if e and script is not None:
        script_frames[script].append(int(e.group(1), 16))
    if " entry 0:" in comment:
        table = (address, label)
    if "animation: " in comment:
        places.append((line.split("|")[0], " entry " in comment, table, label, routine))
unresolved = 0
for code, entry, table, label, routine in places:
    long_ = re.match(r"\t\.long\t0x([0-9a-f]+)", code)
    word = re.match(r"\t\.short\t0x([0-9a-f]{4})", code)
    names = [n for n in re.findall(r"[A-Za-z_]\w*", code) if n in address_of]
    if long_:
        target, user = int(long_.group(1), 16), f"{label} (table)"
    elif word and entry and table:
        offset = int(word.group(1), 16)
        target, user = table[0] + (offset - 0x10000 if offset & 0x8000 else offset), f"table at 0x{table[0]:06X} after {table[1]}"
    elif names:
        target, user = address_of[names[0]], routine
    else:
        target = None
    if target in script_frames:
        users[target].add(user)
    else:
        unresolved += 1
shown = collections.defaultdict(list)
for script, entries in script_frames.items():
    for frame in dict.fromkeys(entries):
        shown[frame].append(script)
print(f"{len(frames)} frames, {len(script_frames)} animation scripts; "
      f"{unresolved} of {len(places)} places that name an animation could not be tied to a script")
for frame in sorted(frames):
    print(f"frame 0x{frame:06X}: {frames[frame]}")
    if not shown[frame]:
        print("    no script entry points to it")
    for script in shown[frame]:
        named = sorted(u for u in users[script] if u)
        print(f"    script 0x{script:06X}" + (": " + ", ".join(named) if named else ": no instruction or table entry names it"))
