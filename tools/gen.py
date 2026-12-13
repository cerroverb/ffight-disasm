#!/usr/bin/env python3
"""Generate src/ffight.s from rom/maincpu.bin.

Code is found by recursive descent from the 68000 vector table plus
tools/entry_points.txt. Everything not reached is emitted as data bytes.
Each instruction is round-trip checked through the assembler (.org check build);
any instruction the assembler does not reproduce exactly is emitted as raw .short
words with the instruction kept as a comment, and listed in build/fallback.txt.

usage: gen.py ROM OUT.s [--check-only]
"""
import bisect
import os, re, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dis68k import decode, s16

CROSS = os.environ.get("CROSS", "m68k-linux-gnu-")
AS = [CROSS + "as", "-m68000", "--register-prefix-optional"]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

rom = open(sys.argv[1], "rb").read()
OUT = sys.argv[2]
SIZE = len(rom)


def rd32(a):
    return int.from_bytes(rom[a:a + 4], "big")


# ---------------------------------------------------------------- code discovery
entries = set()
vectors = {}
for i in range(256):
    v = rd32(i * 4)
    vectors[i] = v
    if i >= 1 and v < SIZE and not v & 1 and v >= 0x400:
        entries.add(v)
ep_file = os.path.join(ROOT, "tools", "entry_points.txt")
if os.path.exists(ep_file):
    for line in open(ep_file):
        line = line.split("#")[0].strip()
        if line:
            entries.add(int(line, 16))

# starts of code blocks that nothing refers to (tools/unreferenced_code.txt says how they are chosen)
unreferenced = {int(line.split("#")[0], 16) for line in open(os.path.join(ROOT, "tools", "unreferenced_code.txt"))
                if line.split("#")[0].strip()}
entries |= unreferenced

tr_dir = os.path.join(ROOT, "traces")
if os.path.isdir(tr_dir):
    for fn in sorted(os.listdir(tr_dir)):
        if fn.endswith(".txt"):
            # a run still going rewrites its file now and then: skip a cut last line
            entries |= {int(x, 16) for x in open(os.path.join(tr_dir, fn)) if re.fullmatch(r"[0-9a-fA-F]{6}\n", x)}

owner = [None] * SIZE         # address of instruction covering each byte
ins_at = {}
bad_paths = []
jump_tables = {}              # table address -> targets
ptr_tables = {}               # table address -> targets (32-bit absolute entries)
task_sites = {}               # address of `movea.l #X,a0` -> X, a routine handed to task_start
TASK_START = 0x000826         # trap 0 wrapper: d0 = slot, a0 = routine
TASK_LOAD = re.compile(r"movea\.l\t#0x([0-9a-f]+),a0$")
seen = set()


def plausible_code(t):
    """True when t starts known code, or decodes as a few instructions in a row."""
    a = t
    for _ in range(4):
        if a >= SIZE or a & 1:
            return False
        if owner[a] is not None:
            return owner[a] == a
        ins = decode(rom, a)
        if ins is None:
            return False
        if ins.flow in ("stop", "jump"):
            return True
        a += ins.length
    return True


def jump_table_targets(table, referenced):
    """Word offsets relative to the table, as in `move.w (T,pc,d0.w),d0; jmp (T,pc,d0.w)`.
    The table ends where its first (lowest) target begins, or at the next address
    referenced by any known instruction (a following data table)."""
    targets = []
    end = min([SIZE] + [r for r in referenced if r > table])
    a = table
    while a + 1 < end and len(targets) < 256:
        w = int.from_bytes(rom[a:a + 2], "big")
        t = table + (w - 0x10000 if w & 0x8000 else w)
        if t & 1 or table <= t <= a + 1 or t >= SIZE or not plausible_code(t):
            break
        targets.append(t)
        if t > table:
            end = min(end, t)
        a += 2
    jump_tables[table] = targets
    return targets


JT_INDEX = re.compile(r"(jmp|jsr)\t\(PCREL_([0-9A-F]{6}),pc,(d[0-7])\.w\)$")
JT_LOAD = re.compile(r"move\.w\t\(PCREL_([0-9A-F]{6}),pc,(d[0-7])\.w\),(d[0-7])$")
PT_JUMP = re.compile(r"(jmp|jsr)\t\((a[0-7])\)$")
PT_LOAD = re.compile(r"movea\.l\t\(PCREL_([0-9A-F]{6}),pc,(d[0-7])\.w\),(a[0-7])$")


def ptr_table_targets(table, referenced):
    """32-bit code addresses, as in `movea.l (T,pc,d0.w),a0; jmp (a0)`. The table ends
    at the first entry that is not plausible code, at the next referenced address,
    or where known code starts."""
    targets = []
    end = min([SIZE] + [r for r in referenced if r > table])
    a = table
    while a + 3 < end and len(targets) < 256:
        if any(owner[b] is not None for b in range(a, a + 4)):
            break
        t = rd32(a)
        if t & 1 or t < 0x400 or t >= SIZE or not plausible_code(t):
            break
        targets.append(t)
        if t > table:
            end = min(end, t)
        a += 4
    ptr_tables[table] = targets
    return targets

seen = set()


def discover(work):
    """Recursive descent from the given addresses."""
    while work:
        a = work.pop()
        while True:
            if a in seen or a >= SIZE or a & 1:
                break
            if owner[a] is not None:
                if owner[a] != a:
                    bad_paths.append(a)
                break
            ins = decode(rom, a)
            if ins is None or any(owner[b] is not None for b in range(a, a + ins.length)):
                bad_paths.append(a)
                break
            seen.add(a)
            ins_at[a] = ins
            for b in range(a, a + ins.length):
                owner[b] = a
            for t in ins.targets:
                if t < SIZE and not t & 1:
                    work.append(t)
            if ins.flow in ("stop", "jump"):
                break
            a += ins.length


def new_jump_tables(bounds):
    """Targets of jump tables not followed yet: a jmp/jsr through (T,pc,dN.w) whose
    preceding instruction loaded dN from the same table (with any index register)."""
    found = []
    referenced = {addr for ins in ins_at.values() for kind, addr in ins.refs if addr < SIZE}
    referenced |= {t for ins in ins_at.values() for t in ins.targets} | bounds
    for a, ins in sorted(ins_at.items()):
        prev = ins_at.get(owner[a - 2]) if a >= 2 and owner[a - 2] is not None else None
        m = PT_JUMP.match(ins.text)
        pm = PT_LOAD.match(prev.text) if (m and prev) else None
        if pm and pm.group(3) == m.group(2) and int(pm.group(1), 16) not in ptr_tables:
            targets = ptr_table_targets(int(pm.group(1), 16), referenced)
            referenced |= set(targets)
            found += targets
            continue
        m = JT_INDEX.match(ins.text)
        if not m or int(m.group(2), 16) in jump_tables:
            continue
        pm = JT_LOAD.match(prev.text) if prev else None
        if pm and pm.group(1) == m.group(2) and pm.group(3) == m.group(3):
            targets = jump_table_targets(int(m.group(2), 16), referenced)
            referenced |= set(targets)
            found += targets
    return found


NT_JUMP = re.compile(r"(jmp|jsr)\t\(0x0,(a[0-6]),(d[0-7])\.w\)$")
NT_LOAD2 = re.compile(r"move\.w\t\(0x0,(a[0-6]),d[0-7]\.w\),(d[0-7])$")
NT_LEA = re.compile(r"lea\t\(PCREL_([0-9A-F]{6}),pc,(d[0-7])\.w\),(a[0-6])$")
nested_tables = {}   # table -> targets of a two-level table


def nested_table_targets(table, referenced):
    """Two-level word table, as in `move.w (T,pc,d0.w),d1; lea (T,pc,d1.w),a0; ...;
    move.w (0x0,a0,d0.w),d1; jsr (0x0,a0,d1.w)`: the first level holds offsets of
    sub-tables from T, a sub-table holds offsets of routines from its own start.
    Bounds come from the layout only: the first level ends where the lowest sub-table
    starts; a sub-table ends where the next one starts, at the lowest target found so
    far that lies after it (code between sub-tables, as in stage_area_layers_init_data),
    or at the next address referenced by other code. Nothing is taken when an offset is
    odd or points into the first level, or a target is not plausible code or lies inside
    the table."""
    def next_ref(a):
        return min([SIZE] + [r for r in referenced if r > a])
    first, a = [], table
    while not first or a < table + min(first):
        o = int.from_bytes(rom[a:a + 2], "big")
        if o & 1 or o < 2 or len(first) >= 64 or a >= next_ref(table):
            return []
        first.append(o)
        a += 2
    if a != table + min(first):
        return []
    starts = sorted(set(first))
    targets = []
    for i, o in enumerate(starts):
        a = table + o
        stop = table + starts[i + 1] if i + 1 < len(starts) else SIZE
        stop = min([stop, next_ref(a)] + [t for t in targets if t > a])
        while a + 1 < stop:
            w = int.from_bytes(rom[a:a + 2], "big")
            t = table + o + (w - 0x10000 if w & 0x8000 else w)
            if t & 1 or t >= SIZE or not plausible_code(t) or table <= t <= a + 1:
                return []
            targets.append(t)
            stop = min(stop, t) if t > a else stop
            a += 2
    nested_tables[table] = targets
    return targets


def new_nested_tables(bounds):
    referenced = {addr for ins in ins_at.values() for kind, addr in ins.refs if addr < SIZE}
    referenced |= {t for ins in ins_at.values() for t in ins.targets} | bounds
    found = []
    for a, ins in sorted(ins_at.items()):
        m = NT_JUMP.match(ins.text)
        if not m:
            continue
        chain, b = [], a
        for _ in range(6):
            p = ins_at.get(owner[b - 2]) if b >= 2 and owner[b - 2] is not None else None
            if p is None:
                break
            chain.append(p)
            b = p.pc
        ld = NT_LOAD2.match(chain[0].text) if chain else None
        if not ld or ld.group(1) != m.group(2) or ld.group(2) != m.group(3):
            continue
        for k, p in enumerate(chain[1:], 1):
            lm = NT_LEA.match(p.text)
            if not lm:
                continue
            q = chain[k + 1] if k + 1 < len(chain) else None
            qm = JT_LOAD.match(q.text) if q else None
            table = int(lm.group(1), 16)
            if lm.group(3) == m.group(2) and qm and int(qm.group(1), 16) == table and qm.group(3) == lm.group(2) \
                    and table not in nested_tables:
                found += nested_table_targets(table, referenced)
            break
    return found


def new_task_routines():
    """Routines started as tasks: `movea.l #X,a0` followed within 3 instructions by a
    call to task_start, with no other write to a0 in between."""
    found = []
    for a, ins in sorted(ins_at.items()):
        m = TASK_LOAD.match(ins.text)
        if not m or a in task_sites:
            continue
        x = int(m.group(1), 16)
        if x >= SIZE or x < 0x400 or x & 1:
            continue
        b = a + ins.length
        for _ in range(3):
            nxt = ins_at.get(b)
            if nxt is None:
                break
            if TASK_START in nxt.targets:
                if plausible_code(x):
                    task_sites[a] = x
                    found.append(x)
                break
            if nxt.text.endswith(",a0") or nxt.flow in ("stop", "jump", "call"):
                break
            b += nxt.length
    return found


def discover_all(bounds):
    """Full discovery from scratch. bounds: addresses known to be referenced from an
    earlier pass, so that a jump table processed before the code after it is found
    does not read into that code."""
    owner[:] = [None] * SIZE
    ins_at.clear(); bad_paths.clear(); jump_tables.clear(); ptr_tables.clear(); task_sites.clear(); seen.clear(); nested_tables.clear()
    discover(sorted(entries))
    while True:
        targets = new_jump_tables(bounds) + new_nested_tables(bounds) + new_task_routines()
        if not targets:
            break
        discover(targets)
    refs = {addr for ins in ins_at.values() for kind, addr in ins.refs if addr < SIZE}
    refs |= {t for ins in ins_at.values() for t in ins.targets}
    refs |= {t for targets in jump_tables.values() for t in targets}
    refs |= {t for targets in ptr_tables.values() for t in targets}
    refs |= {t for targets in nested_tables.values() for t in targets}
    refs |= set(task_sites.values())
    return refs


bounds = set()
for _ in range(10):
    refs = discover_all(bounds)
    if refs <= bounds:
        break
    bounds |= refs

# ---------------------------------------------------------------- labels
labels = {}


def read_table(name):
    """ADDRESS NAME lines from tools/NAME, '#' starts a comment."""
    path = os.path.join(ROOT, "tools", name)
    table = {}
    if os.path.exists(path):
        for line in open(path):
            parts = line.split("#")[0].split()
            if len(parts) >= 2:
                table[int(parts[0], 16)] = parts[1]
    return table


for addr, name in read_table("names.txt").items():
    if addr < SIZE and owner[addr] in (None, addr):
        labels[addr] = name
hardware = read_table("hardware.txt")   # absolute addresses outside the ROM, emitted as .equ
ram = read_table("ram.txt")
hardware.update(ram)


def read_region_sizes(name):
    """Optional third field of tools/NAME: the size in bytes of a table or structure, so
    that operands inside it are written as NAME+offset."""
    regions = []
    for line in open(os.path.join(ROOT, "tools", name)):
        parts = line.split("#")[0].split()
        if len(parts) >= 3:
            regions.append((int(parts[0], 16), int(parts[2], 0), parts[1]))
    return regions


ram_regions = read_region_sizes("ram.txt")


def ram_name(addr):
    """Name of a work RAM address: its own entry, or REGION+offset inside a sized region."""
    if addr in ram:
        return ram[addr]
    for start, size, name in ram_regions:
        if start < addr < start + size:
            return f"{name}+0x{addr - start:x}"
    return None

# Game code keeps a5 = 0xffff8000 (lea (0x8000).w,a5) and reaches work RAM as (d16,a5). The power-on self test
# (reset_entry up to loc_05EBAE, which sets a5 to the base again) uses a5 as a return address instead, so its
# (d16,a5) operands are left as numbers.
RAM_A5_BASE = 0xFF8000
A5_NOT_BASE = range(0x05E7AC, 0x05EBAE)


def want_label(addr):
    if addr >= SIZE or addr < 0x400:
        return None     # outside the image, or inside the vector table (emitted as .long)
    if owner[addr] is not None and owner[addr] != addr:
        return None     # middle of an instruction: cannot place a label
    if addr not in labels:
        labels[addr] = (f"loc_{addr:06X}" if addr in ins_at else f"dat_{addr:06X}")
    return labels[addr]


for i, v in vectors.items():
    if i >= 1 and v in ins_at:
        want_label(v)
for table, targets in jump_tables.items():
    if not targets:
        continue        # no plausible entry: the bytes stay data
    want_label(table)
    for t in targets:
        want_label(t)
for table, targets in nested_tables.items():
    want_label(table)
    for t in targets:
        want_label(t)

ptr_entry = {}       # entry address -> target, for emitting .long labels
for table, targets in ptr_tables.items():
    if targets:
        want_label(table)
    for i, t in enumerate(targets):
        want_label(t)
        ptr_entry[table + 4 * i] = t

# Entries of a state dispatch get names from the routine that dispatches and the state value, so that the
# state machines read as a tree. The selector is "move.b/move.w (N,aR),d0" or a work RAM variable
# "(V-RAM_A5_BASE,a5)" (in its (d16,a5) form), optionally followed by "add d0,d0" or "lsl #k,d0" scaling,
# then "move.w (T,pc,d0.w),dX" and a jmp/jsr through T, or "movea.l (T,pc,d0.w),aX" and a jmp/jsr (aX).
# Entry i then belongs to the value i * entry size / scale. The owner is the named label from which the selector is reached by falling
# through and by branches (block_owner: every way in must lead back to the same named label, not through
# an unnamed dispatch entry, a jump or a return). An unnamed entry becomes OWNER_N_VV (N the field offset, aR_N for a register other than a6,
# or the RAM name; VV the value, hex). Repeated until no new name appears, so the entries of entries are
# named too. The table itself becomes OWNER_N_table. Names from tools/names.txt always win.
SEL_LOAD = re.compile(r"move\.[bw]\t\((0x[0-9a-f]+),(a[0-46])\),d0$|move\.[bw]\t\((-?0x[0-9a-f]+),a5\),d0$")


def prev_ins(a):
    return ins_at.get(owner[a - 2]) if a >= 2 and owner[a - 2] is not None else None


table_entries = {t for tables in (jump_tables, ptr_tables) for targets in tables.values() for t in targets}
branch_src = {}      # label address -> addresses of the bcc/dbcc/bra instructions that reach it
for _a, _ins in ins_at.items():
    if _ins.flow == "cond" or (_ins.flow == "jump" and _ins.text.startswith("bra")):
        for _t in _ins.targets:
            branch_src.setdefault(_t, []).append(_a)
sys.setrecursionlimit(20000)


def named(addr):
    return addr in labels and not labels[addr].startswith(("loc_", "dat_"))


def block_owner(a, memo):
    """The named label that owns the code at a: reached from it by falling through or by branches,
    without passing a jump, a return or an unnamed dispatch entry; None when the ways in disagree."""
    while a not in labels and a not in branch_src and a not in table_entries:
        p = prev_ins(a)
        if p is None or p.flow in ("stop", "jump"):
            return None
        a = p.pc
    if named(a):
        return a
    if a in table_entries:
        return "cycle"  # an entry not named yet: its own dispatch decides, so it gives no answer here
    if a in memo:
        return memo[a]
    memo[a] = "cycle"
    sources = list(branch_src.get(a, []))
    p = prev_ins(a)
    if p is not None and p.flow not in ("stop", "jump"):
        sources.append(p.pc)
    found = {block_owner(src, memo) for src in sources} - {"cycle"}
    if not found:
        del memo[a]     # only reached from blocks still being followed (a loop): no answer from here
        return "cycle"
    memo[a] = found.pop() if len(found) == 1 and None not in found else None
    return memo[a]


SCALE = re.compile(r"(add\.[bw]\td0,d0)|lsl\.[bwl]\t#([1-3]),d0$")


