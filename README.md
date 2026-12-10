Tools to produce a byte-identical, reassemblable 68000 disassembly of Capcom's Final Fight (1989, CP System), MAME set `ffight` (World).

This repository contains no ROM data and no Capcom code. The disassembly source is generated locally from your own ROM dump.

What it is. The tools read your copy of the arcade ROM and write assembler source for the game's 68000 main program and its Z80 sound program. That source assembles back into the exact original chips. Names and comments for routines, RAM variables and hardware registers live in text files here (`tools/names.txt`, `tools/ram.txt`, `tools/audio_names.txt` and the hardware lists), and the generator puts them into the source. The aim is a fully readable source for study, documentation and ports.

To continue the work, read `NOTES.md`. It describes how names are checked and cited, what is done, the open questions and the next steps.

Status
- the generated source rebuilds all five 68000 program ROM chips byte-identically (checked by SHA-1)
- code is found by recursive descent from the vector table, from MAME execution traces (attract mode and bot gameplay runs in `traces/`), from `tools/entry_points.txt` and through jump tables of the form `move.w (T,pc,d0.w),d0; jmp (T,pc,d0.w)` (entries may point before or after the table; it ends at its lowest target after the table or at the next referenced address) and through pointer tables of the form `movea.l (T,pc,d0.w),a0; jmp (a0)` (32-bit entries, ending at the first entry that does not decode as code, at the next referenced address or at known code), and from routines handed to the task system (`movea.l #X,a0` followed by a call to `task_start`)
- the entries of state dispatches (`move.b (N,a6),d0` or a work RAM variable, then `move.w (T,pc,d0.w),d1; jmp (T,pc,d1.w)`) inside a named routine are named `OWNER_N_VALUE` by the generator, so nested state machines get readable names from their structure; their tables become `OWNER_N_table`, and a data table read by a single named routine becomes `OWNER_data`. Each named label is followed by its address as a comment
- the Z80 sound program (`ff_09.12b`) is generated into `src/audio.s` by `tools/genz80.py` and rebuilds byte-identically (checked by SHA-1). Its code is found by recursive descent. Z80 execution traces from MAME are in `traces/z80/` (all 256 sound commands sent by `bot/sound_cmds.lua`, and a gameplay run), and the coverage check runs on them too
- every byte of the 68000 program is written as an instruction, as a structured table or as one of the runs listed in `tools/unresolved_data.txt` (181 runs, 3927 bytes, each with what is known about it); the generator stops when a byte is none of these. Code that nothing refers to is listed in `tools/unreferenced_code.txt` and marked `no reference` in the source
- the Z80 sound data is written from the sound table down: headers, channel data as notes and named commands, instruments. The bytes from 0x61AD to 0x7FFF are reached by no sound and are marked unresolved
- names and comments are in progress (`tools/names.txt`, `tools/ram.txt`, `tools/object_fields.txt`): branch targets keep `loc_` names, and operands of records that have no field name yet stay numeric

Requirements: m68k and Z80 cross binutils, MAME, Python 3, make and gcc. On Ubuntu 24.04:

```bash
sudo apt install binutils-m68k-linux-gnu binutils-z80 mame python3 make gcc
```

Distributions without packaged m68k or Z80 binutils can build GNU binutils from source (tag `binutils-2_42` of the binutils-gdb repository) with `--target=m68k-linux-gnu` and `--target=z80-unknown-coff`. That is how the checks were run on Arch Linux ARM.

If your cross binutils use another prefix, set it, e.g. `export CROSS=m68k-elf-` (Z80: `CROSS_Z80`, default `z80-unknown-coff-`).

Build and verify:

```bash
mkdir -p rom
cp /path/to/ffight.zip rom/
python3 tools/combine_rom.py rom/ffight.zip rom/maincpu.bin
python3 tools/gen.py rom/maincpu.bin src/ffight.s
python3 -c "import zipfile; open('rom/audio.bin','wb').write(zipfile.ZipFile('rom/ffight.zip').read('ff_09.12b'))"
python3 tools/genz80.py rom/audio.bin src/audio.s
make verify
./verify/mutation_test.sh
```

`make verify` must print `OK` for all five 68000 chips and `ff_09.12b`, and `NOT covered by an instruction (FAIL): 0` for both CPUs. The build (`make`) reads only `src/`, never the ROM.

