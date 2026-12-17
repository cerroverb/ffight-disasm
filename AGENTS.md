# Working on this repository

For maintainers and coding agents. `README.md` has the build, `NOTES.md` the details of every tool and finding.

Rules
- Never commit a ROM, `src/`, `build/` or anything generated from the ROM (`.gitignore` covers them). The generated source contains Capcom code.
- The generator (`tools/gen.py`, `tools/genz80.py`) and the name and data files in `tools/` are the source. `src/*.s` is always regenerated, never edited.
- Name a label or RAM address only after checking every reader and writer in the code. Cite a public source where one exists (MAME `src/mame/capcom/cps1.cpp`). Leave it unnamed and list it as an open question in `NOTES.md` when the meaning is unclear.
- Keep comments short. Long explanations go in `NOTES.md`.
- Disclose LLM use. Say in the pull request or commit message when an LLM wrote or changed code, names or documentation.

Checks before every commit
1. Regenerate: `python3 tools/gen.py rom/maincpu.bin src/ffight.s` and `python3 tools/genz80.py rom/audio.bin src/audio.s`.
2. `make verify` prints `OK` for all six chips and `NOT covered by an instruction (FAIL): 0` for both CPUs.
3. `./verify/mutation_test.sh` catches 7 of 7.

Tools pinned
- GNU binutils 2.42 (m68k) and 2.38 (Z80) as packaged by Ubuntu 24.04, or 2.42 built from source for both. Other versions can re-encode instructions and fail the byte comparison.
- MAME 0.264 or later, only for new traces (`bot/`, `tools/trace_bot.sh`).