def dispatch_selectors():
    """(owner address, field name, entry size / scale, targets) for each word jump table or long
    pointer table whose index d0 comes from a selector as described above."""
    found = []
    memo = {}
    for a, ins in sorted(ins_at.items()):
        m = JT_LOAD.match(ins.text)
        if m and m.group(2) == "d0" and int(m.group(1), 16) in jump_tables:
            size, targets, tab = 2, jump_tables[int(m.group(1), 16)], int(m.group(1), 16)
        else:
            m = PT_LOAD.match(ins.text)
            if not (m and m.group(2) == "d0" and int(m.group(1), 16) in ptr_tables):
                continue
            size, targets, tab = 4, ptr_tables[int(m.group(1), 16)], int(m.group(1), 16)
        mult, p = 1, prev_ins(a)
        while p is not None:
            sc = SCALE.match(p.text)
            if not sc:
                break
            mult *= 2 if sc.group(1) else 1 << int(sc.group(2))
            p = prev_ins(p.pc)
        sm = SEL_LOAD.match(p.text) if p is not None else None
        if not sm or mult > size:
            continue
        if sm.group(1):
            field_name = f"{int(sm.group(1), 16):x}"
            if sm.group(2) != "a6":
                field_name = f"{sm.group(2)}_{field_name}"
        else:
            if p.pc in A5_NOT_BASE:
                continue
            v = ram_name((RAM_A5_BASE + int(sm.group(3), 16)) & 0xFFFFFF)
            if v is None or "+" in v:
                continue
            field_name = v[4:] if v.startswith("ram_") else v
        start = block_owner(p.pc, memo)
        if start not in (None, "cycle"):
            found.append((start, field_name, size // mult, targets, tab))
    return found


named_by_file = set(read_table("names.txt"))
auto_names = set(labels.values())
changed = True
while changed:
    changed = False
    for start, field_name, step, targets, tab in dispatch_selectors():
        own = labels[start]
        tname = f"{own}_{field_name}_table"
        if labels.get(tab, "").startswith("dat_") and tab not in named_by_file and tname not in auto_names:
            labels[tab] = tname
            auto_names.add(tname)
        for i, t in enumerate(targets):
            name = f"{own}_{field_name}_{step * i:02x}"
            if t in named_by_file or not labels.get(t, "").startswith("loc_") or name in auto_names:
                continue
            labels[t] = name
            auto_names.add(name)
            changed = True

# Data read by one routine only: a table or block that every referring instruction reaches from the same
# named label (block_owner) is named OWNER_data, numbered OWNER_data_2, _3 ... by address when the routine
# reads several. Names from tools/names.txt and the dispatch tables above win.
data_refs = {}
for _a, _ins in ins_at.items():
    for _kind, _t in _ins.refs:
        if _t < SIZE and _t not in ins_at and _t >= 0x400 and owner[_t] is None:
            data_refs.setdefault(_t, set()).add(_a)


def name_data_by_owner():
    memo = {}
    by_owner = {}
    for t in sorted(data_refs):
        if t in named_by_file or not labels.get(t, "dat_").startswith("dat_"):
            continue
        own = {block_owner(pc, memo) for pc in data_refs[t]} - {"cycle"}
        if len(own) == 1 and None not in own:
            by_owner.setdefault(own.pop(), []).append(t)
    for start, tabs in by_owner.items():
        for n, t in enumerate(tabs):
            name = f"{labels[start]}_data" + (f"_{n + 1}" if n else "")
            if name not in auto_names:
                labels[t] = name
                auto_names.add(name)


name_data_by_owner()

# Animation-start wrappers (a loc_ routine that ends in a jmp/jsr to obj_anim_start or obj_anim_start_n
# within its first 12 instructions) are named after the routines that call or tail-jump to them (jsr, bsr,
# jmp, bra): PREFIX_anim (PREFIX_anim_2, ... by address), PREFIX being the words the names of all calling
# routines (block_owner) share, at least two and not just "X_type". When they share less, but all belong to
# object types of one family (enemy_type_05_... or enemy05_..., boss_type_1_... or boss1_..., player_...),
# PREFIX is the family with the type numbers, e.g. enemy05_08 for a wrapper of enemy types 05 and 08.
# Which animation they start is not known; which routines start it is.
# routines whose name alone says what a6 points to: a player object, the object of the test mode
# pattern viewer, the work area of a target bar (ram_target_bar_p1, ram_target_bar_p2)
# the routines that scroll_layers_run reaches with a6 = ram_scroll2_layer or ram_scroll3_layer (other
# scrollN_ routines are also called by handler objects, so they are named through their callers only)
NAME_FAMILIES = (("player_", "player"), ("test_pattern_", "testpattern"), ("target_bar", "targetbar")) + tuple(
    (prefix, "layer") for prefix in ("scroll2_layer_step", "scroll3_layer_step", "scroll2_stage_run",
                                     "scroll3_stage_run", "scroll2_x_follow", "scroll2_y_follow",
                                     "scroll3_x_parallax", "scroll3_y_parallax",
                                     # every caller loads a6 with a layer right before the call
                                     "ending_scroll2_", "ending_scroll3_",
                                     # reads the block map of the area in a6, whoever calls it
                                     "layer_map_block")) + tuple(
    # reached from scroll_spawner_run with a6 = ram_scroll_spawner
    (prefix, "spawner") for prefix in ("scroll_spawner_run_", "scroll_spawner_cmd_", "scroll_spawner_list_next")) + (
    # round_seq_task loads a6 = ram_round_seq_work; no other routine calls a round_seq_ routine
    ("round_seq_", "roundseq"),
    # hiscore_entry_run is called by player1_task and player2_task with a6 = their task work area
    ("hiscore_", "hiscore"),
    # obj_groups_run runs unique_obj_run with a6 = ram_unique_obj
    ("unique_obj_run", "unique"),
    # player1_task and player2_task load a6 with their own work area and dispatch to these
    ("player1_task", "ptask"), ("player2_task", "ptask"),
    # select_task runs select_step with a6 = ram_select_screen; area_spawner_run loads ram_area_spawner
    ("select_step", "select"), ("area_spawner_step", "areaspawner")) + tuple(
    # test_main_step loads a6 = ram_test_work and dispatches to the pages
    (prefix, "testwork") for prefix in ("test_main_step_", "test_color_page", "test_dip_page", "test_io_page",
                                        "test_dot_cross_page", "test_char_page")) + tuple(
    # reached from dynamite_scene with a6 = ram_dynamite_scene (the dynamite_objN routines get other areas)
    (prefix, "dynscene") for prefix in ("dynamite_start", "dynamite_end", "dynamite_run", "dynamite_gray_",
                                        "dynamite_continue_check", "dynamite_scroll3_draw",
                                        "dynamite_players_setup", "dynamite_video_", "dynamite_screen_init"))
NAME_FAMILIES += tuple(
    # every caller has a6 = ram_test_work: the test menu and page routines (test_main_step dispatches to them)
    (prefix, "testwork") for prefix in ("test_menu_move", "test_menu_select", "test_row_mark_clear", "test_exit_check",
                                        "test_io_menu_move", "test_char_menu_move", "test_cursor_erase",
                                        "test_cursor_draw", "test_io_item", "test_sound_code", "test_char_object",
                                        "test_char_scroll1", "test_char_scroll2", "test_char_scroll3",
                                        "test_obj_view_draw", "test_obj_grid_put", "test_palette_next")) + tuple(
    # every caller loads a layer into a6 before the call
    (prefix, "layer") for prefix in ("scroll2_edge_xy", "scroll3_edge_xy", "scroll2_map_addr", "scroll3_map_addr",
                                     "scroll2_draw_screen", "scroll3_draw_screen", "scroll2_column_next",
                                     "scroll3_column_next", "scroll2_row_next", "scroll3_row_next")) + (
    # test_b2_run loads a6 = ram_player1_obj and dispatches to these
    ("test_b2_run_game_step", "player"), ("test_b2_p1_facing_set", "player"),
    # dynamite_objs_run loads a6 with a slot of ram_dynamite_objs for each
    ("dynamite_obj0_run", "dynobj"), ("dynamite_obj1_run", "dynobj"),
    ("dynamite_obj2_run", "dynobj2"), ("dynamite_obj3_run", "dynobj3"),
    # reached from stage_music_cues_run with a6 = ram_music_cues
    ("stage_music_cues_run_", "musiccue"), ("stage_music_cue_", "musiccue"),
    # reached with a6 = ram_scroll1_layer, used as the work area of the ending text
    ("ending_task_mode_state_08_2_", "endtext"), ("ending_text_row_", "endtext")) + tuple(
    # the views of test_task_b1: a6 = ram_scroll2_layer, then ram_scroll3_layer (lea and lea (0x80,a6) in
    # test_b1_step_a2_2_02_a2_3_04)
    (prefix, "testview") for prefix in ("test_b1_step_a2_2_02_a2_3_04_1_", "test_b1_scroll3_view_start",
                                        "test_b1_scroll3_follow", "test_view_move", "test_cursor_update",
                                        "test_map_cell_print", "test_scroll2_speed_step", "test_speed_step_1f",
                                        "test_scroll3_speed_step", "test_scroll2_pos_print", "test_view_pos_print",
                                        "test_cursor_pos_print")) + tuple(
    # the exception screen: a6 = ram_exception_code from exc_save
    (prefix, "exc") for prefix in ("exc_screen_", "exc_page_", "exc_memory_", "exc_video_save", "exc_video_restore",
                                   "exc_title_draw", "exc_sr_pc_draw", "exc_regs_draw"))
TYPE_FAMILY = re.compile(r"^(enemy|boss|weapon|container|item|child|handler|obj40)(?:_type_([0-9a-f]+)(?:_|$)|([0-9a-f]{1,2})_)")


def type_family(name):
    """(family, type number) of an object type routine name: enemy_type_05_2_02 and enemy05_side_drop
    give ("enemy", "05"); the routines of a NAME_FAMILIES prefix give (family, ""); anything else None."""
    for prefix, family in NAME_FAMILIES:
        if name.startswith(prefix):
            return (family, "")
    m = TYPE_FAMILY.match(name)
    if not m:
        return None
    return (m.group(1), m.group(2) or m.group(3))


ANIM_STARTS = {a for a, n in labels.items() if n in ("obj_anim_start", "obj_anim_start_n")}
call_src, bra_src = {}, {}
for _a, _ins in ins_at.items():
    if _ins.flow == "call" or (_ins.flow == "jump" and _ins.text.startswith("jmp")):
        for _t in _ins.targets:
            call_src.setdefault(_t, []).append(_a)
    elif _ins.flow == "jump" and _ins.text.startswith("bra"):
        for _t in _ins.targets:
            bra_src.setdefault(_t, []).append(_a)


def anim_wrapper(t):
    """True for a loc_ routine start that reaches a jmp/jsr to obj_anim_start(_n) within 12 instructions."""
    if not labels.get(t, "loc_").startswith("loc_") or t in named_by_file or owner[t] != t:
        return False
    a = t
    for _ in range(12):
        i = ins_at.get(a)
        if i is None:
            return False
        if i.flow in ("call", "jump") and set(i.targets) & ANIM_STARTS:
            return True
        if i.flow in ("stop", "jump"):
            return False
        a += i.length
    return False


def anim_prefix(own, by_family):
    """The words all owner names share (at least two, not just X_type), else with by_family the
    object family and type numbers they all belong to, else None."""
    parts = [labels[o].split("_") for o in own]
    common = []
    for words in zip(*parts):
        if len(set(words)) > 1:
            break
        common.append(words[0])
    if len(common) >= 2 and not (len(common) == 2 and common[1] == "type"):
        return "_".join(common)
    if not by_family:
        return None
    fams = {type_family(labels[o]) for o in own}
    if None in fams or len({f for f, _n in fams}) != 1:
        return None
    return next(iter(fams))[0] + "_".join(sorted({n for _f, n in fams} - {""}))


def name_anim_wrappers(sources, by_family):
    by_prefix = {}
    memo = {}
    for t in sorted(sources):
        if not anim_wrapper(t):
            continue
        own = {block_owner(pc, memo) for pc in sources[t]} - {"cycle"}
        if not own or None in own:
            continue
        prefix = anim_prefix(own, by_family)
        if prefix:
            by_prefix.setdefault(prefix, []).append(t)
    for prefix, ts in by_prefix.items():
        n = 0
        for t in ts:
            while True:
                name = f"{prefix}_anim" + (f"_{n + 1}" if n else "")
                n += 1
                if name not in auto_names:
                    break
            labels[t] = name
            auto_names.add(name)


name_anim_wrappers(call_src, False)
_all_src = {t: call_src.get(t, []) + bra_src.get(t, []) for t in set(call_src) | set(bra_src)}
name_anim_wrappers(_all_src, True)

name_data_by_owner()     # again, for data read by the animation wrappers named above

absolute_refs = []   # placeholders that could not become labels


def resolve(text, ins):
    def sub(m):
        kind, addr = m.group(1), int(m.group(2), 16)
        lab = want_label(addr)
        if lab is None:
            absolute_refs.append((ins.pc, addr))
            return f"0x{addr:x}"
        return lab
    text = re.sub(r"(CODE|PCREL)_([0-9A-F]{6})", sub, text)
    for kind, addr in ins.refs:
        if kind == "absl" and addr < SIZE:
            lab = want_label(addr)
            if lab:
                text = text.replace(f"(0x{addr:x}).l", f"({lab}).l", 1)
        if kind == "absl" and addr in hardware:
            text = text.replace(f"(0x{addr:x}).l", f"({hardware[addr]}).l", 1)
        if kind == "absw" and addr < 0x8000:
            lab = want_label(addr)
            if lab:
                text = text.replace(f"(0x{addr:x}).w", f"({lab}).w", 1)
    if ins.pc not in A5_NOT_BASE:
        text = re.sub(r"\((-?0x[0-9a-f]+),a5\)", ram_a5_operand, text)
    return text


def ram_a5_operand(m):
    name = ram_name((RAM_A5_BASE + int(m.group(1), 16)) & 0xFFFFFF)
    return f"({name}-RAM_A5_BASE,a5)" if name else m.group(0)


for x in task_sites.values():
    want_label(x)
texts = {a: resolve(i.text, i) for a, i in sorted(ins_at.items())}


# ---- object field names
# tools/object_fields.txt names offsets of the 0xc0-byte object slots. a6 points to the slot inside the
# routines the object run loops dispatch to, and those carry the object type in their name (type_family).
# A routine is the code from one named label to the next. Its (d16,a6) operands get field names only when
# the routine never loads a6 and every a6 offset lies inside the slot; other registers are left alone.
# A shared routine gets the names that all the type routines reaching it agree on (routine_families).
OBJECT_SIZE = 0xC0
FIELD_FAMILIES = ("player", "enemy", "boss", "weapon", "container", "item", "handler", "testpattern", "targetbar", "child", "layer", "spawner", "roundseq", "dynscene", "hiscore", "unique", "ptask", "obj40", "testwork", "select", "areaspawner",
              "dynobj", "dynobj2", "dynobj3", "musiccue", "endtext", "exc", "testview")
NOT_COMMON = ("handler", "targetbar", "child", "layer", "spawner", "roundseq", "dynscene",
              "hiscore", "unique", "ptask", "obj40", "testwork", "select", "areaspawner")     # families that only use the fields listed for the family itself
A6_FIELD = re.compile(r"\((-?0x[0-9a-f]+),a6\)")
A6_LOADED = re.compile(r"^(?!cmpa\.).*(?:,a6$|\(a6\)\+|-\(a6\))")      # a compare with a6 does not load it


# the class of the slot an allocator returns in a4
ALLOC_FAMILY = {"enemy_alloc": "enemy", "boss_alloc": "boss", "weapon_alloc": "weapon", "item_alloc": "item",
                "container_alloc": "container"}
# object pools whose address a routine loads into a0 to a4, and the scope of their slots
POOL_LOADED = re.compile(r"lea\t\((ram_\w+)-RAM_A5_BASE,a5\),(a[0-4])")
POOLS = {"ram_player1_obj": "player", "ram_player2_obj": "player", "ram_enemy_obj": "common",
         "ram_weapon_obj": "common", "ram_boss_obj": "common", "ram_container_obj": "common",
         "ram_item_obj": "common", "ram_handler_obj": "handler"}
FIELD_SIZE = {}                # field name -> bytes
POINTER_VARS = {}
TYPED_SEEN = set()
TYPED_FIXED = {}
ADDRESS_KINDS = {}
RETURN_KINDS = {}
ENTRY_KINDS = {}               # "@entry NAME REG KIND ...": what a0 to a4 point to when the routine NAME, or a
                               # routine named NAME_..., starts
COMMON_ROUTINES = set()        # "@routines" lines: shared routines that use the common names for any caller


def read_object_fields():
    """{scope: {offset: name}}; scope is "common", a family ("player", "handler") or (family, type number)."""
    fields, scopes = {}, []
    for line in open(os.path.join(ROOT, "tools", "object_fields.txt")):
        line = line.split("#")[0].split()
        if not line:
            continue
        if line[0] == "@entry":
            ENTRY_KINDS[line[1]] = dict(zip(line[2::2], line[3::2]))
            continue
        if line[0] == "@address":       # "@address 0xNNNNNN KIND": a register loaded with this constant address is a KIND record
            ADDRESS_KINDS[int(line[1], 16)] = line[2]
            continue
        if line[0] == "@typed":         # "@typed ROUTINE REG": the slot type seen there in MAME runs is also shown by the code
            TYPED_SEEN.add((line[1], line[2]))
            if len(line) == 5:          # "@typed ROUTINE REG FAMILY NN": REG is that slot in the whole routine
                TYPED_FIXED[(line[1], line[2])] = f"{line[3]} {line[4]}"
            continue
        if line[0] == "@pool":          # "@pool RAM_NAME KIND": a register loaded with this address is a KIND record
            POOLS[line[1]] = line[2]
            continue
        if line[0] == "@returns":       # "@returns ROUTINE REG KIND ...": what the registers point to after a call of it
            RETURN_KINDS[line[1]] = dict(zip(line[2::2], line[3::2]))
            continue
        if line[0] == "@pointer":       # "@pointer RAM_NAME KIND": the long at RAM_NAME is the address of a KIND record
            POINTER_VARS[line[1]] = line[2]
            continue
        if line[0] == "@routines":
            COMMON_ROUTINES.update(line[1:])
            continue
        if line[0] == "@scope":
            if line[1] == "none":
                scopes = []
            elif len(line) == 2:
                scopes = [line[1]]
            else:
                scopes = [(line[1], n) for n in line[2:]]
            continue
        for scope in scopes:
            if int(line[0], 16) in fields.setdefault(scope, {}):
                sys.exit(f"object_fields.txt: +0x{line[0]} named twice in scope {scope}")
            fields[scope][int(line[0], 16)] = line[2]
        FIELD_SIZE[line[2]] = {"b": 1, "w": 2, "l": 4}[line[1]]
    return fields


# work areas that a routine loads into a6 itself, and the scope their fields are listed under
AREA_FAMILIES = {"ram_scroll1_layer": "layer", "ram_scroll2_layer": "layer", "ram_scroll3_layer": "layer",
                 "ram_target_bar_p1": "targetbar", "ram_target_bar_p2": "targetbar",
                 "ram_round_seq_work": "roundseq", "ram_dynamite_scene": "dynscene",
                 "ram_scroll_spawner": "spawner", "ram_p1_task": "ptask", "ram_p2_task": "ptask",
                 "ram_test_work": "testwork", "ram_area_spawner": "areaspawner",
                 "ram_exception_code": "exc"}
A6_AREA = re.compile(r"lea\t\((\w+)(?:-RAM_A5_BASE,a5\)|\)\.l),a6$")
A6_USED = re.compile(r"[(,]a6\)")


def area_family(addrs):
    """(family, calls_safe) when every a6 load of the routine is "lea AREA,a6" with areas of one
    AREA_FAMILIES family and no path from its start reads through a6 before such a load; else None.
    calls_safe is False when a path leaves the routine (call, branch, fall through) before a load."""
    inside = set(addrs)
    found, calls_safe = set(), True
    state = {addrs[0]: False}            # address: a6 is loaded on every path seen so far
    work = [addrs[0]]
    while work:
        a = work.pop()
        ins, text, loaded = ins_at[a], texts[a], state[a]
        m = A6_AREA.search(text)
        if m:
            if m.group(1) not in AREA_FAMILIES:
                return None
            found.add(AREA_FAMILIES[m.group(1)])
            loaded = True
        elif A6_LOADED.search(text):
            return None
        elif A6_USED.search(text) and not loaded:
            return None
        following = list(ins.targets)
        if ins.flow not in ("stop", "jump"):
            following.append(a + ins.length)
        for t in following:
            if t not in inside:
                calls_safe = calls_safe and loaded
            elif t not in state or (state[t] and not loaded):
                state[t] = loaded
                work.append(t)
    return (found.pop(), calls_safe) if len(found) == 1 else None


def routine_families(routines):
    """{routine name: set of (family, type number)} for the routines whose a6 is an object of known type.
    A type routine (type_family) has its own family. A shared routine has the families of every routine
    that calls, branches or falls into it, and none when one of those is unknown: a routine that loads a6
    or uses an a6 offset outside the slot, a pointer table, task or vector entry, a jump table whose
    jmp or jsr is not found, or a routine of a family without field names."""
    routine_of = {a: name for name, addrs in routines.items() for a in addrs}
    callers = {name: set() for name in routines}
    for a, ins in ins_at.items():
        entered = [t for t in ins.targets if t in routine_of]
        if ins.flow not in ("stop", "jump") and a + ins.length in routine_of:
            entered.append(a + ins.length)
        for t in entered:
            if routine_of[t] != routine_of[a]:
                callers[routine_of[t]].add(routine_of[a])
    # the entries of a word jump table are entered from the routine whose jmp or jsr reads the table
    address_of = {name: a for a, name in labels.items()}
    dispatchers = {}
    for a, ins in ins_at.items():
        m = re.fullmatch(r"j(?:mp|sr)\t\((\w+),pc,d[0-7]\.w\)", texts[a])
        if m and m.group(1) in address_of:
            dispatchers.setdefault(address_of[m.group(1)], set()).add(routine_of[a])
    indirect = []
    for table, targets in jump_tables.items():
        for t in targets:
            if t not in routine_of:
                continue
            if table in dispatchers:
                callers[routine_of[t]] |= dispatchers[table] - {routine_of[t]}
            else:
                indirect.append(t)
    # the same for a pointer table that is only read by "movea.l (TABLE,pc,dN.w),aM" right before a
    # jmp or jsr through aM
    order = sorted(ins_at)
    reads = {}
    for i, a in enumerate(order[:-1]):
        m = re.fullmatch(r"movea\.l\t\((\w+),pc,d[0-7]\.w\),(a[0-5])", texts[a])
        if m and re.fullmatch(r"j(?:mp|sr)\t\(%s\)" % m.group(2), texts[order[i + 1]]):
            reads.setdefault(m.group(1), set()).add(routine_of[a])
    mentions = {}
    for a in ins_at:
        for w in re.findall(r"\w+", texts[a]):
            if w in reads:
                mentions[w] = mentions.get(w, 0) + 1
    read_count = {}
    for a in ins_at:
        m = re.fullmatch(r"movea\.l\t\((\w+),pc,d[0-7]\.w\),a[0-5]", texts[a])
        if m and m.group(1) in reads:
            read_count[m.group(1)] = read_count.get(m.group(1), 0) + 1
    for table, targets in ptr_tables.items():
        name = labels.get(table)
        for t in targets:
            if name in reads and mentions[name] == read_count[name] and t in routine_of:
                callers[routine_of[t]] |= reads[name] - {routine_of[t]}
            else:
                indirect.append(t)
    indirect += list(task_sites.values()) + list(vectors.values())
    # code whose address is taken (lea, pea, an immediate) can be entered from anywhere
    for a, ins in ins_at.items():
        if ins.flow == "next":
            # (the ROM test loads 0x10000, 0x20000 and 0x30000 as the starts of the blocks it sums:
            # data addresses that happen to lie in code or data of other routines)
            indirect += [address_of[w] for w in re.findall(r"[(#](\w+)[,)]", texts[a])
                         if w in address_of and address_of[w] not in (0x10000, 0x20000, 0x30000)]
    for t in indirect:
        if t in routine_of:
            callers[routine_of[t]].add(None)
    unknown = {None}
    families, fixed = {}, set()
    for name, addrs in routines.items():
        offsets = [int(m, 16) for a in addrs for m in A6_FIELD.findall(texts[a])]
        family = type_family(name) if name else None
        loaded = any(A6_LOADED.search(texts[a]) for a in addrs)
        area = area_family(addrs) if name and loaded else None
        if area and all(0 <= o < OBJECT_SIZE for o in offsets):
            # its own operands are named; what it calls is not followed (a6 may be unset at a call)
            families[name] = {(area[0], "")}
            fixed.add(name)
            if not area[1]:
                unknown.add(name)
        elif (loaded or any(not 0 <= o < OBJECT_SIZE for o in offsets)
                or (family and family[0] not in FIELD_FAMILIES) or (not family and not callers[name])):
            unknown.add(name)
        elif family:
            families[name] = {family}
            fixed.add(name)
        else:
            families[name] = set()
    changed = True
    while changed:
        changed = False
        for name in list(families):
            if name in fixed:
                continue
            if callers[name] & unknown:
                del families[name]
                unknown.add(name)
                changed = True
                continue
            merged = set().union(*(families[c] for c in callers[name]))
            if merged != families[name]:
                families[name] = merged
                changed = True
    return {name: found for name, found in families.items() if found}


# the allocators return the new slot in a4, and the scope of the names that fit any slot of that pool
# object fields that hold the address of another object, and what kind (object_fields.txt gives the evidence)
POINTER_FIELDS = {"e012_target": "player", "b0_target": "player", "b1_target": "player",
                  "e03_target": "common", "e04_target": "common", "e05_target": "common",
                  "e06_target": "common", "e08_target": "common", "b3_target": "common",
                  "obj_held_by": "common", "obj_container": "common", "obj_grip_target": "common",
                  "h_owner": "common", "h05_owner": "common", "h1b_owner": "common", "h2c_owner": "common",
                  "h17_owner": "boss 05", "h33_owner": "common",
                  "h35_obj_a": "handler 35", "h35_obj_b": "handler 35", "h35_obj_c": "handler 35"}
# h17_owner: the only code that makes a handler of type 0x17 is boss_type_5_2_00, which stores its own slot.
# h35_obj_a to _c: handler_type_35 stores slots there that it has just given type 0x35.
POINTER_LOADED = re.compile(r"movea\.[wl]\t\((\w+),a6\),(a[0-4])")
ALLOCATORS = {"list_pop_a4": "handler", "obj_child_alloc": "child", "obj_child_alloc_a3": "child",
              "obj40_alloc": "obj40", "enemy_alloc": "common", "boss_alloc": "common",
              "weapon_alloc": "common", "item_alloc": "common", "container_alloc": "common"}


def name_new_objects(fields, used, routines, known):
    """Names for (0xNN,aR) operands, R = 0 to 4, where every path from the start of the routine (the
    code from one named label to the next) gives aR the same kind of object: a4 after an allocator
    call is a slot of that pool, a register loaded with the address of an object pool (POOLS) is a slot
    of it and stays one over "lea (0xc0,aR),aR". Any other write to the register, and any other call, ends the knowledge; where paths
    with different knowledge meet, nothing is named."""
    scopes = {kind: fields.get(kind, {}) for kind in set(ALLOCATORS.values())}
    scopes["common"] = fields.get("common", {})
    scopes["handler"] = fields.get("handler", {})
    scopes["player"] = dict(fields.get("common", {}))
    scopes["player"].update(fields.get("player", {}))
    for kind in set(POOLS.values()) | set(POINTER_VARS.values()) | set(ADDRESS_KINDS.values()) | {k for kinds in list(ENTRY_KINDS.values()) + list(RETURN_KINDS.values())
                                       for k in kinds.values()}:
        scopes.setdefault(kind, fields.get(kind, {}))       # records with only their own fields
    for kind in POINTER_FIELDS.values():
        if " " in kind and kind not in scopes:
            family, number = kind.split()
            scopes[kind] = dict(scopes["handler" if family == "handler" else "common"])
            scopes[kind].update(fields.get((family, number), fields.get((family, number.lstrip("0")), {})))
    regs = ("a0", "a1", "a2", "a3", "a4")
    writes = {r: re.compile(r",%s$|\(%s\)\+|-\(%s\)|movem\.[wl]\t\S+,\S*%s" % (r, r, r, r)) for r in regs}
    field_of = {r: re.compile(r"\((0x[0-9a-f]+),%s\)" % r) for r in regs}
    routine_of = {a: name for name, addrs in routines.items() for a in addrs}
    entered = set()                         # addresses that another routine branches or calls to
    for a, ins in ins_at.items():
        entered.update(t for t in ins.targets if routine_of.get(t) != routine_of[a])
    address_of = {name: a for a, name in labels.items()}

    def table_targets(text):
        """The entries of the word table a "jmp (T,pc,dN.w)" or "jsr (T,pc,dN.w)" goes through, when
        the table is a known jump table."""
        m = re.fullmatch(r"(?:jsr|jmp)\t\((\w+),pc,d[0-7]\.w\)", text)
        return list(jump_tables.get(address_of.get(m.group(1)), ())) if m else []

    # registers a routine may change: those its own code writes, those of every routine it calls,
    # jumps or falls into, and all of them when it calls or jumps through a register or a table
    clobbers = {}
    leaves = {}
    for name, addrs in routines.items():
        inside = set(addrs)
        own, out = set(), set()
        for a in addrs:
            ins, text = ins_at[a], texts[a]
            own.update(r for r in regs if writes[r].search(text))
            following = list(ins.targets)
            through = table_targets(text)       # a jmp or jsr through a word table with known entries
            if through:
                following += through
            if ins.flow not in ("stop", "jump"):
                following.append(a + ins.length)
            elif ins.flow == "jump" and not ins.targets and not through:
                own.update(regs)
            if text.startswith(("jsr", "bsr")) and not ins.targets and not through:
                own.update(regs)
            if re.search(r"\(a[0-6]\)$|,pc,d[0-7]\.w\)$", text) and text.startswith(("jsr", "jmp")) and not through:
                own.update(regs)
            out.update(routine_of[t] for t in following if t in routine_of and t not in inside)
            if any(t not in routine_of for t in following):
                own.update(regs)
        clobbers[name], leaves[name] = own, out
    changed = True
    while changed:
        changed = False
        for name in routines:
            merged = set(clobbers[name]).union(*(clobbers[n] for n in leaves[name]))
            if merged != clobbers[name]:
                clobbers[name] = merged
                changed = True
    for name, addrs in routines.items():
        if name is None:
            continue
        inside = set(addrs)
        state = {a: {} for a in addrs if a == addrs[0] or a in entered}     # {register: kind} on entry
        for declared, kinds in ENTRY_KINDS.items():
            if name == declared or name.startswith(declared + "_"):
                state[addrs[0]] = dict(kinds)
        work = list(state)
        pending = [a for a in reversed(addrs) if a not in state]
        while work or pending:
            if not work:                    # code no path above reaches: nothing is known at its start
                a = pending.pop()
                if a not in state:
                    state[a] = {}
                    work.append(a)
                continue
            a = work.pop()
            ins, text = ins_at[a], texts[a]
            after = dict(state[a])
            for r in regs:
                if text == "lea\t(0xc0,%s),%s" % (r, r) and after.get(r) in ("player", "common", "handler"):
                    # the next slot of the pool; the enemy slots follow the two players
                    after[r] = "common" if after[r] == "player" else after[r]
                elif text == "lea\t(0x40,%s),%s" % (r, r) and after.get(r) == "child":
                    pass                # the next child slot (0x40 bytes each)
                elif text == "lea\t(0x10,%s),%s" % (r, r) and after.get(r) == "taskslot":
                    pass                # the next task slot (16 slots of 0x10 bytes at ram_task_slots)
                elif writes[r].search(text):
                    after.pop(r, None)
                    after.pop(r + ":family", None)
            # a handler slot whose type the routine sets: the fields of that handler type apply from there
            typed = re.fullmatch(r"move\.b\t#0x([0-9a-f]+),\((?:obj_type|0x13),(a[0-4])\)", text) or \
                re.fullmatch(r"clr\.b\t\(()(?:obj_type|0x13),(a[0-4])\)", text)
            family = after.get(typed.group(2) + ":family") if typed else None
            if typed and after.get(typed.group(2)) == "common" and family:
                # a slot from enemy_alloc, boss_alloc, ...: the fields of that type of the class apply
                number = int(typed.group(1) or "0", 16)
                kind = "%s %02x" % (family, number)
                if kind not in scopes:
                    scopes[kind] = dict(scopes["common"])
                    scopes[kind].update(fields.get((family, "%02x" % number), fields.get((family, "%x" % number), {})))
                after[typed.group(2)] = kind
            if typed and after.get(typed.group(2)) == "handler":
                kind = "handler %02x" % int(typed.group(1) or "0", 16)
                if kind not in scopes:
                    scopes[kind] = dict(scopes["handler"])
                    scopes[kind].update(fields.get(("handler", kind[-2:]), {}))
                after[typed.group(2)] = kind
            # "movea.l a6,aR" in a routine whose a6 is an object gives aR the same object
            copied = re.fullmatch(r"movea\.l\ta6,(a[0-4])", text)
            if copied and name in known:
                families = {family for family, number in known[name]}
                if families <= {"player"}:
                    after[copied.group(1)] = "player"
                elif families <= {"player", "enemy", "boss", "weapon", "container", "item", "common"}:
                    after[copied.group(1)] = "common"
                elif len(families) == 1 and families <= {"handler", "child", "obj40"}:
                    after[copied.group(1)] = families.pop()
            # an object address that goes through a data register: "move.w (FIELD,a6),dN" then
            # "movea.w dN,aR"; any other write to dN ends it
            moved = re.fullmatch(r"movea\.[wl]\t(d[0-7]),(a[0-4])", text)
            via = after.get(moved.group(1)) if moved else None
            for d in [k for k in after if k[0] == "d"]:
                if re.search(r"[,\t]%s$" % d, text) and not text.startswith(("tst", "cmp", "btst")):
                    del after[d]
            held = re.fullmatch(r"move\.w\t\((\w+),a6\),(d[0-7])", text)
            if held and held.group(1) in POINTER_FIELDS:
                after[held.group(2)] = POINTER_FIELDS[held.group(1)]
            if via:
                after[moved.group(2)] = via
            p = POOL_LOADED.fullmatch(text)
            if p and p.group(1) not in POOLS:
                p = None
            call = re.fullmatch(r"(?:jsr|bsr(?:\.[sw])?)\t\(?(\w+)\)?(?:\.w|\.l)?", text)
            q = POINTER_LOADED.fullmatch(text)
            # the box entries obj_boxes_update stored for the object: "movea.l (obj_attack_rect,aB),aR"
            # (the field of a0 to a4 is still a number here; it counts when aB is a known object)
            rect = re.fullmatch(r"movea\.l\t\((\w+),(a[0-6])\),(a[0-4])", text)
            if rect:
                field = rect.group(1)
                if field.startswith("0x") and state[a].get(rect.group(2)) in ("common", "player"):
                    field = scopes[state[a][rect.group(2)]].get(int(field, 16))
                if field in ("obj_attack_rect", "obj_body_rect"):
                    after[rect.group(3)] = "attackbox" if field == "obj_attack_rect" else "bodybox"
            v = re.fullmatch(r"movea\.l\t\((ram_\w+)-RAM_A5_BASE,a5\),(a[0-4])", text)
            fixed = re.fullmatch(r"lea\t\(0x([0-9a-f]+)\)\.l,(a[0-4])", text)
            if fixed and int(fixed.group(1), 16) in ADDRESS_KINDS:
                after[fixed.group(2)] = ADDRESS_KINDS[int(fixed.group(1), 16)]
            elif v and v.group(1) in POINTER_VARS:
                after[v.group(2)] = POINTER_VARS[v.group(1)]
            elif q and q.group(1) in POINTER_FIELDS:
                after[q.group(2)] = POINTER_FIELDS[q.group(1)]
            elif p:
                after[p.group(2)] = POOLS[p.group(1)]
            elif ins.flow == "call" or text.startswith(("jsr", "bsr")):
                through = table_targets(text)
                called = [routine_of.get(t) for t in ins.targets or through]
                lost = set(regs) if not called or None in called else set().union(*(clobbers[n] for n in called))
                if re.search(r"\(a[0-6]\)$|,pc,d[0-7]\.w\)$", text) and not through:
                    lost = set(regs)
                after = {r: k for r, k in after.items() if r[:2] not in lost and r[0] == "a"}
                if call and call.group(1) in ALLOCATORS:
                    after["a4"] = ALLOCATORS[call.group(1)]
                    if call.group(1) in ALLOC_FAMILY:
                        after["a4:family"] = ALLOC_FAMILY[call.group(1)]
                if call and call.group(1) in RETURN_KINDS:
                    after.update(RETURN_KINDS[call.group(1)])
            following = [t for t in ins.targets if t in inside and ins.flow != "call"]
            if ins.flow not in ("stop", "jump") and a + ins.length in inside:
                following.append(a + ins.length)
            for t in following:
                if t not in state:
                    state[t] = dict(after)
                    work.append(t)
                else:
                    kept = {r: k for r, k in state[t].items() if after.get(r) == k}
                    if kept != state[t]:
                        state[t] = kept
                        work.append(t)
        # the type a slot gets also holds for the straight-line code before it, back to the allocation:
        # no label, call or branch lies between, and the register holds the same untyped slot there
        for i in range(len(addrs) - 1, 0, -1):
            a, before = addrs[i], addrs[i - 1]
            typed = re.fullmatch(r"move\.b\t#0x([0-9a-f]+),\((?:obj_type|0x13),(a[0-4])\)", texts[a]) or \
                re.fullmatch(r"clr\.b\t\(()(?:obj_type|0x13),(a[0-4])\)", texts[a])
            if typed and a in state:
                r, number = typed.group(2), int(typed.group(1) or "0", 16)
                family = "handler" if state[a].get(r) == "handler" else \
                    state[a].get(r + ":family") if state[a].get(r) == "common" else None
                if family:
                    kind = "%s %02x" % (family, number)
                    if kind not in scopes:
                        scopes[kind] = dict(scopes["handler" if family == "handler" else "common"])
                        scopes[kind].update(fields.get((family, "%02x" % number), fields.get((family, "%x" % number), {})))
                    state[a][r] = kind
            if a not in state or before not in state or a in labels or before + ins_at[before].length != a \
                    or ins_at[before].flow != "next" or texts[before].startswith(("jsr", "bsr")):
                continue
            for r, kind in state[a].items():
                if len(r) == 2 and " " in kind and state[before].get(r) in ("handler", "common") \
                        and kind.split()[0] in ("handler", state[before].get(r + ":family")):
                    state[before][r] = kind
        for a in addrs:
            for r, kind in state.get(a, {}).items():
                if r[0] != "a" or len(r) != 2:
                    continue

                def sub(m):
                    field = field_operand(scopes[kind], int(m.group(1), 16), used)
                    return f"({field},{r})" if field else m.group(0)
                texts[a] = field_of[r].sub(sub, texts[a])


def field_operand(scope, offset, used):
    """Name for an offset of a record: its field, the field it lies inside plus the distance, or None."""
    field = scope.get(offset)
    if not field:
        inside = [(o, n) for o, n in scope.items() if o < offset < o + FIELD_SIZE[n]]
        if not inside:
            return None
        field = inside[0][1]
        used.add(field)
        return f"{field}+{offset - inside[0][0]}"
    used.add(field)
    return field


def name_observed_kinds(fields, used, routines):
    """Names for "(0xNN,aR)" operands that are still numbers, from tools/operand_kinds.txt: lines
    "ADDRESS REGISTER KIND  # ..." say what the register pointed to at that instruction in MAME runs
    (bot/reg_taps.lua). KIND is "player", "common", "handler", a family with a type ("enemy 03",
    "handler 1b"), "each FAMILY ..." (the fields with one name in all of them) or a record scope of
    tools/object_fields.txt. This is what was seen, not what every path proves, so it is used last and
    only where the rules above left a number. A type counts only where the name of the routine has the
    dispatch on it ("_13_NN" for a6, "_aR_13_NN" for aR) or a "@typed" line of tools/object_fields.txt
    gives the evidence in the code; elsewhere the family alone is used. An offset
    inside a field is written as the field plus the distance."""
    path = os.path.join(ROOT, "tools", "operand_kinds.txt")
    if not os.path.exists(path):
        return

    routine_of = {a: name for name, addrs in routines.items() for a in addrs}

    def scope_of(kind, a, reg):
        words = kind.split()
        if words[0] == "each":
            scopes = [scope_of(word, a, reg) for word in words[1:]]
            return {o: n for o, n in scopes[0].items() if all(t.get(o) == n for t in scopes)}
        if len(words) == 2:
            proof = ("_13_%s" if reg == "a6" else "_" + reg + "_13_%s") % words[1]
            if not re.search(proof + r"(_|$)", routine_of[a] or "") and (routine_of[a], reg) not in TYPED_SEEN \
                    and (a, reg) not in proven:
                words = words[:1]
        if words[0] == "common":
            return dict(fields.get("common", {}))
        if words[0] == "player":
            scope = dict(fields.get("common", {}))
            scope.update(fields.get("player", {}))
            return scope
        if len(words) == 1 and words[0] not in ("enemy", "weapon", "boss", "container", "item"):
            return dict(fields.get(words[0], {}))
        if len(words) == 1:
            return dict(fields.get("common", {}))
        scope = {} if words[0] in NOT_COMMON else dict(fields.get("common", {}))
        scope.update(fields.get(words[0], {}))
        number = int(words[1], 16)
        scope.update(fields.get((words[0], "%02x" % number), fields.get((words[0], "%x" % number), {})))
        return scope

    seen = [line.split("#")[0].split() for line in open(path)]
    proofs = os.path.join(ROOT, "tools", "operand_proofs.txt")      # the same lines, shown by the code
    proven = set()
    if os.path.exists(proofs):
        for line in open(proofs):
            spec = line.split("#")[0].split()
            if spec:
                seen.append(spec)
                proven.add((int(spec[0], 16), spec[1]))
    seen += [[f"{a:x}", reg] + kind.split() for (name, reg), kind in TYPED_FIXED.items() for a in routines[name]]
    for spec in seen:
        if not spec:
            continue
        a, reg, kind = int(spec[0], 16), spec[1], " ".join(spec[2:])
        if a not in texts:
            sys.exit(f"operand_kinds.txt: no instruction at 0x{a:06x}")
        scope = scope_of(kind, a, reg)

        def sub(m):
            field = field_operand(scope, int(m.group(1), 16), used)
            return f"({field},{reg})" if field else m.group(0)
        texts[a] = re.sub(r"\((0x[0-9a-f]+),%s\)" % reg, sub, texts[a])


def name_object_fields():
    fields = read_object_fields()
    names = {n for scope in fields.values() for n in scope.values()}
    clash = names & (set(labels.values()) | set(hardware.values()))
    if clash:
        sys.exit(f"object_fields.txt: field names are also labels: {sorted(clash)}")
    routines, used = {}, set()
    name = None
    for a in sorted(ins_at):
        if a in labels and not labels[a].startswith("loc_"):
            name = labels[a]
        routines.setdefault(name, []).append(a)
    known = routine_families(routines)
    for name in COMMON_ROUTINES:
        if name not in routines:
            sys.exit(f"object_fields.txt: @routines names no routine {name}")
        offsets = [int(m, 16) for a in routines[name] for m in A6_FIELD.findall(texts[a])]
        if any(A6_LOADED.search(texts[a]) for a in routines[name]) or any(not 0 <= o < OBJECT_SIZE for o in offsets):
            sys.exit(f"object_fields.txt: @routines routine {name} loads a6 or leaves the slot")
        known[name] = {("common", "")}
    for name, families in known.items():
        typed = []
        for family, number in families:
            typed.append({} if family in NOT_COMMON else dict(fields.get("common", {})))
            typed[-1].update(fields.get(family, {}))
            typed[-1].update(fields.get((family, number), {}))
        scope = {o: n for o, n in typed[0].items() if all(t.get(o) == n for t in typed)}

        def sub(m):
            field = field_operand(scope, int(m.group(1), 16), used)
            return f"({field},a6)" if field else m.group(0)
        for a in routines[name]:
            texts[a] = A6_FIELD.sub(sub, texts[a])
        # "lea (FIELD,a6),aR" right before a predecrement use of aR takes the end address of the field
        # that stops there (BCD adds work from the last byte down): written as that field plus its size
        order_of = routines[name]
        for i, a in enumerate(order_of[:-1]):
            m = re.fullmatch(r"lea\t\((\w+),a6\),(a[0-4])", texts[a])
            if not m or f"-({m.group(2)})" not in texts[order_of[i + 1]] + texts[order_of[min(i + 2, len(order_of) - 1)]]:
                continue
            offset = int(m.group(1), 16) if m.group(1).startswith("0x") else \
                next((o for o, n in scope.items() if n == m.group(1)), None)
            ending = [n for o, n in scope.items() if offset is not None and o + FIELD_SIZE[n] == offset]
            if ending:
                used.add(ending[0])
                texts[a] = f"lea\t({ending[0]}+0x{FIELD_SIZE[ending[0]]:x},a6),{m.group(2)}"
    name_new_objects(fields, used, routines, known)
    name_observed_kinds(fields, used, routines)
    return sorted({(o, n) for scope in fields.values() for o, n in scope.items() if n in used})


object_field_equs = name_object_fields()


# ---- animation scripts
# obj_anim_start takes a1 = a script of 4-byte entries: a word offset from the entry to its frame data,
# a time byte (+0x28) and a flag byte (+0x29). An entry with a negative second word ends the script; its
# first word is the offset back to the entry obj_anim_step goes on with (scripts that start inside a
# longer one go back to before their own start). Bytes 4 and 5 of the frame data
# are the body box id (+0x2c) and the attack box id (+0x2d). "movea.l #SCRIPT,a1" right before a jmp or
# jsr to obj_anim_start gets a comment with what the script itself shows.
def anim_script_summary(script):
    """Text for a well-formed script, else None."""
    times, attack_boxes, entry = [], set(), script
    while entry + 4 <= SIZE:
        offset = int.from_bytes(rom[entry:entry + 2], "big", signed=True)
        time, flags = rom[entry + 2], rom[entry + 3]
        if time & 0x80:
            back = entry + offset
            if not times or (back - script) % 4 or not 0x400 <= back < entry:
                return None
            if back == entry - 4:
                end = "then stays on the last"
            elif back < script:
                before = (script - back) // 4
                end = f"then goes on {before} entr{'y' if before == 1 else 'ies'} before its start"
            else:
                end = f"then repeats from frame {(back - script) // 4}"
            text = f"animation: {len(times)} frame{'s' if len(times) > 1 else ''}, {sum(times)} ticks, {end}"
            if attack_boxes:
                text += "; attack box " + ", ".join(f"0x{b:x}" for b in sorted(attack_boxes))
            return text
        frame = entry + offset
        if offset & 1 or not 0x400 <= frame <= SIZE - 8 or time == 0:
            return None
        times.append(time)
        if rom[frame + 5]:
            attack_boxes.add(rom[frame + 5])
        entry += 4
    return None


def anim_script_entries(scripts):
    """{entry address: comment} for the 4-byte entries of the well-formed scripts given by address."""
    found = {}
    for script in sorted(scripts):
        if anim_script_summary(script) is None:
            continue
        entry = script
        while True:
            offset = int.from_bytes(rom[entry:entry + 2], "big", signed=True)
            time, flags = rom[entry + 2], rom[entry + 3]
            first = f"animation script 0x{script:06X}: " if entry == script and entry not in found else ""
            if time & 0x80:
                found.setdefault(entry, f"{first}end, goes on at the entry at 0x{entry + offset:06X}")
                break
            text = f"{first}frame data 0x{entry + offset:06X}, {time} tick{'s' if time != 1 else ''}"
            if flags:
                text += f", flags 0x{flags:02x}"
            found.setdefault(entry, text)
            entry += 4
    return found


SHAPE_TABLE = 0x646a2          # obj_draw_sprites: 8 bytes per shape, the first word is the number of tiles
SHAPE_COUNT = 104              # the step words of the shapes start right after entry 103 (0x649e2)


def anim_frame_lines(entries):
    """{frame address: (length, lines)} for the frame data the script entries point to. A frame is
    byte 0 format (index of obj_draw_sprites_data), byte 2 shape, bytes 4 and 5 body and attack box,
    words x offset, y offset and attribute, then the tile words from +0xc: one word when the attribute
    is 0x100 or more, else one per tile of the shape (formats 0, 4, 0x10) or a tile and an attribute
    word per tile (formats 8, 0xc, 0x18). Format 0x14 reads one tile word per tile like format 4; its
    extra records are in the step list of the shape."""
    found, taken = {}, 0
    for entry in sorted(entries):
        if rom[entry + 2] & 0x80:
            continue
        frame = entry + int.from_bytes(rom[entry:entry + 2], "big", signed=True)
        fmt, shape = rom[frame], rom[frame + 2]
        attribute = rom[frame + 10] << 8 | rom[frame + 11]
        count = rom[SHAPE_TABLE + shape * 8] << 8 | rom[SHAPE_TABLE + shape * 8 + 1]
        if attribute >= 0x100:
            words = 1
        elif fmt in (0x00, 0x04, 0x10, 0x14):
            words = count
        elif fmt in (0x08, 0x0c, 0x18):
            words = 2 * count
        else:
            continue
        found[frame] = 12 + 2 * words
    result = {}
    for frame in sorted(found):
        length = found[frame]
        if frame < taken or frame + length > SIZE:
            continue
        inside = range(frame + 1, frame + length)
        if frame in ins_at or frame in entries or any(
                b in labels or b in ins_at or b in entries or b in ptr_entry or b in anim_pointers
                or b in anim_offsets for b in inside):
            continue
        word = lambda a: f"0x{rom[a] << 8 | rom[a + 1]:04x}"
        lines = ["\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[frame:frame + 6])
                 + f"\t| frame 0x{frame:06X}: format 0x{rom[frame]:02x}, shape 0x{rom[frame + 2]:02x}, "
                   f"body box 0x{rom[frame + 4]:02x}, attack box 0x{rom[frame + 5]:02x}",
                 f"\t.short\t{word(frame + 6)},{word(frame + 8)},{word(frame + 10)}\t| x offset, y offset, attribute"]
        tiles = [word(a) for a in range(frame + 12, frame + length, 2)]
        pairs = rom[frame] in (0x08, 0x0c, 0x18) and rom[frame + 10] == 0
        label = "tile and attribute pairs" if pairs else "tiles (a negative word leaves the place empty)"
        for i in range(0, len(tiles), 8):
            lines.append("\t.short\t" + ",".join(tiles[i:i + 8]) + (f"\t| {label}" if i == 0 else ""))
        result[frame] = (length, lines)
        taken = frame + length
    return result


def field_tables(field):
    """Addresses of the tables that routines store in an object field: an immediate
    ("move.l #TABLE,(FIELD,aR)"), the entries of a table of longs ("move.l (T,pc,dN.w),(FIELD,aR)") or
    the entries of a table of word offsets ("move.w (T,pc,d0.w),d1", "lea (T,pc,d1.w),a1",
    "move.l a1,(FIELD,a6)"). The entries of T run to the next label or instruction."""
    address_of = {name: a for a, name in labels.items()}
    order = sorted(ins_at)
    found = set()

    def entries(table, size):
        a = table
        while a not in ins_at and (a == table or a not in labels) and a + size <= SIZE:
            yield a
            a += size

    for i, a in enumerate(order):
        text = texts[a]
        m = re.fullmatch(r"move\.l\t#0x([0-9a-f]+),\(%s,a[0-6]\)" % field, text)
        if m:
            found.add(int(m.group(1), 16))
        m = re.fullmatch(r"move\.l\t\((\w+),pc,d[0-7]\.w\),\(%s,a[0-6]\)" % field, text)
        if m and m.group(1) in address_of:
            for e in entries(address_of[m.group(1)], 4):
                value = int.from_bytes(rom[e:e + 4], "big")
                if value & 1 or not 0x400 <= value < SIZE:
                    break
                found.add(value)
        if text == f"move.l\ta1,({field},a6)" and i >= 2:
            m = re.fullmatch(r"lea\t\((\w+),pc,d1\.w\),a1", texts[order[i - 1]])
            if m and m.group(1) in address_of and texts[order[i - 2]] == f"move.w\t({m.group(1)},pc,d0.w),d1":
                table = address_of[m.group(1)]
                first = SIZE        # the offsets end where the first table they point to starts
                for e in entries(table, 2):
                    value = table + s16(rom[e] << 8 | rom[e + 1])
                    if value & 1 or not 0x400 <= value < SIZE or e >= first:
                        break
                    found.add(value)
                    if value > table:
                        first = min(first, value)
    return found


def box_table_lines():
    """{address: (8, line)} for the body box part of the tables that the type routines store in
    obj_box_table ("move.l #TABLE,(obj_box_table,aR)"). obj_boxes_update reads the first word as the
    offset of the attack box entries and takes the body box of id N from the 8 bytes at N * 8, adding
    its first two words to x and y for the centre; attack_vs_body adds words 2 and 3 of the two boxes and
    compares the sums with the distance of the centres, so they are half the width and the height.
    Only the entries before that offset are written this way."""
    found = {}
    for table in sorted(box_tables):
        offset = rom[table] << 8 | rom[table + 1]
        if offset % 8 or not 8 <= offset <= 0x400 or table in ins_at:
            continue
        if any(b in labels or b in ins_at or b in anim_entries or b in anim_frames
               for b in range(table + 1, table + offset)):
            continue
        for a in range(table, table + offset, 8):
            words = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, a + 8, 2))
            if a == table:
                text = f"box table 0x{table:06X}: offset of the attack box entries, then 0"
            else:
                text = f"body box 0x{(a - table) // 8:02x}: x offset, y offset, half width, half height"
            found[a] = f"\t.short\t{words}\t| {text}"
        # the attack box entries (0x10 bytes each, obj_boxes_update) up to the next label, instruction
        # or script, when that distance is a multiple of 0x10; the list is cut at the first entry
        # whose word +8 is not a multiple of 0x20 below 0x1000 (the attack data rows are 0x20 apart)
        end = table + offset
        while end < SIZE and end - table - offset < 0x800 and not (
                end > table + offset and end in labels or end in ins_at or end in anim_entries or end in anim_frames):
            end += 1
        if (end - table - offset) % 16 or end - table - offset >= 0x800:
            continue
        for a in range(table + offset, end, 16):
            index = rom[a + 8] << 8 | rom[a + 9]
            if index % 0x20 or index >= 0x1000:     # not an attack data index: other data from here on
                break
            first = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, a + 8, 2))
            second = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a + 8, a + 16, 2))
            found.setdefault(a, f"\t.short\t{first}\t| attack box 0x{(a - table - offset) // 16:02x}: x offset, y offset, half width, half height")
            found.setdefault(a + 8, f"\t.short\t{second}\t|   attack data index, word +0xa (low byte: hit type), +0xc, +0xe")
    return found