The checks:
- `verify/verify_maincpu.py` compares the SHA-1 of each rebuilt program chip with the values in MAME `cps1.cpp`, `ROM_START( ffight )`, so any byte difference fails
- `verify/check_coverage.py` reads the assembler's own listing and fails if any address executed in a MAME trace is not the start of an assembled instruction, so code cannot be left as `.byte` data or copied in as raw bytes
- `tools/gen.py` assembles every instruction at its address and compares the bytes. Instructions GNU as re-encodes (e.g. `(0,a0)` becomes `(a0)`) are emitted as raw words with the instruction in a comment and listed in `build/fallback.txt`
- `verify/verify_audiocpu.py` compares the SHA-1 of the rebuilt sound ROM with the `ff_09.12b` of the set
- `verify/mutation_test.sh` makes seven broken copies of the source and checks that each one fails

Gameplay traces come from `bot/bot.lua`, a MAME Lua bot that walks to the nearest enemy, attacks and keeps continuing (object layout from the mame-rr `beatemup-hitboxes.lua` script). `tools/trace_bot.sh NAME CHAR SECONDS` runs it under the MAME debugger `trace` command and writes `traces/NAME.txt` (68000), `traces/z80/NAME.txt` (Z80) and a replay in `build/mame/inp/`. `CPUS` picks the traced CPUs, `SCRIPT` another autoboot script and `CFG` a MAME config with DIP switch settings from `bot/cfg/`, e.g. `CPUS=audiocpu SCRIPT=bot/sound_cmds.lua tools/trace_bot.sh sound_cmds 0 900`. With `BOT_PLAYERS=2` the bot plays player 2 too (`BOT_CHAR2`). `bot/test_mode.lua` with `CFG=bot/cfg/test_mode.cfg` walks the test mode menus (`TEST_HOLD=1` or `2` holds a player 1 button at boot for the scroll and object viewers), `bot/p2_code.lua` enters the player 2 code of the attract mode, and `bot/cheat_energy_lives.lua` is the bot with the infinite energy and lives cheats of the zengfr/romhack `ffight.xml` MAME cheat file. `TRACE_FROM_FRAME` starts the traces at a video frame, so a run reaches a late scene untraced and fast. Traced runs are slow.

Files:
- `tools/dis68k.py` 68000 decoder emitting GNU as Motorola syntax with explicit sizes
- `tools/gen.py` source generator (recursive descent, labels, round-trip check)
- `tools/names.txt` label names (exception vectors, interrupt handlers, self test, named routines), applied by the generator
- `tools/ram.txt` work RAM variable names, used for absolute operands and, outside the power-on self test, for `(d16,a5)` operands (the game keeps a5 at 0xffff8000); an optional size field makes operands inside a table or structure print as NAME+offset
- `tools/hardware.txt` CPS1 hardware addresses, emitted as `.equ` and used for absolute operands; from MAME `cps1.cpp`, `cps1.h` and `cps1_v.cpp`
- `tools/genz80.py` Z80 source generator; GNU objdump (binutils-z80) decodes the instructions, the script follows the control flow and the inline jump tables of the dispatcher at 0x0021
- `tools/audio_hardware.txt` Z80 sound hardware addresses (CPS1 sound map of MAME `cps1.cpp`), emitted as `.equ`
- `tools/combine_rom.py` builds the 1 MiB 68000 image from the MAME set
- `tools/object_fields.txt` field names of the game's object records by object family, emitted as `.equ`
- `tools/data_tables.txt` data tables with a record layout that the reading code proves (address, count, format, evidence)
- `tools/unreferenced_code.txt` starts of code blocks that nothing refers to, with the rule for listing them
- `tools/unresolved_data.txt` data runs with no proven layout
- `tools/audio_names.txt` Z80 label names and the sound data format
- `tools/collect_pcs.c`, `tools/collect_pcs.py` reduce a MAME trace to the set of executed PCs
- `traces/` executed-PC lists from MAME runs (addresses only)
- `verify/` verification scripts
- `bot/` the MAME Lua gameplay bot, the test mode, attract code and sound command scripts, DIP switch configs in `bot/cfg/`, and small dump scripts (objects, character select, input ports)
- `port-compare/` scripts that compare a native port with MAME frame by frame (see `port-compare/README.md`)
- `NOTES.md` working notes for continuing the disassembly

License: GPLv3 (see `LICENSE`). It covers the tools, labels, comments and documentation in this repository only. Final Fight is © Capcom.
