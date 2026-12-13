#!/usr/bin/env python3
"""Generate src/audio.s, the Z80 sound program, from ff_09.12b in the MAME ffight set.

Instructions are decoded by GNU objdump (binutils-z80, -m z80); this script only
follows the control flow. The Z80 sees the first 32 KiB of the chip at 0x0000; the
second half (the bank window at 0x8000, MAME cps1.cpp) is all 0xff in this set and
is emitted as data. Code is found by recursive descent from the reset, interrupt
and NMI entries and through the inline jump tables of the dispatcher at 0x0021
(`call 0x0021` followed by 16-bit targets, index in a). Every instruction is
round-trip checked through the assembler, as tools/gen.py does for the 68000 code.

usage: genz80.py ff_09.12b OUT.s
"""
import os, re, subprocess, sys, tempfile

CROSS = os.environ.get("CROSS_Z80", "z80-unknown-coff-")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rom = open(sys.argv[1], "rb").read()
OUT = sys.argv[2]
CODE_END = 0x8000            # fixed ROM window of the Z80
STRIDE = 8                   # see decode_all
DISPATCH = 0x0021            # pop hl; call 0x002d; jp (hl): jumps to entry a of the table after the call


def decode_all():
    """objdump decodes a copy of the ROM in which every address starts its own 8-byte
    chunk: the 4 bytes from that address (the longest Z80 instruction) and 4 zero
    bytes (nop). Whatever the first instruction leaves undecoded ends by chunk offset
    7, so the next chunk always starts on an instruction. Returns {addr: (length, text)}."""
    blob = bytearray()
    for a in range(CODE_END):
        blob += rom[a:a + 4].ljust(4, b"\0") + b"\0" * 4
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "chunks.bin")
        open(path, "wb").write(blob)
        out = subprocess.run([CROSS + "objdump", "-D", "-b", "binary", "-m", "z80", path],
                             capture_output=True, text=True, check=True).stdout
    table = {}
    for line in out.split("\n"):
        m = re.match(r"\s*([0-9a-f]+):\t((?:[0-9a-f]{2} )+)\s*\t(.*)$", line)
        if not m:
            continue
        off = int(m.group(1), 16)
        if off % STRIDE:
            continue
        a = off // STRIDE
        n = len(m.group(2).split())
        text = m.group(3).strip()
        if text.startswith("defb") or a + n > CODE_END:
            continue
        table[a] = (n, text)
    return table


DEC = decode_all()
COND_JP = {0xC2, 0xCA, 0xD2, 0xDA, 0xE2, 0xEA, 0xF2, 0xFA}
COND_CALL = {0xC4, 0xCC, 0xD4, 0xDC, 0xE4, 0xEC, 0xF4, 0xFC}
COND_JR = {0x20, 0x28, 0x30, 0x38, 0x10}
COND_RET = {0xC0, 0xC8, 0xD0, 0xD8, 0xE0, 0xE8, 0xF0, 0xF8}
RST = {0xC7, 0xCF, 0xD7, 0xDF, 0xE7, 0xEF, 0xF7, 0xFF}
RETN = {0x45, 0x4D, 0x55, 0x5D, 0x65, 0x6D, 0x75, 0x7D}


def s8(v):
    return v - 0x100 if v & 0x80 else v


def flow(a):
    """(targets, falls_through, relative) for the instruction at a."""
    b = rom[a]
    nn = rom[a + 1] | rom[a + 2] << 8 if a + 2 < len(rom) else None
    if b == 0xC3:
        return [nn], False, False
    if b == 0x18:
        return [a + 2 + s8(rom[a + 1])], False, True
    if b in COND_JR:
        return [a + 2 + s8(rom[a + 1])], True, True
    if b in COND_JP:
        return [nn], True, False
    if b == 0xCD:
        return [nn], nn != DISPATCH, False
    if b in COND_CALL:
        return [nn], True, False
    if b in RST:
        return [b & 0x38], True, False
    if b in (0xC9, 0xE9) or (b in (0xDD, 0xFD) and rom[a + 1] == 0xE9):
        return [], False, False
    if b == 0xED and rom[a + 1] in RETN:
        return [], False, False
    return [], True, False