def move_table_lines():
    """{address: line} for the tables that routines store in obj_move_table ("move.l #TABLE,
    (obj_move_table,aR)"): obj_move_by_table takes the pair of words at obj_dir * 4 as the x and y step
    (8.8). A table is written up to the next label, instruction, other table or 0x20 entries, when
    that distance is a multiple of 4."""
    found = {}
    tables = sorted({int(m.group(1), 16) for text in texts.values()
                     for m in [re.fullmatch(r"move\.l\t#0x([0-9a-f]+),\((?:obj_move_table|0x32),a[0-6]\)", text)] if m})
    # the same tables loaded with "lea (TABLE,pc),aR" right before "move.l aR,(obj_move_table,a6)"
    address_of = {name: a for a, name in labels.items()}
    order = sorted(ins_at)
    for i, a in enumerate(order[:-1]):
        m = re.fullmatch(r"lea\t\((\w+)(?:,pc\)|\)\.[wl]),(a[0-5])", texts[a])
        if m and m.group(1) in address_of and texts[order[i + 1]] == f"move.l\t{m.group(2)},(obj_move_table,a6)":
            if address_of[m.group(1)] not in tables:
                tables.append(address_of[m.group(1)])
    # a routine that stores a table address may index further tables of 0x20 directions behind it (one
    # per speed): they are taken while each starts with x = 0, y > 0, has y = 0 at directions 8 and 0x18,
    # x = 0 and y < 0 at direction 0x10 and x < 0 at direction 0x18
    for table in list(tables):
        follower = table + 0x80
        while (follower not in tables and follower + 0x80 <= SIZE and (rom[follower] << 8 | rom[follower + 1]) == 0
               and 0 < (rom[follower + 2] << 8 | rom[follower + 3]) < 0x4000
               and (rom[follower + 34] << 8 | rom[follower + 35]) == 0
               and (rom[follower + 64] << 8 | rom[follower + 65]) == 0 and rom[follower + 66] & 0x80
               and (rom[follower + 98] << 8 | rom[follower + 99]) == 0 and rom[follower + 96] & 0x80
               and not any(b in labels or b in ins_at for b in range(follower, follower + 0x80))):
            tables.append(follower)
            follower += 0x80
    tables.sort()
    for table in tables:
        end = table + 4
        while (end < table + 0x80 and end not in labels and end not in ins_at and end not in tables
               and end not in anim_entries and end not in anim_frames and end not in box_lines):
            end += 1
        if (end - table) % 4 or table in ins_at or table in anim_entries or table in anim_frames:
            continue
        if any(b in labels or b in ins_at for b in range(table + 1, table + 4)):
            continue
        for a in range(table, end, 4):
            first = f"move table 0x{table:06X}, " if a == table else ""
            found[a] = (f"\t.short\t0x{rom[a] << 8 | rom[a + 1]:04x},0x{rom[a + 2] << 8 | rom[a + 3]:04x}"
                        f"\t| {first}direction 0x{(a - table) // 4:02x}: x step, y step")
    return found


