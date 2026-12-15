Tools that produce a byte-identical, reassemblable disassembly of Capcom's Final Fight (1989, CP System), MAME set `ffight` (World): the 68000 main program and the Z80 sound program.

This repository contains no ROM data and no Capcom code. The source is generated locally from your own ROM dump.

Status
- the generated source rebuilds all five 68000 program chips and the sound ROM byte-identically (checked by SHA-1 and SHA-256)
- every byte of the 68000 program is an instruction, a structured table or one of 134 listed runs that no code reads (3272 bytes: filler, copies, spare and overlong tables; `tools/unresolved_data.txt`, by kind in `NOTES.md`)
- the sound data is structured from the sound table down; 0x61AD to 0x6B4F is cut music (see below), 0x6B50 to 0x7FFF has no reader: records (the first 32 read as early sounds, see below) and byte pairs without structure, written by their form
- every label has a name; branch targets inside a routine are named after the routine and what the code at the target does (`tools/local_names.txt`), and some record operands are still numeric

Requirements: m68k and Z80 cross binutils, MAME, Python 3, make and gcc (ffmpeg only for `tools/sound_catalog.py --wav`). On Ubuntu 24.04:

```bash
sudo apt install binutils-m68k-linux-gnu binutils-z80 mame python3 make gcc ffmpeg
```

Other prefixes: `export CROSS=m68k-elf-` (Z80: `CROSS_Z80`, default `z80-unknown-coff-`).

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

`make verify` must print `OK` for all six chips and `NOT covered by an instruction (FAIL): 0` for both CPUs. The mutation test must catch 7 of 7.

Cut music

The sound ROM holds music that no sound of the game plays: six pieces with their own headers (four channels each), the remains of a seventh whose start was overwritten, and an ending for piece 6 that its loop never reaches. They do not occur in the sound ROMs of the MAME sets `forgottn`, `ghouls`, `strider`, `dynwar`, `willow`, `unsquad`, `1941`, `mercs`, `msword`, `cawing`, `mtwins` and `nemo`, and their melodies match no music of this game or of `1941`. Until someone recognises them they are listed as cut music of Final Fight. To hear them, write MIDI files (notes and timing, no instruments) from your own ROM:

```bash
for h in 6340 64EE 671D 67B4 6914 699D; do python3 tools/sound_midi.py rom/audio.bin --header4 $h cut_music_$h.mid; done
python3 tools/sound_midi.py rom/audio.bin cut_music_fragment.mid 61C6 625D 62EA
python3 tools/sound_midi.py rom/audio.bin cut_music_699D_ending.mid 69F6 6A8C 6B1E
```

Behind the cut music lie 32 short records that nothing reads (0x6B50 to 0x6F88). Read as steps of notes for up to eight voices they give a fanfare, short themes and motifs, and many single notes; a musician who heard all of them found them coherent. The format is worked out from the bytes and judged by ear, not shown by code (`NOTES.md`):

```bash
python3 tools/sound_records.py rom/audio.bin --midi early_sounds
```

If you recognise a piece or a motif (another game, a demo, a composer's other work), please open an issue. `tools/audio_cut_music.txt` lists the addresses, and `NOTES.md` describes what was compared.

Files
- `tools/gen.py`, `tools/dis68k.py` 68000 source generator and decoder
- `tools/genz80.py` Z80 source generator
- `tools/names.txt`, `tools/ram.txt`, `tools/object_fields.txt`, `tools/hardware.txt` names for routines, work RAM, object fields and hardware
- `tools/audio_names.txt`, `tools/audio_hardware.txt` the same for the Z80
- `tools/audio_cut_music.txt`, `tools/sound_midi.py` the cut music and the MIDI writer
- `tools/sound_records.py` the unread records behind the cut music, as a list or as MIDI files
- `tools/gfx_tiles.py`, `tools/cps1gfx.py` tiles of the graphics ROMs as PNG sheets, from your own ROM set
- `tools/stage_maps.py` the background maps of the stages as pictures, with the list of blocks and tiles each uses
- `tools/frame_catalog.py` list of every sprite frame with its animation scripts and the code that starts them; `bot/show_frames.lua` shows frames in MAME
- `tools/sound_catalog.py` list of every sound command: its samples in the sample ROM and the 68000 routines that send it; `--wav` writes the samples as WAV files from your own ROM
- `tools/data_tables.txt` data tables with a proven record layout
- `tools/unreferenced_code.txt` code that nothing refers to
- `tools/unresolved_data.txt` data with no proven layout
- `tools/entry_points.txt`, `traces/` extra code entry points and executed-PC lists from MAME
- `tools/combine_rom.py`, `tools/collect_pcs.*`, `tools/trace_bot.sh` ROM image and trace helpers
- `verify/` verification scripts
- `bot/` MAME Lua bot and test scripts
- `port-compare/` scripts that compare a native port with MAME
- `NOTES.md` how the work is done, details of the checks and the next steps

License: GPLv3 (see `LICENSE`). It covers the tools, labels, comments and documentation in this repository only. Final Fight is © Capcom.
