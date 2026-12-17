Tools that produce a byte-identical, reassemblable disassembly of Capcom's Final Fight (1989, CP System), MAME set `ffight` (World): the 68000 main program and the Z80 sound program. The source is generated locally from your own ROM dump.

Status
- the generated source rebuilds all five 68000 program chips and the sound ROM byte-identically (checked by SHA-1 and SHA-256)
- every byte is code, a structured table, or listed data that no code reads; every label has a name
- tools draw the graphics, list the sounds and write the music as MIDI from your own ROM (`NOTES.md` lists them all)

Requirements: m68k and Z80 cross binutils, MAME, Python 3, make, gcc and ffmpeg. Tested with the Ubuntu 24.04 packages, GNU binutils 2.42 for the m68k and 2.38 for the Z80, and with GNU binutils 2.42 built from source for both (`--target=m68k-linux-gnu`, `--target=z80-unknown-coff`, built with `CFLAGS="-O2 -std=gnu17"` under GCC 15). Another binutils version can encode some instructions differently and fail `make verify`. On Ubuntu 24.04:

```bash
sudo apt install binutils-m68k-linux-gnu binutils-z80 mame python3 make gcc ffmpeg
```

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

`scripts/check.sh` runs all of these steps and checks in one go. `make verify` must print `OK` for all six chips and `NOT covered by an instruction (FAIL): 0` for both CPUs. The mutation test must catch 7 of 7. Other cross tool prefixes: `export CROSS=m68k-elf-` (Z80: `CROSS_Z80`).

Cut music

The sound ROM holds music that the game never plays: six pieces, the remains of a seventh, and 32 short sounds and jingles behind them. They match no music of this game or of twelve other Capcom games of the time, so they are listed as cut music of Final Fight. To hear them as MIDI files:

```bash
python3 tools/sound_records.py rom/audio.bin --midi early_sounds
for h in 6340 64EE 671D 67B4 6914 699D; do python3 tools/sound_midi.py rom/audio.bin --header4 $h cut_music_$h.mid; done
```

If you recognise a piece (another game, a demo, a composer's other work), please open an issue. `NOTES.md` has the details.

Maintainers wanted. The disassembly is complete and verified, and anyone who wants to maintain it or build on it is welcome. Open an issue. `AGENTS.md` has the working rules.

License: GPLv3 (see `LICENSE`). It covers the tools, labels, comments and documentation in this repository only. Final Fight is © Capcom.