def palette_lines():
    """{address: comment} for the palettes (16 colour words) that stage_palettes_load copies: the
    entries of the four pointer tables by ram_stage, 32 palettes each for the object, scroll 2 and
    scroll 3 pages, 16 for scroll 1, and the 16 scroll 1 palettes of stage_palettes_scroll1_data_2."""
    address_of = {name: a for a, name in labels.items()}
    found = {}
    fixed = address_of["stage_palettes_scroll1_data_2"]
    blocks = [(fixed, 16, "scroll 1 palette (all stages)")]
    for name, count, page in (("stage_palettes_obj_data", 32, "object"), ("stage_palettes_scroll1_data", 16, "scroll 1"),
                              ("stage_palettes_scroll2_data", 32, "scroll 2"), ("stage_palettes_scroll3_data", 32, "scroll 3")):
        table = address_of[name]
        for stage in range(10):
            blocks.append((int.from_bytes(rom[table + 4 * stage:table + 4 * stage + 4], "big"), count,
                           f"{page} palette, stage {stage}"))
    for start, count, text in blocks:
        for i in range(count):
            found.setdefault(start + 32 * i, f"{text}, number 0x{i:02x}")
    return found


def data_pointer_tables():
    """{address: line} for tables of long addresses that code reads as data: "movea.l/move.l
    (TABLE,pc,dN.w),..." or "lea (TABLE,pc),aM" followed within three instructions by a long read
    "(0x0,aM,dN.w)". Entries run from the table label to the next label or instruction while each long
    is an even address inside the ROM; an entry shows the label of its target when there is one."""
    address_of = {name: a for a, name in labels.items()}
    order = sorted(ins_at)
    tables = set()
    for i, a in enumerate(order):
        m = re.match(r"movea?\.l\t\((\w+),pc,d[0-7]\.w\),", texts[a])
        if m and m.group(1) in address_of:
            tables.add(address_of[m.group(1)])
        m = re.fullmatch(r"lea\t\((\w+),pc\),(a[0-6])", texts[a])
        if m and m.group(1) in address_of:
            for b in order[i + 1:i + 4]:
                if re.match(r"movea?\.l\t\(0x0,%s,d[0-7]\.w\)," % m.group(2), texts[b]):
                    tables.add(address_of[m.group(1)])
    found = {}
    for table in sorted(tables):
        a = table
        while (a not in ins_at and a not in ptr_entry and a not in anim_pointers and not jump_tables.get(a)
               and (a == table or a not in labels)
               and not any(b in labels or b in ins_at for b in range(a + 1, a + 4))):
            value = int.from_bytes(rom[a:a + 4], "big")
            if value & 1 or not 0x400 <= value < SIZE:
                break
            found[a] = f"\t.long\t{labels.get(value, f'0x{value:08x}')}\t| data pointer"
            a += 4
    return found