owner = [None] * CODE_END
ins_at = {}
bad_paths = []
dispatch_tables = {}          # table address -> targets


def plausible_code(t):
    """True when t starts known code, or decodes as a few instructions in a row."""
    a = t
    for _ in range(4):
        if a >= CODE_END:
            return False
        if owner[a] is not None:
            return owner[a] == a
        if a not in DEC:
            return False
        targets, falls, _ = flow(a)
        if not falls:
            return True
        a += DEC[a][0]
    return True


def discover(work):
    while work:
        a = work.pop()
        while True:
            if a >= CODE_END or a in ins_at:
                break
            if owner[a] is not None or a not in DEC or any(owner[b] is not None for b in range(a, a + DEC[a][0])):
                bad_paths.append(a)
                break
            n = DEC[a][0]
            ins_at[a] = n
            for b in range(a, a + n):
                owner[b] = a
            targets, falls, _ = flow(a)
            work += [t for t in targets if t is not None]
            if rom[a] == 0xCD and targets[0] == DISPATCH:
                dispatch_tables.setdefault(a + 3, None)
            if not falls:
                break
            a += n


def read_dispatch_tables(referenced):
    """Entries of each inline dispatch table: 16-bit little-endian code addresses up to
    the first entry that is not plausible code, the next referenced address, or the
    lowest target above the table."""
    found = []
    for table in sorted(dispatch_tables):
        if dispatch_tables[table] is not None:
            continue
        targets = []
        end = min([CODE_END] + [r for r in referenced if r > table])
        a = table
        while a + 1 < end and len(targets) < 128:
            if owner[a] is not None or owner[a + 1] is not None:
                break
            t = rom[a] | rom[a + 1] << 8
            if t >= CODE_END or not plausible_code(t):
                break
            targets.append(t)
            if t > table:
                end = min(end, t)
            a += 2
        dispatch_tables[table] = targets
        for k in range(table, a):
            owner[k] = -1          # table bytes, not code
        found += targets
    return found


def referenced_addresses():
    refs = set()
    for a in ins_at:
        targets, _, _ = flow(a)
        refs |= {t for t in targets if t is not None}
        refs |= {int(x, 16) for x in re.findall(r"0x([0-9a-f]{4})\b", DEC[a][1]) if int(x, 16) < CODE_END}
    for targets in dispatch_tables.values():
        refs |= set(targets or [])
    return refs | set(dispatch_tables)


ENTRIES = [0x0000, 0x0038, 0x0066]
discover(list(ENTRIES))
while True:
    new = read_dispatch_tables(referenced_addresses())
    if not new:
        break
    discover(new)


def read_table(name):
    path = os.path.join(ROOT, "tools", name)
    table = {}
    if os.path.exists(path):
        for line in open(path):
            parts = line.split("#")[0].split()
            if len(parts) >= 2:
                table[int(parts[0], 16)] = parts[1]
    return table


names = read_table("audio_names.txt")
hardware = read_table("audio_hardware.txt")      # addresses outside the ROM window, emitted as .equ
labels = {}


def want_label(addr):
    if addr >= CODE_END or (owner[addr] is not None and owner[addr] not in (addr, -1)):
        return None
    if addr not in labels:
        labels[addr] = names.get(addr) or (f"loc_{addr:04X}" if addr in ins_at else f"dat_{addr:04X}")
    return labels[addr]


for a in ENTRIES:
    want_label(a)
for table, targets in dispatch_tables.items():
    want_label(table)
    for t in targets:
        want_label(t)
# every address named in audio_names.txt gets its label, data tables included
for a in names:
    want_label(a)