def text_string_lines():
    """{address: (length, line)} for text_strings: word offsets from the table to each string, then
    the strings text_print reads: column, row and attribute bytes, characters (ASCII), 0x5c for a new
    position (three more bytes), 0 for the end. One line per position, with the text in the comment."""
    address_of = {name: a for a, name in labels.items()}
    table = address_of["text_strings"]
    count = (rom[table] << 8 | rom[table + 1]) // 2
    offsets = [rom[table + 2 * i] << 8 | rom[table + 2 * i + 1] for i in range(count)]
    found = {}
    for i, offset in enumerate(offsets):
        found[table + 2 * i] = (2, f"\t.short\t0x{offset:04x}\t| string 0x{i:02x} at 0x{table + offset:06X}")
    limit = min(a for a in labels if a > table)
    for i, offset in enumerate(offsets):
        a, first = table + offset, True
        while a + 3 < limit and a not in found:
            end = a + 3
            while end < limit and rom[end] not in (0x00, 0x5c):
                end += 1
            if end >= limit:
                break
            text = "".join(chr(b) if 0x20 <= b < 0x7f and b != 0x22 else f"<{b:02x}>" for b in rom[a + 3:end])
            data = ",".join(f"0x{b:02x}" for b in rom[a:end + 1])
            head = f"string 0x{i:02x}: " if first else ""
            found[a] = (end + 1 - a, f"\t.byte\t{data}\t| {head}column 0x{rom[a]:02x}, row 0x{rom[a + 1]:02x}, "
                                    f"attribute 0x{rom[a + 2]:02x}: \"{text}\"")
            first = False
            if rom[end] == 0:
                break
            a = end + 1
    return found


def typed_string_lines(name="typed_strings", header=2, what="typed string"):
    """{address: (length, lines)} for typed_strings: word offsets from the table to each string, then
    the strings typed_text_run reads: a delay byte, a mode byte (index of typed_text_run_data), and
    lines of words: scroll 1 offset, attribute, tile codes (0x4400 is added), ended by a negative word
    (another line follows) or 0 (end of the string). tile_lists (tile_list_print) has the same lines
    without the two header bytes."""
    address_of = {name: a for a, name in labels.items()}
    table = address_of[name]
    count = (rom[table] << 8 | rom[table + 1]) // 2
    offsets = [rom[table + 2 * i] << 8 | rom[table + 2 * i + 1] for i in range(count)]
    found = {}
    for i, offset in enumerate(offsets):
        found[table + 2 * i] = (2, [f"\t.short\t0x{offset:04x}\t| {what} 0x{i:02x} at 0x{table + offset:06X}"])
    limit = min(a for a in labels if a > table)
    word = lambda a: rom[a] << 8 | rom[a + 1]
    for i, offset in sorted(enumerate(offsets), key=lambda item: item[1]):
        a = table + offset
        if a in found or a + 2 > limit:
            continue
        if header:
            found[a] = (2, [f"\t.byte\t0x{rom[a]:02x},0x{rom[a + 1]:02x}\t| {what} 0x{i:02x}: delay {rom[a]}, mode {rom[a + 1]}"])
            a += 2
        while a + 6 <= limit and a not in found:
            end = a + 4
            while end + 2 <= limit and 0 < word(end) < 0x8000:
                end += 2
            if end + 2 > limit:
                break
            words = [f"0x{word(b):04x}" for b in range(a, end + 2, 2)]
            lines = [f"\t.short\t{','.join(words[k:k + 12])}" for k in range(0, len(words), 12)]
            lines[0] += f"\t| scroll 1 offset 0x{word(a):04x}, attribute 0x{word(a + 2):04x}, {len(words) - 3} tiles"
            tiles = [word(b) for b in range(a + 4, end, 2)]
            if tiles and all(0x20 <= t < 0x7f and t != 0x22 for t in tiles) and any(t != 0x20 for t in tiles):
                # in these strings the tile codes are the ASCII codes of the letters
                lines[0] += ': "' + "".join(chr(t) for t in tiles) + '"'
            found[a] = (end + 2 - a, lines)
            if word(end) == 0:
                break
            a = end + 2
    return found


def attract_screen_lines():
    """{address: (length, line)} for the tile data of attract_state10_screen (22 runs of 48 scroll 1
    tile words from attract_state10_screen_data, then 7 rows of 20 OBJ longs at 0xca040, a negative
    long is no sprite) and attract_region2_screen (16 runs of 16 tile words)."""
    address_of = {name: a for a, name in labels.items()}
    found = {}
    word = lambda a: f"0x{rom[a] << 8 | rom[a + 1]:04x}"
    base = address_of["attract_state10_screen_data"]
    for run in range(22):
        for part in range(4):
            a = base + run * 96 + part * 24
            text = f"\t| run {run} of 22: 48 scroll 1 tiles (0x4400 is added)" if part == 0 else ""
            found[a] = (24, "\t.short\t" + ",".join(word(b) for b in range(a, a + 24, 2)) + text)
    for row in range(7):
        for part in range(4):
            a = 0xca040 + row * 80 + part * 20
            text = f"\t| OBJ row {row} of 7: 20 longs (tile word, attribute word; negative: none)" if part == 0 else ""
            found[a] = (20, "\t.long\t" + ",".join(f"0x{int.from_bytes(rom[b:b + 4], 'big'):08x}"
                                                    for b in range(a, a + 20, 4)) + text)
    base = address_of["attract_region2_screen_data"]
    for run in range(16):
        a = base + run * 32
        found[a] = (32, "\t.short\t" + ",".join(word(b) for b in range(a, a + 32, 2))
                    + f"\t| run {run} of 16: 16 scroll 1 tiles (0x4400 is added)")
    return found


SPAWN_CLASSES = {0x02: "enemy", 0x04: "boss", 0x06: "weapon", 0x08: "handler", 0x0a: "container",
                 0x0c: "unique object", 0x10: "scroll spawner", 0x12: "item", 0x14: "obj40"}


def area_spawn_lines():
    """{address: (length, lines)} for the lists area_spawn_all walks: area_spawn_lists has a long per
    stage to word offsets by area (spawn_list_for_area); a list is spawn entries of 0xe bytes ended by a
    negative word. spawn_entry reads an entry as: word 0, x, y (0x8000 or more: a random part is added),
    class code byte (index of spawn_entry_a3_6_table), type, variant and parameter bytes, direction,
    the uncounted flag, the difficulty byte (negative: ram_difficulty_lo) and one more byte. The byte
    names are those of the enemy path (loc_0061BA); the other classes were not checked field by field."""
    address_of = {name: a for a, name in labels.items()}
    table = address_of["area_spawn_lists"]
    word = lambda a: rom[a] << 8 | rom[a + 1]
    found = {}
    for stage in range(10):
        lists = int.from_bytes(rom[table + 4 * stage:table + 4 * stage + 4], "big")
        found[table + 4 * stage] = (4, [f"\t.long\t0x{lists:08x}\t| stage {stage}"])
        offsets, lowest = [], 1 << 30
        while 2 * len(offsets) < lowest:
            offsets.append(word(lists + 2 * len(offsets)))
            lowest = min(lowest, offsets[-1])
        for area, offset in enumerate(offsets):
            found[lists + 2 * area] = (2, [f"\t.short\t0x{offset:04x}\t| stage {stage} area {area}: list at 0x{lists + offset:06X}"])
        for area, offset in enumerate(offsets):
            a = lists + offset
            while a not in found:
                if word(a) >= 0x8000:
                    found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| end of the list"])
                    break
                kind = SPAWN_CLASSES.get(rom[a + 6], "nothing")
                found[a] = (14, [
                    f"\t.short\t0x{word(a):04x},0x{word(a + 2):04x},0x{word(a + 4):04x}"
                    f"\t| spawn entry: word 0, x, y; {kind} type 0x{rom[a + 7]:02x}",
                    "\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[a + 6:a + 14])
                    + "\t| class code, type, variant, parameter, direction, uncounted, difficulty, last byte"])
                a += 14
    # the lists area_spawner_step runs: the same entries behind a compare mode word; word 0 of an entry
    # is the position compared with the screen position, 0x8000 and a word set a new mode
    for name in ("area_step_lists", "area_spawner_step_2_00_data"):
        table = address_of[name]
        for stage in range(10):
            lists = int.from_bytes(rom[table + 4 * stage:table + 4 * stage + 4], "big")
            found[table + 4 * stage] = (4, [f"\t.long\t0x{lists:08x}\t| stage {stage}"])
            offsets, lowest = [], 1 << 30
            while 2 * len(offsets) < lowest:
                offsets.append(word(lists + 2 * len(offsets)))
                lowest = min(lowest, offsets[-1])
            for area, offset in enumerate(offsets):
                found.setdefault(lists + 2 * area, (2, [f"\t.short\t0x{offset:04x}\t| stage {stage} area {area}: step list at 0x{lists + offset:06X}"]))
            for area, offset in enumerate(offsets):
                a = lists + offset
                if a in found:
                    continue
                found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| step list: compare mode"])
                a += 2
                while a not in found:
                    if word(a) == 0x8000:
                        found[a] = (4, [f"\t.short\t0x8000,0x{word(a + 2):04x}\t| new compare mode"])
                        a += 4
                        continue
                    if word(a) > 0x8000:
                        found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| end of the list"])
                        break
                    kind = SPAWN_CLASSES.get(rom[a + 6], "nothing")
                    found[a] = (14, [
                        f"\t.short\t0x{word(a):04x},0x{word(a + 2):04x},0x{word(a + 4):04x}"
                        f"\t| spawn entry: trigger position, x, y; {kind} type 0x{rom[a + 7]:02x}",
                        "\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[a + 6:a + 14])
                        + "\t| class code, type, variant, parameter, direction, uncounted, difficulty, last byte"])
                    a += 14
    return found


def scroll_spawn_lines():
    """{address: (length, lines)} for the lists of the scroll spawner (scroll_spawner_run_2_00_data and
    _data_2: a long per stage, word offsets per area). A list is a compare mode word, then records:
    a negative word is a list command (scroll_spawner_cmd_data: 0x8000 and a mode word, 0x8002 stop,
    0x8004 and a long go to); any other word is the position that starts a wave, followed by the wave
    header loc_005DC0 reads (time, +0xc word, +0x12 word, camera hold word, the address of the word
    after the wave's entries), the 0x10-byte entries scroll_spawn_place and spawn_obj_place read, and
    the command word 0x8000 + index of scroll_spawner_run_2_02_3_02_4_02_14_table (2: another wave
    header follows). Parsing of a list stops at the first record that does not fit; the rest stays bytes."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    long = lambda a: int.from_bytes(rom[a:a + 4], "big")
    found, lists = {}, []
    for name in ("scroll_spawner_run_2_00_data", "scroll_spawner_run_2_00_data_2"):
        table = address_of[name]
        for stage in range(8):
            base = long(table + 4 * stage)
            found[table + 4 * stage] = (4, [f"\t.long\t0x{base:08x}\t| stage {stage}"])
            offsets, lowest = [], 1 << 30
            while 2 * len(offsets) < lowest:
                offsets.append(word(base + 2 * len(offsets)))
                lowest = min(lowest, offsets[-1])
            for area, offset in enumerate(offsets):
                found.setdefault(base + 2 * area, (2, [
                    f"\t.short\t0x{offset:04x}\t| stage {stage} area {area}: scroll spawner list at 0x{base + offset:06X}"]))
                lists.append(base + offset)
            lists.append(base)
    bounds = sorted(set(lists) | {min(a for a in labels if a > max(lists))})

    def wave(a, limit):
        """Lines for a wave header at a and its entries; the address of its command word, or None."""
        after = long(a + 8)
        if not a + 12 <= after < limit or (after - a - 12) % 16 or word(after) < 0x8000:
            return None
        if any(word(b) >= 0x8000 for b in range(a + 12, after, 16)):
            return None
        found[a] = (12, [f"\t.short\t0x{word(a):04x},0x{word(a + 2):04x},0x{word(a + 4):04x},0x{word(a + 6):04x}"
                         "\t| wave: time, +0xc word, +0x12 word, camera hold word (0 holds)",
                         f"\t.long\t0x{after:08x}\t| address of the command word after the entries"])
        for b in range(a + 12, after, 16):
            kind = SPAWN_CLASSES.get(rom[b + 8], f"class 0x{rom[b + 8]:02x}")
            found[b] = (16, [
                f"\t.short\t0x{word(b):04x},0x{word(b + 2):04x},0x{word(b + 4):04x},0x{word(b + 6):04x}"
                f"\t| place entry: wait, wave flag, x, y; {kind} type 0x{rom[b + 9]:02x}",
                "\t.byte\t" + ",".join(f"0x{v:02x}" for v in rom[b + 8:b + 16])
                + "\t| class, type, variant, parameter, direction, uncounted, difficulty, last byte"])
        return after

    for start in sorted(set(lists)):
        limit = bounds[bounds.index(start) + 1]
        if start in found or start + 2 > limit:
            continue
        found[start] = (2, [f"\t.short\t0x{word(start):04x}\t| scroll spawner list: compare mode"])
        a = start + 2
        while a + 2 <= limit and a not in found:
            value = word(a)
            if value == 0x8000 and a + 4 <= limit:
                found[a] = (4, [f"\t.short\t0x8000,0x{word(a + 2):04x}\t| list command: new compare mode"])
                a += 4
            elif value == 0x8002:
                found[a] = (2, ["\t.short\t0x8002\t| list command: stop"])
                a += 2
            elif value == 0x8004 and a + 6 <= limit:
                found[a] = (6, ["\t.short\t0x8004\t| list command: go to", f"\t.long\t0x{long(a + 2):08x}"])
                break
            elif value >= 0x8000:
                break
            else:
                command = wave(a + 2, limit)
                if command is None:
                    break
                found[a] = (2, [f"\t.short\t0x{value:04x}\t| position that starts the wave"])
                while True:
                    code = word(command)
                    found[command] = (2, [f"\t.short\t0x{code:04x}\t| wave command 0x{code & 0xfff:x}"])
                    a = command + 2
                    if code != 0x8002:
                        break
                    command = wave(a, limit)
                    if command is None:
                        break
                if command is None or code not in (0x8000, 0x8006):
                    break
    return found


def tile_block_lines():
    """{address: (length, lines)} for tile_blocks (tile_block_draw): word offsets, 16-byte entries
    (mode, scroll 1 address, columns - 1, rows - 1, attribute, source address) and the source data:
    for each column a run of rows, a tile word each (modes 0 and 4) or a tile and an attribute word
    (modes 2 and 6)."""
    address_of = {name: a for a, name in labels.items()}
    table = address_of["tile_blocks"]
    word = lambda a: rom[a] << 8 | rom[a + 1]
    long = lambda a: int.from_bytes(rom[a:a + 4], "big")
    found = {}
    count = word(table) // 2
    for block in range(count):
        entry = table + word(table + 2 * block)
        found[table + 2 * block] = (2, [f"\t.short\t0x{word(table + 2 * block):04x}\t| tile block 0x{block:02x} at 0x{entry:06X}"])
        mode, columns, rows, source = word(entry), word(entry + 6) + 1, word(entry + 8) + 1, long(entry + 12)
        found.setdefault(entry, (16, [
            f"\t.short\t0x{mode:04x}\t| tile block 0x{block:02x}: mode",
            f"\t.long\t0x{long(entry + 2):08x}\t| scroll 1 address",
            f"\t.short\t0x{columns - 1:04x},0x{rows - 1:04x},0x{word(entry + 10):04x}\t| columns - 1, rows - 1, attribute",
            f"\t.long\t0x{source:08x}\t| source: {columns} columns of {rows} tiles"]))
        size = 4 if mode in (2, 6) else 2
        for column in range(columns):
            start = source + column * rows * size
            for a in range(start, start + rows * size, 32):
                stop = min(a + 32, start + rows * size)
                text = f"\t| tile block 0x{block:02x} column {column}" if a == start else ""
                found.setdefault(a, (stop - a, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(a, stop, 2)) + text]))
    return found

# routines that copy a block of d3 columns of d4 tiles from a1: bytes per tile
BLOCK_PUTS = {"scroll2_block_put": 2, "scroll2_block_put_group": 2, "scroll2_block_put_flip": 4,
              "scroll2_block_put_attr": 4, "scroll2_block_put_colour": 4, "scroll3_block_put": 2,
              "scroll3_block_put_attr": 4, "scroll3_block_put_group": 2}
# routines that pick the source through a table of word offsets at a1: the routine they go on to
FRAME_PUTS = {"palette_frame_put": "palette_put_16", "palette_frame_put_80": "palette_put_16",
              "scroll2_frame_put_80": "scroll2_block_put_flip"}


def block_source_lines():
    """{address: (length, lines)} for the sources of the block put routines: a block is taken where
    "move.w #N,d3", "move.w #N,d4" and "lea (LABEL,pc),a1" (or "movea.l #ADDRESS,a1") stand in the
    eight instructions before the call; with "move.w (LABEL,pc,d0.w),d0" and
    "lea (LABEL,pc,d0.w),a1", or a call of a FRAME_PUTS routine, LABEL is a table of word offsets
    from itself to the blocks. palette_put_16 sources are 16 colour words."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    order = sorted(ins_at)
    direct, tables = {}, {}                     # address -> (columns, rows, bytes per tile) or None
    for i, a in enumerate(order):
        m = re.match(r"(?:jsr|jmp|bsr\.[sw]|bra\.[sw])\t\(?(\w+)\)?", texts[a])
        if not m or not (m.group(1) in BLOCK_PUTS or m.group(1) in FRAME_PUTS or m.group(1) == "palette_put_16"):
            continue
        routine = m.group(1)
        columns = rows = source = indexed = None
        for b in reversed(order[max(0, i - 8):i]):
            text = texts[b]
            if re.match(r"(jsr|jmp|bsr|bra|rts|b[a-z][a-z]\.)", text):
                break
            m = re.match(r"move\.w\t#0x([0-9a-f]+),d([34])$", text)
            if m and m.group(2) == "3" and columns is None:
                columns = int(m.group(1), 16)
            if m and m.group(2) == "4" and rows is None:
                rows = int(m.group(1), 16)
            m = re.match(r"lea\t\((\w+),pc(,d0\.w)?\),a1$", text)
            if m and source is None and m.group(1) in address_of:
                source, indexed = address_of[m.group(1)], bool(m.group(2))
                if indexed and not any(texts[c] == f"move.w\t({m.group(1)},pc,d0.w),d0" for c in order[max(0, i - 8):i]):
                    source = None
                    break
            m = re.match(r"movea\.l\t#0x([0-9a-f]+),a1$", text)
            if m and source is None:
                source, indexed = int(m.group(1), 16), False
            if b in labels and b != a:
                break
        if source is None:
            continue
        final = FRAME_PUTS.get(routine, routine)
        if final == "palette_put_16":
            block = None
        elif columns is None or rows is None:
            continue
        else:
            block = (columns, rows, BLOCK_PUTS[final])
        (tables if indexed or routine in FRAME_PUTS else direct)[source] = block
    first = {}                                  # table -> where its offsets must stop
    targets = sorted({t + word(t) for t in tables})
    found = {}

    def put(start, block, what):
        if block is None:
            found.setdefault(start, (32, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(start, start + 32, 2))
                                          + f"\t| {what}: 16 colours"]))
            return 32
        columns, rows, size = block
        lines = []
        for column in range(columns):
            a = start + column * rows * size
            text = f"\t| {what}: {columns} columns of {rows} tiles" + (", tile and attribute words" if size == 4 else "") if column == 0 else ""
            lines.append("\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(a, a + rows * size, 2)) + text)
        found.setdefault(start, (columns * rows * size, lines))
        return columns * rows * size

    all_targets = set()
    for table, block in sorted(tables.items()):
        a = table
        entries = []
        while a not in ins_at and (a == table or a not in labels) and a not in all_targets:
            target = table + word(a)
            if not table < target < SIZE or word(a) % 2 or any(table < t <= a for t in all_targets | {table + word(e) for e in entries}):
                break
            entries.append(a)
            if a + 2 > min(table + word(e) for e in entries) - 2 + 2 and a + 2 >= min(table + word(e) for e in entries):
                break
            a += 2
        for number, e in enumerate(entries):
            target = table + word(e)
            all_targets.add(target)
            found[e] = (2, [f"\t.short\t0x{word(e):04x}\t| offset 0x{2 * number:02x}: 0x{target:06X}"])
            put(target, block, "palette" if block is None else "block")
    for source, block in direct.items():
        put(source, block, "palette" if block is None else "block")
    return found

# tables of rows of words: name -> (rows, words per row, what a row is)
ROW_TABLES = {"damage_scale_table": (64, 32, "damage")}


def row_table_lines():
    """{address: (length, lines)} for ROW_TABLES: one row per two lines, 16 words each."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    found = {}
    for name, (rows, width, what) in ROW_TABLES.items():
        for row in range(rows):
            start = address_of[name] + row * width * 2
            for a in range(start, start + width * 2, 32):
                stop = min(a + 32, start + width * 2)
                text = f"\t| {what} 0x{row:02x}" if a == start else ""
                found[a] = (stop - a, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(a, stop, 2)) + text])
    return found

def ending_text_lines():
    """{address: (length, lines)} for ending_text_rows (ending_text_row_put): a line per row, the
    attribute word and the tile words up to the 0, with the text when every tile is ASCII."""
    word = lambda a: rom[a] << 8 | rom[a + 1]
    a = {name: b for b, name in labels.items()}["ending_text_rows"]
    found = {}
    while not word(a) & 0x8000:
        end = a + 2
        while word(end):
            end += 2
        tiles = [word(b) for b in range(a + 2, end, 2)]
        text = "".join(map(chr, tiles)) if all(0x20 <= t < 0x7f for t in tiles) else ""
        note = f"\t| attribute 0x{word(a):04x}, {len(tiles)} tiles" + (f': "{text}"' if text.strip() else "")
        found[a] = (end + 2 - a, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(a, end + 2, 2)) + note])
        a = end + 2
    found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| end of the rows"])
    return found

def attack_table_lines():
    """{address: (length, lines)} for the first 0x60 bytes of the tables stored in obj_attack_table,
    as obj_difficulty_hp_load, obj_difficulty_skip and player_difficulty_load read them: 32 HP words
    by obj_difficulty and 32 obj_damage_level bytes; the damage bytes that hit_damage_apply reads
    follow (the loaders add 0x60 and the difficulty to the stored address). They stay plain bytes:
    nothing in the table says where they end."""
    word = lambda a: rom[a] << 8 | rom[a + 1]
    found = {}
    for table in attack_tables:
        if any(b in labels or b in ins_at for b in range(table + 1, table + 0x60)) or table in ins_at:
            continue
        for a in range(table, table + 0x40, 16):
            text = "\t| attack data table: HP by obj_difficulty (obj_difficulty_hp_load)" if a == table else ""
            found[a] = (16, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(a, a + 16, 2)) + text])
        for a in range(table + 0x40, table + 0x60, 16):
            text = "\t| obj_damage_level by obj_difficulty" if a == table + 0x40 else ""
            found[a] = (16, ["\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[a:a + 16]) + text])
    return found

def message_lines():
    """{address: (length, lines)} for message_char_table (0x70 word offsets by character code - 0x10,
    then per character a word 0 (message_char_wide, 4 tile words follow) or 2 (message_char_narrow,
    2 tile words)) and message_strings (word offsets, then per string a scroll 1 offset word, an
    attribute word and the character bytes up to a 0; 0x5c starts a new position at the next even
    address, message_print)."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    shown = lambda c: chr(c) if 0x20 <= c < 0x7f and c != 0x5c else "."
    found = {}
    table = address_of["message_char_table"]
    for number in range(0x70):
        a = table + 2 * number
        entry = table + word(a)
        found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| character 0x{number + 0x10:02x} '{shown(number + 0x10)}' at 0x{entry:06X}"])
        if word(entry) not in (0, 2):
            sys.exit(f"message_char_table: entry at 0x{entry:x} is neither wide nor narrow")
        size = 10 if word(entry) == 0 else 6
        found.setdefault(entry, (size, ["\t.short\t" + ",".join(f"0x{word(b):04x}" for b in range(entry, entry + size, 2))
                                        + ("\t| wide: 2 x 2 tiles" if size == 10 else "\t| narrow: 2 tiles")]))
    table = address_of["message_strings"]
    for number in range(word(table) // 2):
        a = table + 2 * number
        start = table + word(a)
        found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| message 0x{number:02x} at 0x{start:06X}"])
        while start not in found:
            end = start + 4
            while rom[end] not in (0, 0x5c):
                end += 1
            text = "".join(shown(c) for c in rom[start + 4:end])
            lines = [f"\t.short\t0x{word(start):04x},0x{word(start + 2):04x}\t| scroll 1 offset, attribute",
                     "\t.byte\t" + ",".join(f"0x{c:02x}" for c in rom[start + 4:end + 1]) + f'\t| "{text}"']
            more = rom[end] == 0x5c
            end += 1
            if more and end & 1:
                lines.append(f"\t.byte\t0x{rom[end]:02x}\t| to the even address")
                end += 1
            found[start] = (end - start, lines)
            if not more:
                break
            start = end
    return found

def input_rec_lines():
    """{address: (length, lines)} for the ROM recordings of input_rec_select_data: the two offset
    words before each header (input_rec_init), the 0x20-byte header (input_rec_restore) and the P1
    and P2 data, pairs of a frame count and an input byte up to a count of 0 (input_rec_play_one)."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    b = lambda a, n: ",".join(f"0x{x:02x}" for x in rom[a:a + n])
    found = {}
    table = address_of["input_rec_select_data"]
    for number in range(3):
        header = int.from_bytes(rom[table + 4 * number:table + 4 * number + 4], "big")
        found[header - 4] = (4, [f"\t.short\t0x{word(header - 4):04x},0x{word(header - 2):04x}"
                                 f"\t| recording {number}: offsets of the P1 and P2 data from here"])
        found[header] = (0x20, [
            f"\t.byte\t{b(header, 4)}\t| header: byte 0 nonzero = recording present (input_rec_select)",
            f"\t.short\t0x{word(header + 4):04x},0x{word(header + 6):04x}\t| ram_vblank_count, ram_frame_count",
            f"\t.byte\t{b(header + 8, 2)}\t| ram_rng_feedback",
            f"\t.short\t0x{word(header + 10):04x}\t| ram_rng",
            f"\t.byte\t{b(header + 12, 4)}\t| ram_players_joined, ram_stage, ram_stage_area",
            f"\t.long\t0x{int.from_bytes(rom[header + 16:header + 20], 'big'):08x},0x{int.from_bytes(rom[header + 20:header + 24], 'big'):08x}"
            "\t| P1 and P2 data of a RAM recording (input_rec_start)",
            f"\t.short\t0x{word(header + 24):04x},0x{word(header + 26):04x}\t| ram_difficulty, ram_difficulty_rate",
            f"\t.byte\t{b(header + 28, 4)}\t| ram_stage_seq_flag"])
        for player, offset in (("P1", word(header - 4)), ("P2", word(header - 2))):
            a = header - 4 + offset
            first = True
            while True:
                end = a
                while end < a + 16 and rom[end]:
                    end += 2
                done = end < a + 16
                if done:
                    end += 2
                found[a] = (end - a, [f"\t.byte\t{b(a, end - a)}" + (f"\t| recording {number} {player}: frame count, input" if first else "")])
                first = False
                a = end
                if done:
                    break
    return found

def hold_table_lines():
    """{address: (length, lines)} for the blocks of grip_table_set_data, grip_table_set_player_data
    and weapon_hold_table_set_data: word offsets by class (as many as the smallest offset allows),
    lists of longs by type or character and the hold tables they point to (grip_follow and
    weapon_follow_holder: 4 bytes per grip state). A list runs to the next block or list; a hold
    table runs to the next block, list, hold table, label or instruction and is written when that
    length is a multiple of 4."""
    address_of = {name: a for a, name in labels.items()}
    word = lambda a: rom[a] << 8 | rom[a + 1]
    long = lambda a: int.from_bytes(rom[a:a + 4], "big")
    blocks = {long(address_of[name] + 4 * i) for name, count in (("grip_table_set_data", 3), ("grip_table_set_player_data", 3),
                                                                 ("weapon_hold_table_set_data", 5)) for i in range(count)}
    weapon = {long(address_of["weapon_hold_table_set_data"] + 4 * i) for i in range(5)}
    found = {}
    lists = set()

    def offsets(block, what):
        count = word(block) // 2
        if not count or any(word(block + 2 * i) < 2 * count for i in range(count)):
            sys.exit(f"hold tables: offsets of the block at 0x{block:x}")
        found[block] = (2 * count, ["\t.short\t" + ",".join(f"0x{word(block + 2 * i):04x}" for i in range(count))
                                    + f"\t| offsets of the lists by {what}"])
        return {block + word(block + 2 * i) for i in range(count)}

    for block in sorted(blocks):
        if block in weapon:     # weapon_hold_table_set: by the holder's class, then by its type, longs by its variant
            for inner in sorted(offsets(block, "class of the holder")):
                if inner not in found:
                    lists |= offsets(inner, "type of the holder")
                    blocks.add(inner)
        else:
            lists |= offsets(block, "class")
    tables = set()
    list_end = {}
    for start in sorted(lists):
        a = start
        while a == start or not (a in lists or a in blocks or a in tables or a in labels or a in ins_at):
            if long(a) & 1 or not 0x400 <= long(a) < SIZE:
                break
            tables.add(long(a))
            a += 4
        list_end[start] = a
    for start, end in list_end.items():
        for a in range(start, end, 4):
            found[a] = (4, [f"\t.long\t0x{long(a):08x}\t| hold table" + (" list by type" if a == start else "")])
    for start in sorted(tables):
        end = start + 1
        while not (end in tables or end in lists or end in blocks or end in labels or end in ins_at):
            end += 1
        if (end - start) % 4 or start in ins_at:
            continue
        for a in range(start, end, 16):
            stop = min(a + 16, end)
            text = f"\t| hold table 0x{start:06X}: x offset, y offset, facing flip, obj_grip_entry per grip state" if a == start else ""
            found[a] = (stop - a, ["\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[a:stop]) + text])
    return found


def declared_table_lines(file="data_tables.txt"):
    """{address: (length, lines)} for the tables of tools/data_tables.txt, and for the runs of
    tools/unresolved_data.txt that carry a format ("ADDRESS LENGTH COUNT FORMAT  # ..."): those have no
    proven reader and are written by their form, marked "unresolved". A line of data_tables.txt is
    "ADDRESS COUNT FORMAT  # what it is and what proves it": COUNT records, each the fields of FORMAT
    (b, w or l with an optional repeat count, such as "w16" for a palette or "lw2b4"). A record is
    written as one line per run of fields of the same size, the record number in the comment."""
    found = {}
    directive = {"b": (".byte", 1), "w": (".short", 2), "l": (".long", 4)}
    for line in open(os.path.join(ROOT, "tools", file)):
        spec, _, what = line.partition("#")
        if not spec.strip():
            continue
        length = None
        if file == "unresolved_data.txt":
            if len(spec.split()) != 4:
                continue
            address, length, count, layout = spec.split()
        else:
            address, count, layout = spec.split()
        a = int(address, 16)
        fields = []
        for kind, repeat in re.findall(r"([bwl])(\d*)", layout):
            if fields and fields[-1][0] == kind:
                fields[-1] = (kind, fields[-1][1] + int(repeat or 1))
            else:
                fields.append((kind, int(repeat or 1)))
        label = what.strip().split(":")[0]
        if length is not None:
            label = "unresolved, written by its form: " + label
            size = sum(directive[kind][1] * repeat for kind, repeat in fields)
            if size * int(count) != int(length):
                sys.exit(f"unresolved_data.txt: {address} format does not fill the length")
        for record in range(int(count)):
            lines = []
            start = a
            for kind, repeat in fields:
                name, size = directive[kind]
                values = []
                for _ in range(repeat):
                    value = int.from_bytes(rom[a:a + size], "big")
                    # a long shows a label only when the label has a name of its own: a number can
                    # equal the address of a loc_ or dat_ label by accident
                    values.append(labels[value] if kind == "l" and value >= 0x400
                                  and not labels.get(value, "loc_").startswith(("loc_", "dat_"))
                                  else f"0x{value:0{2 * size}x}")
                    a += size
                lines.append(f"\t{name}\t" + ",".join(values))
            lines[0] += f"\t| {label}" + (f" 0x{record:02x}" if int(count) > 1 else "")
            found[start] = (a - start, lines)
    return found

def exc_text_lines():
    """{address: (length, lines)} for exc_text_strings (exc_text_print): word offsets, then per text
    position a column, row and attribute byte and the characters up to a 0 or a 0x5c."""
    word = lambda a: rom[a] << 8 | rom[a + 1]
    table = {name: a for a, name in labels.items()}["exc_text_strings"]
    found = {}
    starts = {table + word(table + 2 * number) for number in range(word(table) // 2)}
    for number in range(word(table) // 2):
        a = table + 2 * number
        start = table + word(a)
        found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| text 0x{number:02x} at 0x{start:06X}"])
        while start not in found:
            end = start + 3
            while rom[end] not in (0, 0x5c) and end not in starts:
                end += 1
            text = "".join(chr(c) if 0x20 <= c < 0x7f else "." for c in rom[start + 3:end])
            if end in starts:       # no end byte: exc_text_print reads on into the next text
                found[start] = (end - start, [
                    "\t.byte\t" + ",".join(f"0x{c:02x}" for c in rom[start:start + 3]) + "\t| column, row, attribute",
                    "\t.byte\t" + ",".join(f"0x{c:02x}" for c in rom[start + 3:end]) + f'\t| "{text}", no end byte: runs on into the next text'])
                break
            found[start] = (end + 1 - start, [
                "\t.byte\t" + ",".join(f"0x{c:02x}" for c in rom[start:start + 3]) + "\t| column, row, attribute",
                "\t.byte\t" + ",".join(f"0x{c:02x}" for c in rom[start + 3:end + 1]) + f'\t| "{text}"'])
            if rom[end] == 0:
                break
            start = end + 1
    return found


# tables that are words throughout although an instruction also takes an address inside them:
# target_bar_name_ptr_data is word offsets by class and type, then the words bar_name_tiles_put copies
WORD_TABLES = ("target_bar_name_ptr_data",)


def pointer_read_sizes(start, reg):
    """Sizes ("b", "w", "l") of the reads through address register reg in the instructions after
    start, or {"other"} when the use of the table cannot be told: the register is copied, stored or
    still live at a call, or twelve instructions pass. The scan follows the fall-through path only
    and ends at an rts, jmp or bra or where the register is loaded again."""
    order_index = pointer_read_sizes.index
    sizes = set()
    i = order_index[start] + 1
    for a in pointer_read_sizes.order[i:i + 12]:
        text = texts[a]
        mnemonic, _, operands = text.partition("\t")
        inside = re.findall(r"\([^()]*\)\+?|-\([^()]*\)", operands)
        outside = re.sub(r"-?\([^()]*\)\+?", "", operands)
        if re.search(rf"\b{reg}\b", outside):
            if mnemonic in ("lea", "movea.l", "movea.w") and operands.endswith("," + reg):
                if not any(re.search(rf"\b{reg}\b", group) for group in inside):
                    return sizes or {"other"}           # loaded again
            elif not (mnemonic in ("adda.w", "adda.l", "addq.l", "addq.w", "subq.l", "suba.l") and operands.endswith("," + reg)):
                return {"other"}
        elif any(re.search(rf"\b{reg}\b", group) for group in inside):
            m = re.fullmatch(r"\w+\.([bwl])", mnemonic)
            if mnemonic in ("lea", "pea") or not m:
                return {"other"}
            sizes.add(m.group(1))
        if re.match(r"(jsr|bsr)", mnemonic):
            return {"other"}
        if re.match(r"(rts|rte|jmp|bra)", mnemonic):
            return sizes or {"other"}
    return {"other"}


def word_table_lines():
    """{address: (length, line)} for tables that every read uses with one size: "OP.w (TABLE,pc,dN.w)"
    or reads through the register of "lea (TABLE,pc),aN" (pointer_read_sizes). Word tables are written
    as .short lines, 8 words each, from the label to the next label or instruction when that length
    is even; byte tables as .byte lines marked "bytes"."""
    address_of = {name: a for a, name in labels.items()}
    pointer_read_sizes.order = sorted(ins_at)
    pointer_read_sizes.index = {a: i for i, a in enumerate(pointer_read_sizes.order)}
    sizes = {}
    for a in ins_at:
        m = re.match(r"(\w+)\.([bwl])\t.*\((\w+),pc,d[0-7]\.w\)", texts[a])
        if m and m.group(3) in address_of:
            sizes.setdefault(address_of[m.group(3)], set()).add(m.group(2))
        m = re.match(r"(lea|pea|jmp|jsr)\t\((\w+),pc", texts[a])
        if m and m.group(2) in address_of:
            m2 = re.fullmatch(r"lea\t\((\w+),pc\),(a[0-6])", texts[a])
            sizes.setdefault(address_of[m.group(2)], set()).update(
                pointer_read_sizes(a, m2.group(2)) if m2 else {"other"})
        m = re.fullmatch(r"(?:lea\t\((\w+)\)\.l|movea\.l\t#(\w+)),(a[0-6])", texts[a])
        if m and (m.group(1) or m.group(2)) in address_of:
            sizes.setdefault(address_of[m.group(1) or m.group(2)], set()).update(pointer_read_sizes(a, m.group(3)))
    found = {}
    for name in WORD_TABLES:
        sizes[address_of[name]] = {"w"}
    for table, used in sizes.items():
        if used not in ({"w"}, {"b"}) or table in ins_at or jump_tables.get(table):
            continue
        end = table + 1
        while end < SIZE and end not in labels and end not in ins_at and end - table < 0x1000:
            end += 1
        if end - table >= 0x1000 or (used == {"w"} and (end - table) % 2):
            continue
        for a in range(table, end, 16):
            stop = min(a + 16, end)
            if used == {"w"}:
                found[a] = (stop - a, "\t.short\t" + ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, stop, 2))
                            + ("\t| words" if a == table else ""))
            else:
                found[a] = (stop - a, "\t.byte\t" + ",".join(f"0x{b:02x}" for b in rom[a:stop])
                            + ("\t| bytes" if a == table else ""))
    return found


def shape_step_lines():
    """{address: (length, line)} for the x and y step words of the shapes (the long of each
    obj_shape_table entry): the obj_draw_fmt routines add one pair before the first tile and one after
    each tile. A list is written from its address to the next list, or for its tile count plus one
    pairs when it is the last of its group."""
    starts = {}
    for shape in range(SHAPE_COUNT):
        entry = SHAPE_TABLE + 8 * shape
        starts.setdefault(int.from_bytes(rom[entry + 4:entry + 8], "big"), []).append(shape)
    order = sorted(starts)
    found = {}
    for i, start in enumerate(order):
        count = max(rom[SHAPE_TABLE + 8 * n] << 8 | rom[SHAPE_TABLE + 8 * n + 1] for n in starts[start])
        end = start + 4 * (count + 1)
        if i + 1 < len(order) and order[i + 1] < end:
            end = order[i + 1]
        if (end - start) % 4:
            continue
        names = ", ".join(f"0x{n:02x}" for n in starts[start])
        for a in range(start, end, 16):
            stop = min(a + 16, end)
            text = f"\t| steps of shape {names}: x, y pairs" if a == start else ""
            found[a] = (stop - a, "\t.short\t" + ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}"
                                                         for b in range(a, stop, 2)) + text)
    return found


def comment_anim_scripts():
    address_of = {name: a for a, name in labels.items()}
    for a, ins in ins_at.items():
        m = re.fullmatch(r"movea\.l\t#0x([0-9a-f]+),a1", texts[a])
        named = re.fullmatch(r"lea\t\((\w+)(?:,pc\)|\)\.[wl]),a1", texts[a])
        nxt = ins_at.get(a + ins.length)
        if not (m or named) or nxt is None or nxt.flow not in ("call", "jump") or not set(nxt.targets) & ANIM_STARTS:
            continue
        if labels.get(nxt.targets[0]) != "obj_anim_start":
            continue
        if named and named.group(1) not in address_of:
            continue
        script = int(m.group(1), 16) if m else address_of[named.group(1)]
        summary = anim_script_summary(script)
        if summary:
            texts[a] += f"\t| {summary}"
            ANIM_SCRIPTS.add(script)


def anim_pointer_tables():
    """{address: summary} for the longs of the tables read by "movea.l (TABLE,pc,d0.w),a1" right before
    obj_anim_start: entries from the table label up to the next label, as long as each one is the
    address of a well-formed script."""
    address_of = {name: a for a, name in labels.items()}
    found = {}
    for a, ins in ins_at.items():
        m = re.fullmatch(r"movea\.l\t\((\w+),pc,d0\.w\),a1", texts[a])
        nxt = ins_at.get(a + ins.length)
        if not m or nxt is None or not nxt.targets or labels.get(nxt.targets[0]) != "obj_anim_start":
            continue
        entry = address_of[m.group(1)]
        while entry + 4 <= SIZE and not any(b in labels or b in ins_at for b in range(entry + 1, entry + 4)):
            summary = anim_script_summary(int.from_bytes(rom[entry:entry + 4], "big"))
            if summary is None:
                break
            found[entry] = summary
            entry += 4
            if entry in labels or entry in ins_at:
                break
    return found


def anim_offset_tables():
    """{address: summary} for the words of the tables obj_anim_start_n reads: a1 loaded by
    "lea (TABLE,pc),a1" or "movea.l #TABLE,a1" in the four instructions before the jmp or jsr. An entry is
    a word offset from the table to a script. The table ends at the first script it points to, at the next
    label, or at the first word that is not the offset of a well-formed script."""
    address_of = {name: a for a, name in labels.items()}
    order = sorted(ins_at)
    index = {a: i for i, a in enumerate(order)}
    found = {}
    for a, ins in ins_at.items():
        if ins.flow not in ("call", "jump") or not ins.targets or labels.get(ins.targets[0]) != "obj_anim_start_n":
            continue
        table = None
        for b in reversed(order[max(0, index[a] - 4):index[a]]):
            m = re.fullmatch(r"lea\t\((\w+),pc\),a1|movea\.l\t#0x([0-9a-f]+),a1(\t.*)?", texts[b])
            if m:
                table = address_of[m.group(1)] if m.group(1) else int(m.group(2), 16)
                break
        if table is None or table in ins_at:
            continue
        entry, end = table, SIZE
        while entry + 2 <= end and entry + 1 not in labels and (entry == table or entry not in labels):
            offset = int.from_bytes(rom[entry:entry + 2], "big")
            summary = anim_script_summary(table + offset) if offset and not offset & 1 else None
            if summary is None:
                break
            found[entry] = (entry - table) // 2, summary
            ANIM_SCRIPTS.add(table + offset)
            end = min(end, table + offset)
            entry += 2
    return found


ANIM_SCRIPTS = set()           # addresses of the scripts the three passes below find
comment_anim_scripts()
anim_pointers = anim_pointer_tables()
anim_offsets = anim_offset_tables()


def test_pattern_catalog():
    """test_pattern_table_load_data lists the animation tables of every object kind for the OBJ
    PATTERN TEST: word offsets by class (a 0 ends them), word offsets by type (a 0 ends them), then
    8-byte records by variant, a long to the table of script offsets (tp_scripts) and a long to the
    box table; a 0 long ends the records (test_pattern_table_load). A script table is word offsets
    from the table to the scripts up to a 0 word (test_pattern_start). Returns the lines of the
    catalogue and of the end words as {address: (length, lines)} and the box tables; the script
    entries go to anim_offsets and ANIM_SCRIPTS."""
    word = lambda a: rom[a] << 8 | rom[a + 1]
    long = lambda a: int.from_bytes(rom[a:a + 4], "big")
    top = {name: a for a, name in labels.items()}["test_pattern_table_load_data"]
    found, boxes, script_tables = {}, set(), set()

    def offsets(table, what):
        a = table
        while word(a):
            number = (a - table) if what == "class" else (a - table) // 2    # obj_class counts in twos
            found[a] = (2, [f"\t.short\t0x{word(a):04x}\t| {what} 0x{number:02x} at 0x{table + word(a):06X}"])
            yield (a - table) // 2, table + word(a)
            a += 2
        found[a] = (2, ["\t.short\t0x0000\t| end"])

    for class_number, types in list(offsets(top, "class")):
        for type_number, records in list(offsets(types, "type")):
            a = records
            while long(a):
                found[a] = (8, [f"\t.long\t0x{long(a):08x},0x{long(a + 4):08x}\t| class 0x{2 * class_number:02x} type 0x{type_number:02x} "
                                f"variant 0x{(a - records) // 8:02x}: script offsets, box table"])
                script_tables.add(long(a))
                boxes.add(long(a + 4))
                a += 8
            found.setdefault(a, (4, ["\t.long\t0x00000000\t| end"]))
    for table in sorted(script_tables):
        a = table
        while word(a):
            script = table + s16(word(a))
            summary = anim_script_summary(script)
            if summary is None:
                found.setdefault(a, (2, [f"\t.short\t0x{word(a):04x}\t| entry {(a - table) // 2}: 0x{script:06X}"]))
            else:
                anim_offsets.setdefault(a, ((a - table) // 2, summary))
                ANIM_SCRIPTS.add(script)
            a += 2
        if a not in anim_offsets:
            found.setdefault(a, (2, ["\t.short\t0x0000\t| end of the script offsets"]))
    return found, boxes


catalog_lines, catalog_boxes = test_pattern_catalog()
ANIM_SCRIPTS.update(int.from_bytes(rom[a:a + 4], "big") for a in anim_pointers)
anim_entries = anim_script_entries(ANIM_SCRIPTS)
anim_frames = anim_frame_lines(anim_entries)


def strict_script(script):
    """A script that no instruction or table points to is accepted when it is well formed, does not go
    back before its own start, and every frame it names has a format byte and shape that exist."""
    if anim_script_summary(script) is None or script in labels or script in ins_at:
        return False
    entry = script
    while not rom[entry + 2] & 0x80:
        frame = entry + int.from_bytes(rom[entry:entry + 2], "big", signed=True)
        if rom[frame] not in (0x00, 0x04, 0x08, 0x0c, 0x10, 0x14, 0x18) or rom[frame + 2] >= SHAPE_COUNT:
            return False
        if any(b in labels or b in ins_at for b in range(entry + 1, entry + 4)):
            return False
        entry += 4
    return entry + int.from_bytes(rom[entry:entry + 2], "big", signed=True) >= script


# scripts that start right where a known script or frame ends are taken too, until nothing new is found
ANIM_FOLLOWERS = 0
while True:
    ends = {a + 4 for a in anim_entries if rom[a + 2] & 0x80} | {a + n for a, (n, _) in anim_frames.items()}
    new = {a for a in ends if a not in anim_entries and a not in anim_frames and a + 8 < SIZE and strict_script(a)}
    if not new:
        break
    ANIM_FOLLOWERS += len(new)
    ANIM_SCRIPTS.update(new)
    anim_entries = anim_script_entries(ANIM_SCRIPTS)
    anim_frames = anim_frame_lines(anim_entries)
attack_tables = field_tables("obj_attack_table")
box_tables = field_tables("obj_box_table")
box_tables |= catalog_boxes
# player_tables_set reads player_tables_set_data as pairs of longs by obj_variant * 8: the attack data
# table and (through a0) the box table of the character
_pairs = {name: a for a, name in labels.items()}["player_tables_set_data"]
for _i in range(3):
    attack_tables.add(int.from_bytes(rom[_pairs + 8 * _i:_pairs + 8 * _i + 4], "big"))
    box_tables.add(int.from_bytes(rom[_pairs + 8 * _i + 4:_pairs + 8 * _i + 8], "big"))
for _a in attack_tables:
    labels.setdefault(_a, f"attack_{_a:06X}")
for _a in box_tables:
    labels.setdefault(_a, f"boxes_{_a:06X}")
box_lines = box_table_lines()
move_lines = move_table_lines()
palettes = palette_lines()
data_pointers = data_pointer_tables()
text_lines = text_string_lines()
typed_lines = typed_string_lines()
for _a, _v in typed_string_lines("tile_lists", 0, "tile list").items():
    typed_lines.setdefault(_a, _v)
attract_lines = attract_screen_lines()
spawn_lines = area_spawn_lines()
shape_steps = shape_step_lines()
scroll_spawns = scroll_spawn_lines()
tile_block_data = tile_block_lines()
for _a, _v in block_source_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in row_table_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in ending_text_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in attack_table_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in message_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in input_rec_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in hold_table_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in declared_table_lines().items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in declared_table_lines("unresolved_data.txt").items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in catalog_lines.items():
    tile_block_data.setdefault(_a, _v)
for _a, _v in exc_text_lines().items():
    tile_block_data.setdefault(_a, _v)
word_tables = word_table_lines()


def label_data_immediates():
    """Labels for the animation scripts, box tables and move tables that instructions load as an
    immediate, when the address starts one of the structured lines; the immediate then shows the label."""
    kinds = ((r"movea\.l\t#0x([0-9a-f]+),a1(\t.*)?", anim_entries, "anim"),
             (r"move\.l\t#0x([0-9a-f]+),\(obj_box_table,a[0-6]\)", box_lines, "boxes"),
             (r"move\.l\t#0x([0-9a-f]+),\(obj_attack_table,a[0-6]\)", attack_tables, "attack"),
             (r"move\.l\t#0x([0-9a-f]+),\((?:obj_move_table|0x32),a[0-6]\)", move_lines, "moves"))
    for a in ins_at:
        for pattern, lines, prefix in kinds:
            m = re.fullmatch(pattern, texts[a])
            if not m or int(m.group(1), 16) not in lines:
                continue
            x = int(m.group(1), 16)
            if prefix == "anim" and x not in ANIM_SCRIPTS:
                continue
            labels.setdefault(x, f"{prefix}_{x:06X}")
            texts[a] = texts[a].replace(f"#0x{x:x},", f"#{labels[x]},", 1)
        m = re.fullmatch(r"movea\.l\t#0x([0-9a-f]+),a[0-6]", texts[a])
        m = m or re.fullmatch(r"move\.l\t#0x([0-9a-f]+),\(0x70,a6\)", texts[a])
        if m and int(m.group(1), 16) in named_by_file and int(m.group(1), 16) not in ins_at:  # a table named in names.txt
            texts[a] = texts[a].replace(f"#0x{m.group(1)},", f"#{labels[int(m.group(1), 16)]},", 1)


label_data_immediates()
for _a in unreferenced:        # every listed start gets a label, so that the "no reference" mark shows
    if _a in ins_at:
        labels.setdefault(_a, f"loc_{_a:06X}")
for a, x in task_sites.items():
    if x in labels:
        texts[a] = texts[a].replace(f"#0x{x:x},a0", f"#{labels[x]},a0")
# labels may have been created after some text resolution; second pass is not
# needed because want_label only adds names, never changes existing text.

fallback = set()
fb_path = os.path.join(ROOT, "build", "fallback.txt")


# data runs with no proven layout: address -> length
unresolved = {int(line.split()[0], 16): int(line.split()[1])
              for line in open(os.path.join(ROOT, "tools", "unresolved_data.txt")) if line.split("#")[0].strip()}


def label_line(a):
    """A label; a name that does not carry its address gets it as a comment, so that the address
    of any routine or table can be found in the source (and dat_/loc_ addresses in old notes)."""
    name = labels[a]
    line = f"{name}:" if name.endswith(f"_{a:06X}") else f"{name}:\t| 0x{a:06X}"
    return line + ("\t| no reference" if a in unreferenced else "")


def local_label_names():
    """{loc_/dat_ label: name} for the labels that have no name of their own. The name is the last named
    label before it plus what the code shows about the place:
      _loop    a branch from a higher address of the same routine goes there
      _ret     the instruction there is rts or rte (and no branch comes back to it)
      _sub     a bsr or jsr goes there
      _skip    only branches from lower addresses of the same routine go there
      _entry   only other routines branch there
      _part    no instruction refers to it (reached by falling through, or through a table)
      _data    not an instruction
    A block of tools/unreferenced_code.txt is "unused_" plus the same ("unused_after_LABEL" when nothing
    refers to it); "unused_TARGET_NN" when it is
    "move.w #0xNN,d0" and a branch to TARGET, the form of the sound and command wrappers.
    Several of a kind in a routine are numbered in address order. A line of tools/local_names.txt gives a
    label a suffix that says what the code there does, in place of the role."""
    named = sorted(a for a, n in labels.items() if not n.startswith(("loc_", "dat_")))
    taken = set(labels.values()) | set(hardware.values())
    sources = {}
    for a, ins in ins_at.items():
        for t in ins.targets:
            sources.setdefault(t, []).append((a, ins.flow))
    groups = {}
    for a in sorted(labels):
        if not labels[a].startswith(("loc_", "dat_")):
            continue
        i = bisect.bisect_right(named, a) - 1
        start = named[i] if i >= 0 else None
        end = named[i + 1] if i + 1 < len(named) else SIZE
        base = labels[start] if start is not None else "start"
        ins = ins_at.get(a)
        refs = sources.get(a, [])
        inside = [x for x, flow in refs if start is not None and start <= x < end]
        if ins is None:
            kind = "data"
        else:
            text = texts.get(a, "")
            follow = ins_at.get(a + ins.length)
            wrapper = re.fullmatch(r"move\.w\t#0x([0-9a-f]+),d0", text)
            if a in unreferenced and wrapper and follow and follow.flow == "jump" and len(follow.targets) == 1 \
                    and not labels.get(follow.targets[0], "loc_").startswith("loc_"):
                groups.setdefault(("unused_" + labels[follow.targets[0]], "%02x" % int(wrapper.group(1), 16)), []).append(a)
                continue
            if any(x > a for x in inside):
                kind = "loop"
            elif text.split("\t")[0] in ("rts", "rte"):
                kind = "ret"
            elif any(flow == "call" for x, flow in refs):
                kind = "sub"
            elif inside:
                kind = "skip"
            elif refs:
                kind = "entry"
            else:
                kind = "part"
        if a in unreferenced:
            base, kind = ("unused_after_" + base, "") if kind == "part" else ("unused_" + base, kind)
        groups.setdefault((base, kind), []).append(a)
    # tools/local_names.txt: "ADDRESS SUFFIX  # evidence" replaces the role by what the code at the place does
    given = {}
    path = os.path.join(ROOT, "tools", "local_names.txt")
    if os.path.exists(path):
        for line in open(path):
            spec = line.split("#")[0].split()
            if len(spec) == 2:
                if not re.fullmatch(r"[a-z][a-z0-9_]*", spec[1]):
                    sys.exit(f"local_names.txt: bad suffix {spec[1]}")
                given[int(spec[0], 16)] = spec[1]
    regrouped = {}
    for (base, kind), addrs in groups.items():
        for a in addrs:
            if a in given and labels[a].startswith("loc_"):
                regrouped.setdefault((base, given.pop(a)), []).append(a)
            else:
                regrouped.setdefault((base, kind), []).append(a)
    if given:
        sys.exit(f"local_names.txt: no unnamed code label at {', '.join('0x%06x' % a for a in sorted(given)[:5])}")
    groups = regrouped
    names = {}
    for (base, kind), addrs in groups.items():
        for n, a in enumerate(addrs, 1):
            name = (f"{base}_{kind}" if kind else base) + ("" if len(addrs) == 1 else f"_{n}")
            while name in taken:
                name += "_x"
            taken.add(name)
            names[labels[a]] = name
    return names


def local_names(source):
    """The source with the loc_ and dat_ labels replaced by the names of local_label_names; a label line
    keeps the address as a comment."""
    names = local_label_names()
    lines = []
    for line in source.split("\n"):
        m = re.match(r"((?:loc|dat)_([0-9A-F]{6})):(.*)", line)
        if m and m.group(1) in names:
            line = f"{names[m.group(1)]}:\t| 0x{m.group(2)}{m.group(3)}"
        lines.append(re.sub(r"\b(?:loc|dat)_[0-9A-F]{6}\b", lambda x: names.get(x.group(0), x.group(0)), line))
    return "\n".join(lines)


def low_word_note(text):
    """Comment for "(-0xNNNN,a6)": when the 16-bit displacement is the low word of the address of a named
    work RAM variable, say so. a6 holds an object or work area there, so the instruction addresses memory
    below it and not that variable (which code elsewhere reaches from a5)."""
    m = re.search(r"\(-0x([0-9a-f]{4}),a6\)", text)
    if not m:
        return ""
    address = 0xff0000 + 0x10000 - int(m.group(1), 16)
    if address not in ram:
        return ""
    return f"\t| the displacement 0x{address & 0xffff:04x} is the low word of {ram[address]} (0x{address:x}); with a6 as base this is a6 - 0x{m.group(1)}"


def emit(check):
    out = ["| Final Fight (World, MAME set ffight) 68000 program", "| generated by tools/gen.py", ""]
    out += [f"\t.equ\t{name},0x{addr:x}" for addr, name in sorted(hardware.items())]
    out.append(f"\t.equ\tRAM_A5_BASE,0x{RAM_A5_BASE:x}")
    out += [f"\t.equ\t{name},0x{offset:x}" for offset, name in dict.fromkeys(object_field_equs)]
    out += ["", "\t.text", ""]
    out.append("| ---- 68000 exception vector table")
    for i in range(256):
        v = vectors[i]
        lab = labels.get(v) if (i >= 1 and v in ins_at) else None
        out.append(f"\t.long\t{lab if lab else f'0x{v:08x}'}\t| vector {i}")
    a = 0x400
    pending = []

    def flush():
        mark = ""
        if pending and not (len(pending) >= 64 and len(set(pending)) == 1):
            # a plain run must be listed in tools/unresolved_data.txt with its length
            if unresolved.get(a - len(pending)) != len(pending):
                sys.exit(f"plain data at 0x{a - len(pending):06X} ({len(pending)} bytes) is neither structured nor "
                         "listed in tools/unresolved_data.txt")
            mark = "\t| unresolved (tools/unresolved_data.txt)"
        while pending:
            run = 1
            while run < len(pending) and pending[run] == pending[0]:
                run += 1
            if run >= 64:       # a long run of one value (the unused ROM space is 0xff)
                out.append(f"\t.fill\t{run},1,0x{pending[0]:02x}\t| {run} bytes of 0x{pending[0]:02x}")
                del pending[:run]
                continue
            chunk = pending[:16]
            for i in range(1, len(chunk)):      # stop the line where a long run starts
                if len(pending) - i >= 64 and len(set(pending[i:i + 64])) == 1:
                    chunk = pending[:i]
                    break
            del pending[:len(chunk)]
            out.append("\t.byte\t" + ",".join(f"0x{b:02x}" for b in chunk) + mark)
            mark = ""
    while a < SIZE:
        if a in labels and not (a in ins_at):
            flush()
            out.append(label_line(a))
        if jump_tables.get(a) and a in labels and a not in ins_at:
            # an empty table would not advance a; the label was written just above
            flush()
            for t in jump_tables[a]:
                out.append(f"\t.short\t{labels[t]}-{labels[a]}")
            a += 2 * len(jump_tables[a])
            continue
        t = ptr_entry.get(a)
        if t is not None and t in labels and not any(b in labels or b in ins_at for b in range(a + 1, a + 4)):
            flush()
            out.append(f"\t.long\t{labels[t]}\t| pointer table")
            a += 4
            continue
        if a in anim_pointers and a not in ptr_entry:
            flush()
            out.append(f"\t.long\t0x{int.from_bytes(rom[a:a + 4], 'big'):08x}\t| {anim_pointers[a]}")
            a += 4
            continue
        if a in anim_offsets and a not in ins_at and not jump_tables.get(a):
            flush()
            number, summary = anim_offsets[a]
            out.append(f"\t.short\t0x{rom[a] << 8 | rom[a + 1]:04x}\t| entry {number}: {summary}")
            a += 2
            continue
        if a in anim_entries and not any(b in labels or b in ins_at or b in ptr_entry or b in anim_pointers
                                         or b in anim_offsets for b in range(a + 1, a + 4)) \
                and a not in ins_at and a not in ptr_entry and a not in anim_pointers \
                and a not in anim_offsets and not jump_tables.get(a):
            flush()
            out.append(f"\t.short\t0x{rom[a] << 8 | rom[a + 1]:04x},0x{rom[a + 2] << 8 | rom[a + 3]:04x}"
                       f"\t| {anim_entries[a]}")
            a += 4
            continue
        if SHAPE_TABLE <= a < SHAPE_TABLE + 8 * SHAPE_COUNT and (a - SHAPE_TABLE) % 8 == 0:
            flush()
            if a in labels and a != SHAPE_TABLE:
                sys.exit(f"label inside the shape table at 0x{a:x}")
            number = (a - SHAPE_TABLE) // 8
            out.append(f"\t.short\t0x{rom[a] << 8 | rom[a + 1]:04x},0x{rom[a + 2] << 8 | rom[a + 3]:04x}"
                       f"\t| shape 0x{number:02x}: {rom[a] << 8 | rom[a + 1]} tiles")
            out.append(f"\t.long\t0x{int.from_bytes(rom[a + 4:a + 8], 'big'):08x}\t| its x and y steps")
            a += 8
            continue
        if a in tile_block_data and a not in ins_at and a not in attract_lines and not any(
                b in labels or b in ins_at or b in tile_block_data for b in range(a + 1, a + tile_block_data[a][0])):
            flush()
            out.extend(tile_block_data[a][1])
            a += tile_block_data[a][0]
            continue
        if a in scroll_spawns and a not in ins_at and not any(
                b in labels or b in ins_at or b in scroll_spawns for b in range(a + 1, a + scroll_spawns[a][0])):
            flush()
            out.extend(scroll_spawns[a][1])
            a += scroll_spawns[a][0]
            continue
        if a in shape_steps and a not in ins_at and not any(
                b in labels or b in ins_at for b in range(a + 1, a + shape_steps[a][0])):
            flush()
            out.append(shape_steps[a][1])
            a += shape_steps[a][0]
            continue
        if a in spawn_lines and a not in ins_at and not any(
                b in labels or b in ins_at for b in range(a + 1, a + spawn_lines[a][0])):
            flush()
            out.extend(spawn_lines[a][1])
            a += spawn_lines[a][0]
            continue
        if a in attract_lines and not any(b in labels or b in ins_at for b in range(a + 1, a + attract_lines[a][0])):
            flush()
            out.append(attract_lines[a][1])
            a += attract_lines[a][0]
            continue
        if a in typed_lines and not any(b in labels or b in typed_lines for b in range(a + 1, a + typed_lines[a][0])):
            flush()
            out.extend(typed_lines[a][1])
            a += typed_lines[a][0]
            continue
        if a in text_lines and not any(b in labels or b in text_lines for b in range(a + 1, a + text_lines[a][0])):
            flush()
            out.append(text_lines[a][1])
            a += text_lines[a][0]
            continue
        if a in data_pointers and a not in anim_entries and a not in anim_frames and a not in anim_offsets:
            flush()
            out.append(data_pointers[a])
            a += 4
            continue
        if a in palettes and a not in ins_at and not any(b in labels or b in ins_at for b in range(a + 1, a + 32)):
            flush()
            words = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, a + 32, 2))
            out.append(f"\t.short\t{words}\t| {palettes[a]}")
            a += 32
            continue
        if 0x80000 <= a < 0xc0000 and a % 32 == 0 and len(set(rom[a:a + 32])) > 1 \
                and not any(b in labels or b in ins_at for b in range(a + 1, a + 32)) and a not in ins_at:
            # the scroll tile blocks: scroll3_map_addr and scroll2_map_addr index them from 0x80000 and
            # 0x90000 (rows of unused blocks are one value and stay with the .fill runs)
            flush()
            words = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, a + 32, 2))
            if a < 0x90000:
                where = f"scroll 3 block 0x{(a - 0x80000) >> 8:02x} row {(a & 0xff) // 32}"
            else:
                half = (a & 0x3f) // 32
                where = f"scroll 2 block 0x{(a - 0x90000) >> 10:02x} row {(a & 0x3ff) // 64} tiles {half * 8} to {half * 8 + 7}"
            out.append(f"\t.short\t{words}\t| {where}")
            a += 32
            continue
        if a in move_lines and not jump_tables.get(a) and a not in ptr_entry and a not in anim_pointers \
                and a not in anim_offsets:
            flush()
            out.append(move_lines[a])
            a += 4
            continue
        if a in box_lines and not jump_tables.get(a):
            flush()
            out.append(box_lines[a])
            a += 8
            continue
        if a in anim_frames and not jump_tables.get(a):
            flush()
            out.extend(anim_frames[a][1])
            a += anim_frames[a][0]
            continue
        if a in ins_at:
            flush()
            ins = ins_at[a]
            if check:
                out.append(f"\t.org\t0x{a:x}")
            if a in labels:
                out.append(label_line(a))
            if a in fallback:
                words = ",".join(f"0x{rom[b] << 8 | rom[b + 1]:04x}" for b in range(a, a + ins.length, 2))
                out.append(f"\t.short\t{words}\t| {texts[a]}  [raw: assembler re-encodes]")
            else:
                out.append(f"\t{texts[a]}{low_word_note(texts[a])}")
            a += ins.length
        else:
            claimed = (anim_entries, anim_frames, anim_offsets, anim_pointers, ptr_entry, box_lines, move_lines,
                       palettes, data_pointers, text_lines, typed_lines, attract_lines, spawn_lines,
                       shape_steps, scroll_spawns, tile_block_data)
            if a in word_tables and not any(b in table for table in claimed
                                            for b in range(a, a + word_tables[a][0])):
                flush()
                out.append(word_tables[a][1])
                a += word_tables[a][0]
                continue
            pending.append(rom[a])
            a += 1
    flush()
    return local_names("\n".join(out) + "\n")


def assemble(src_text, tmpdir):
    s = os.path.join(tmpdir, "x.s")
    o = os.path.join(tmpdir, "x.o")
    open(s, "w").write(src_text)
    p = subprocess.run(AS + ["-o", o, s], capture_output=True, text=True)
    return p, o


def section_bytes(o, tmpdir):
    b = os.path.join(tmpdir, "x.bin")
    ld = os.path.join(tmpdir, "x.elf")
    subprocess.run([CROSS + "ld", "-n", "-Ttext=0", "-e", "0", "-o", ld, o], check=True)
    subprocess.run([CROSS + "objcopy", "-O", "binary", "-j", ".text", ld, b], check=True)
    return open(b, "rb").read()


with tempfile.TemporaryDirectory() as td:
    for it in range(10):
        src = emit(check=True)
        p, o = assemble(src, td)
        lines = src.split("\n")
        new_fb = set()
        if p.returncode != 0:
            for m in re.finditer(r":(\d+): Error", p.stderr):
                ln = int(m.group(1)) - 1
                # find the instruction address from the nearest preceding .org
                for k in range(ln, -1, -1):
                    mm = re.match(r"\t\.org\t0x([0-9a-f]+)", lines[k])
                    if mm:
                        new_fb.add(int(mm.group(1), 16))
                        break
            if not new_fb:
                sys.exit("assembler failed:\n" + p.stderr[:3000])
        else:
            built = section_bytes(o, td)
            for a, ins in ins_at.items():
                if a in fallback:
                    continue
                if built[a:a + ins.length] != rom[a:a + ins.length]:
                    new_fb.add(a)
        new_fb -= fallback
        print(f"check pass {it}: {len(new_fb)} instructions need raw fallback")
        if not new_fb and p.returncode == 0:
            break
        fallback |= new_fb
    else:
        sys.exit("round-trip check did not converge in 10 passes:\n" + p.stderr[:3000])

os.makedirs(os.path.dirname(fb_path), exist_ok=True)
with open(fb_path, "w") as f:
    for a in sorted(fallback):
        f.write(f"{a:06x}\t{texts[a]}\n")
os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
open(OUT, "w").write(emit(check=False))

code_bytes = sum(i.length for i in ins_at.values())
print(f"instructions: {len(ins_at)}  code bytes: {code_bytes} ({100 * code_bytes / SIZE:.1f}% of 1 MiB)")
print(f"raw fallback instructions: {len(fallback)}  labels: {len(labels)}  jump tables: {len(jump_tables)}  pointer tables: {len(ptr_tables)}  task routines: {len(set(task_sites.values()))}")
print(f"paths stopped at invalid/overlapping code: {len(bad_paths)}  unlabelable refs: {len(absolute_refs)}")
with open(os.path.join(ROOT, "build", "jump_tables.txt"), "w") as f:
    for t, targets in sorted(jump_tables.items()):
        f.write(f"{t:06x} {len(targets)} entries: " + " ".join(f"{x:06x}" for x in targets) + "\n")
with open(os.path.join(ROOT, "build", "ptr_tables.txt"), "w") as f:
    for t, targets in sorted(ptr_tables.items()):
        f.write(f"{t:06x} {len(targets)} entries: " + " ".join(f"{x:06x}" for x in targets) + "\n")
with open(os.path.join(ROOT, "build", "bad_paths.txt"), "w") as f:
    for a in sorted(set(bad_paths)):
        f.write(f"{a:06x}\n")