def resolve(a):
    n, text = DEC[a]
    targets, _, relative = flow(a)
    if rom[a] in RST:
        return text
    if relative:
        lab = want_label(targets[0])
        return re.sub(r"0x[0-9a-f]+$", lab, text)

    def sub(m):
        v = int(m.group(0), 16)
        if v in hardware:
            return hardware[v]
        if v >= CODE_END:
            return m.group(0)
        # jump and call targets become labels; other 16-bit operands (counts such as
        # ld bc,0x0020, or table pointers) only when tools/audio_names.txt names them
        if targets and v == targets[0] or v in names:
            lab = want_label(v)
            if lab:
                return lab
        return m.group(0)
    return re.sub(r"0x[0-9a-f]{4}\b", sub, text)


texts = {a: resolve(a) for a in sorted(ins_at)}
fallback = set()


# ---------------------------------------------------------------- sound data
# argument bytes of the channel commands 0x00-0x19 (chan_command_table): 0x0e-0x15 take a count or mode
# byte and a jump address, 0x16 a jump address, 0x17 ends the channel
COMMAND_ARGS = [0, 0, 0, 0, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 3, 3, 3, 3, 3, 3, 3, 3, 2, 0, 1, 1]


def sound_data_lines():
    """{address: (length, lines)} for the sound data, followed from sound_table: the count byte, the
    instrument table pointer, the 96 big-endian header pointers, the headers (sound_command: a first
    byte with bit 7 set is an OKI sample header of 5 bytes, otherwise a priority byte and 12
    big-endian channel pointers), the channel data (fm_next_event: bytes of 0x20 and up are notes,
    lower bytes commands with the argument bytes of COMMAND_ARGS; commands 0x0e-0x16 name another
    place in the data, which is followed too) and the instruments that command 0x08 names in the
    YM2151 channels (0x20 bytes each). Returns the lines and the labels to add."""
    hexb = lambda a, n: ",".join(f"0x{b:02x}" for b in rom[a:a + n])
    be = lambda a: rom[a] << 8 | rom[a + 1]
    command_names = [names.get(t, f"command 0x{i:02x}") for i, t in enumerate(dispatch_tables[0x08A1])] \
        if 0x08A1 in dispatch_tables else [f"command 0x{i:02x}" for i in range(26)]
    found, new_labels = {}, {}
    count = rom[0x1000]
    found[0x1000] = (1, [f"\t.byte\t{hexb(0x1000, 1)}\t; number of sounds"])
    found[0x1001] = (2, [f"\t.byte\t{hexb(0x1001, 2)}\t; instrument table at 0x{be(0x1001):04X} (big-endian)"])
    events = {}                 # address -> (length, text) of one note or command
    starts = {}                 # channel data start or jump target -> first sound and channel using it
    instruments = set()
    work = []
    for number in range(count):
        a = 0x1003 + 2 * number
        header = be(a)
        found[a] = (2, [f"\t.byte\t{hexb(a, 2)}\t; sound 0x{number:02x}: header at 0x{header:04X}" if header
                        else f"\t.byte\t{hexb(a, 2)}\t; sound 0x{number:02x}: none"])
        if not header or header in found:
            continue
        if not 0x1003 + 2 * count <= header < CODE_END:
            sys.exit(f"sound 0x{number:02x}: header pointer 0x{header:04x}")
        new_labels.setdefault(header, f"sound_{number:02x}_header")
        if rom[header] & 0x80:
            found[header] = (5, [f"\t.byte\t{hexb(header, 5)}\t; OKI sample sound: flags, sample, volume, channel bit, priority"])
            continue
        lines = [f"\t.byte\t{hexb(header, 1)}\t; priority (0: the sound plays in set B)"]
        for channel in range(12):
            pointer = be(header + 1 + 2 * channel)
            if not 0x1003 <= pointer < CODE_END:
                sys.exit(f"sound 0x{number:02x} channel {channel}: pointer 0x{pointer:04x}")
            lines.append(f"\t.byte\t{hexb(header + 1 + 2 * channel, 2)}\t; channel {channel}: 0x{pointer:04X}"
                         + (" (ends at once)" if rom[pointer] == 0x17 else ""))
            if pointer not in starts:
                starts[pointer] = (number, channel)
                work.append((pointer, channel < 8))
        found[header] = (25, lines)
    # the cut music of tools/audio_cut_music.txt: headers of four pointers and streams without a header
    piece, cut_floor = 0, CODE_END      # fm is None for cut music; cut_floor: its lowest address
    for line in open(os.path.join(ROOT, "tools", "audio_cut_music.txt")):
        spec = line.split("#")[0].split()
        if not spec:
            continue
        a = int(spec[1], 16)
        if spec[0] == "stream":
            new_labels.setdefault(a, f"cut_music_{spec[2]}_part_{a:04X}")
            starts.setdefault(a, None)
            work.append((a, None))
            cut_floor = min(cut_floor, a)
            continue
        piece += 1
        new_labels.setdefault(a, f"cut_music_{piece}_header")
        lines = [f"\t.byte\t{hexb(a, 1)}\t; cut music {piece}: no sound of sound_table leads here; priority byte, then four channel pointers"]
        for channel in range(4):
            pointer = be(a + 1 + 2 * channel)
            if not a + 9 <= pointer < CODE_END:
                sys.exit(f"cut music header 0x{a:04x}: pointer 0x{pointer:04x}")
            lines.append(f"\t.byte\t{hexb(a + 1 + 2 * channel, 2)}\t; channel {channel}: 0x{pointer:04X}"
                         + (" (ends at once)" if rom[pointer] == 0x17 else ""))
            new_labels.setdefault(pointer, f"cut_music_{piece}_chan_{pointer:04X}")
            starts.setdefault(pointer, None)
            work.append((pointer, None))
        found[a] = (9, lines)
    while work:
        a, fm = work.pop()
        while a not in events:
            b = rom[a]
            if b >= 0x20:
                events[a] = (1, None)
                a += 1
                continue
            if b >= len(COMMAND_ARGS):
                sys.exit(f"channel data at 0x{a:04x}: command 0x{b:02x}")
            n = 1 + COMMAND_ARGS[b]
            text = command_names[b]
            if 0x0e <= b <= 0x16:
                target = be(a + n - 2)
                if not 0x1003 <= target < CODE_END:
                    sys.exit(f"channel data at 0x{a:04x}: jump to 0x{target:04x}")
                text += f" to 0x{target:04X}" + (f", {rom[a + 1]} times" if b < 0x12 else
                                                 ", on the last pass, mode byte first" if b < 0x16 else "")
                if fm is None and target < cut_floor:
                    # cut music that names a place below its first byte: that part is gone (sounds in use lie there now)
                    text += " (in the part of the cut music that the sounds in use replaced)"
                else:
                    starts.setdefault(target, None)
                    work.append((target, fm))
            if b == 0x08 and fm:
                instruments.add(rom[a + 1])
            events[a] = (n, text)
            if b in (0x16, 0x17):
                break
            a += n
    covered = {}
    for a, (n, text) in events.items():
        for b in range(a, a + n):
            if b in covered:
                sys.exit(f"channel data: events at 0x{covered[b]:04x} and 0x{a:04x} overlap")
            covered[b] = a
    for a in starts:
        if a not in events:
            sys.exit(f"channel data start 0x{a:04x} is inside another event")
        new_labels.setdefault(a, f"chan_data_{a:04X}")
    a_list = sorted(events)
    i = 0
    while i < len(a_list):
        a = a_list[i]
        n, text = events[a]
        if text is not None:
            found[a] = (n, [f"\t.byte\t{hexb(a, n)}\t; {text}"])
            i += 1
            continue
        j = i       # a run of notes, up to 16 a line, cut at labels
        while (j + 1 < len(a_list) and j + 1 - i < 16 and a_list[j + 1] == a_list[j] + 1
               and events[a_list[j + 1]][1] is None and a_list[j + 1] not in starts):
            j += 1
        found[a] = (j + 1 - i, [f"\t.byte\t{hexb(a, j + 1 - i)}\t; notes"])
        i = j + 1
    # the instrument table runs from instrument_table_ptr to the first sound header, 0x20 bytes each
    table = be(0x1001)
    first_header = min(a for a, name in new_labels.items() if name.endswith("_header"))
    if (first_header - table) % 0x20 or max(instruments) >= (first_header - table) // 0x20:
        sys.exit("instrument table does not end at the first sound header")
    for number in range((first_header - table) // 0x20):
        a = table + 0x20 * number
        used = "" if number in instruments else " (no sound uses it)"
        found[a] = (0x20, [f"\t.byte\t{hexb(a, 16)}\t; instrument 0x{number:02x}{used}", f"\t.byte\t{hexb(a + 16, 16)}"])
    # an end command right after a jump command is never read
    for a, (n, text) in events.items():
        if rom[a] == 0x16 and a + n not in events and rom[a + n] == 0x17:
            found[a + n] = (1, [f"\t.byte\t{hexb(a + n, 1)}\t; end command after the jump, not reached"])
    # tables of the program and the data no sound header leads to
    for a, n, text in ((0x0006, 14, 'text " version 2.00 ", no reader found'),
                       (0x01BB, 20, "voice_silence_regs: the 20 operator register values ym_voice_silence writes"),
                       (0x0707, 97, "key_code_table: YM2151 key code by note value - 1 (fm_freq_write)"),
                       (0x0B51, 7, "note lengths by length index 1-7"),
                       (0x0B58, 7, "note lengths with mode bit 5"),
                       (0x0B5F, 6, "note lengths with mode bit 4")):
        found[a] = (n, [f"\t.byte\t{hexb(b, min(16, a + n - b))}" + (f"\t; {text}" if b == a else "")
                        for b in range(a, a + n, 16)])
    if any(rom[0x0B65:0x1000]):
        sys.exit("0x0B65-0x0FFF is not zero")
    found[0x0B65] = (0x1000 - 0x0B65, [f"\t.fill\t{0x1000 - 0x0B65},1,0x00\t; unused, zero up to the sound table at 0x1000"])
    last = max([a + n for a, (n, lines) in found.items() if a < 0x6000] + [a + n for a, (n, text) in events.items()])
    # 0x6B50 to 0x716F: records no code reads. Each starts with a number byte and a byte 0xf0, 0x0f or 0xff
    # and ends with the 0x00 before the next such start; they are cut by that form alone. Places that hold
    # 0x03 or 0x07, a byte and a big-endian address inside the records are noted.
    RECORDS_END, PAIR_RUNS = 0x7170, (0x7170, 0x7400, 0x7800, 0x7C00, 0x8000)
    if last != 0x6B50:
        sys.exit(f"the data before the records ends at 0x{last:04x}, not 0x6B50")
    a = last
    while a < RECORDS_END:
        b = a + 2
        while b < RECORDS_END and not (rom[b - 1] == 0 and rom[b] < 0x40 and rom[b + 1] in (0xf0, 0x0f, 0xff)):
            b += 1
        inside = [f"0x{be(c + 2):04X}" for c in range(a, b - 3)
                  if rom[c] in (3, 7) and last <= be(c + 2) < RECORDS_END]
        note = f"\t; record without a reader (NOTES.md has a reading of 0x6B50 to 0x6F88 as early sounds): number 0x{rom[a]:02x}, second byte 0x{rom[a + 1]:02x}" \
            + (f"; holds the address{'es' if len(inside) > 1 else ''} {', '.join(inside)}" if inside else "")
        found[a] = (b - a, [f"\t.byte\t{hexb(c, min(16, b - c))}" + (note if c == a else "") for c in range(a, b, 16)])
        new_labels.setdefault(a, f"tail_record_{a:04X}")
        a = b
    for a, b in zip(PAIR_RUNS, PAIR_RUNS[1:]):
        found[a] = (b - a, [f"\t.byte\t{hexb(c, min(16, b - c))}"
                            + ("\t; byte pairs without structure, no reader (the character of the bytes changes at each multiple of 0x400)"
                               if c == a else "") for c in range(a, b, 16)])
    return found, new_labels


sound_lines, _sound_labels = sound_data_lines()
for _a, _name in _sound_labels.items():
    labels.setdefault(_a, _name)


def emit(check):
    out = ["; Final Fight (World, MAME set ffight) Z80 sound program, ff_09.12b",
           "; generated by tools/genz80.py, instructions decoded by GNU objdump (binutils-z80)", ""]
    out += [f"\t.equ\t{name},0x{addr:x}" for addr, name in sorted(hardware.items())]
    out += ["", "\t.text", ""]
    pending = []

    def flush():
        if any(b != 0xff for b in pending):
            sys.exit(f"plain data before 0x{a:04x} is not accounted for (sound_data_lines)")
        while pending:
            chunk = pending[:16]
            del pending[:16]
            out.append("\t.byte\t" + ",".join(f"0x{b:02x}" for b in chunk))
    a = 0
    while a < len(rom):
        if a in labels and a not in ins_at:
            flush()
            out.append(f"{labels[a]}:")
        if a in sound_lines and a not in ins_at:
            flush()
            out.extend(sound_lines[a][1])
            a += sound_lines[a][0]
            continue
        if dispatch_tables.get(a):
            flush()
            for t in dispatch_tables[a]:
                out.append(f"\t.word\t{labels[t]}")
            a += 2 * len(dispatch_tables[a])
            continue
        if a in ins_at:
            flush()
            if check:
                out.append(f"\t.org\t0x{a:x}")
            if a in labels:
                out.append(f"{labels[a]}:")
            n = ins_at[a]
            if a in fallback:
                out.append("\t.byte\t" + ",".join(f"0x{rom[b]:02x}" for b in range(a, a + n)) + f"\t; {texts[a]}  [raw: assembler re-encodes]")
            else:
                out.append(f"\t{texts[a]}")
            a += n
        else:
            pending.append(rom[a])
            a += 1
    flush()
    return "\n".join(out) + "\n"


def build(src_text, td):
    s, o, b = (os.path.join(td, x) for x in ("x.s", "x.o", "x.bin"))
    open(s, "w").write(src_text)
    p = subprocess.run([CROSS + "as", "-o", o, s], capture_output=True, text=True)
    if p.returncode:
        return p, None
    subprocess.run([CROSS + "objcopy", "-O", "binary", o, b], check=True)
    return p, open(b, "rb").read()


with tempfile.TemporaryDirectory() as td:
    for it in range(10):
        src = emit(check=True)
        p, built = build(src, td)
        lines = src.split("\n")
        new_fb = set()
        if built is None:
            for m in re.finditer(r":(\d+): Error", p.stderr):
                for k in range(int(m.group(1)) - 1, -1, -1):
                    mm = re.match(r"\t\.org\t0x([0-9a-f]+)", lines[k])
                    if mm:
                        new_fb.add(int(mm.group(1), 16))
                        break
            if not new_fb:
                sys.exit("assembler failed:\n" + p.stderr[:3000])
        else:
            new_fb = {a for a, n in ins_at.items() if a not in fallback and built[a:a + n] != rom[a:a + n]}
        new_fb -= fallback
        print(f"check pass {it}: {len(new_fb)} instructions need raw fallback")
        if not new_fb and built is not None:
            break
        fallback |= new_fb
    else:
        sys.exit("round-trip check did not converge:\n" + p.stderr[:3000])

os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
open(OUT, "w").write(emit(check=False))
code = sum(ins_at.values())
print(f"instructions: {len(ins_at)}  code bytes: {code} ({100 * code / CODE_END:.1f}% of 32 KiB)  dispatch tables: {len(dispatch_tables)}")
print(f"raw fallback instructions: {len(fallback)}  labels: {len(labels)}  paths stopped at invalid/overlapping code: {len(set(bad_paths))}")
