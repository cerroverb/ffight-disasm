Notes for anyone continuing the disassembly.

The goal is a fully named and commented source for Final Fight (MAME set `ffight`) that still rebuilds every program chip byte for byte. The generator writes the source. Names and comments live in the text files under `tools/`, so all work happens there and in the generator, never in the generated `src/`.

How to work
1. Build and verify once as the README describes. Generating the 68000 source takes about 45 s, and the Z80 source under 1 s.
2. Pick an unnamed routine or RAM address (see "Next steps" below). Read every reader and writer of it in `src/ffight.s` or `src/audio.s` before naming it.
3. Add the name to `tools/names.txt` (code and data labels, `ADDRESS NAME  # comment`), `tools/ram.txt` (work RAM, optional size field), `tools/object_fields.txt` (object fields, reference only), `tools/audio_names.txt` or `tools/audio_hardware.txt` (Z80).
4. Regenerate, then run `make verify` and `./verify/mutation_test.sh`. All chips must print OK, the uncovered count must be 0 and the mutation test must catch 7 of 7. Commit one batch of names at a time.

Rules the existing names follow
- A name says what the code does, checked against all of its readers and writers. Nothing is named from a guess. When the meaning is unclear the address stays unnamed and goes into the open questions below.
- Cite a human source in the comment where one agrees. The sources used so far are MAME `src/mame/capcom/cps1.cpp`, `cps1_v.cpp` and `okim6295.cpp` (hardware, inputs, DIP switches, sprite and tile attributes), and the zengfr/romhack repository (`ffight/ffight.xml` MAME cheats, the FinalFightAE "known_addresses" RAM notes, `CPS1/beatemup-hitboxes.lua` object layout).
- Routines that are byte-identical copies of another one are named after a ROM byte comparison only, with a comment such as "same bytes as X".
- The generator names the entries of state dispatches it can read as a tree: `OWNER_N_VV` is the entry for value `VV` of field `+N` (or of the RAM variable named in place of `N`) in the dispatch of the named routine `OWNER`, e.g. `handler_type_27_2_00_3_0a` is sub-state 0xa of state 0 of `handler_type_27`. These names come from the code structure alone; a name in `tools/names.txt` replaces them.
- RAM that is written but never read is named `ram_unread_*` (`ram_mode_unread_*` in the mode work area).
- `(d16,a5)` operands are work RAM because the game keeps a5 at 0xffff8000. The power-on self test (`reset_entry` up to `loc_05EBAE`) uses a5 as a return address, so the generator leaves it alone there.
- The object names follow the run loops (`enemies_run`, `bosses_run`, `weapons_run`, `containers_run`, `items_run`, `obj40s_run`, `handler_objs_run`, `children_run`). Dispatch entries are named by index (`enemy_type_NN`, `boss_type_N`, `handler_type_NN` and so on). Helpers start with the type they belong to (`enemy05_*`, `boss3_*`). A helper shared by several types says so in its name or comment.

State so far
- The 68000 generator output has 57239 instructions. All 32854 program counters seen in the traces in `traces/` are assembled instructions. 459 instructions that GNU as encodes differently are kept as raw words with the instruction in a comment.
- `tools/names.txt` has about 2150 names and `tools/ram.txt` about 330. Covered areas include the task scheduler and traps, the game, mode and attract state machines, the gfx command queue and all 13 commands, text and messages, palettes and fades, scroll layers and stage maps, the object pools and run loops, hit boxes and damage, player states, character select, continue, high score entry, DIP and coin handling, test mode and its viewers (menu, colour, DIP switch, I/O, dot cross, character, OBJ PATTERN TEST and scroll tests), the unreached exception screen, the dynamite scene, sound commands, the status bar and the ending.
- Every Z80 call target is named. The remaining Z80 `loc_` labels are loop and branch targets. The sound header format, the channel layout (12 channels of 0x20 bytes, 0-7 YM2151 and 8-11 OKI), the note format and all 26 channel commands are documented in `tools/audio_hardware.txt` and `tools/audio_names.txt`.
- The Z80 traces in `traces/z80/` (all 256 sound commands and a Haggar gameplay run) hit 1249 program counters, all of them assembled instructions found by recursive descent.
- The SHA-1 values `make verify` checks for ff_36.11f, ff_42.11h, ff_37.12f, ffe_43.12h, ff-32m.8h and ff_09.12b are the ones in the MAME `ROM_START( ffight )` block copied in zengfr/romhack `ffight/Final+Fight Rom Map.txt` (ff_09.12b CRC32 b8367eb5; MAME loads its second 32 KiB at 0x10000 with ROM_CONTINUE).

Open questions
- What collision result 3 in +0x58 means (enemy04_collide3_timer, enemy06_collide3_timer and enemy03_walk_to_point count frames while it lasts; enemy03_b2_limit_check acts on the enemy 03 count).
- Which animation each animation-start wrapper starts. The generator names a wrapper after the routines that call it (`PREFIX_anim`, the words all callers' names share); wrappers whose callers share no such prefix keep `loc_`. A name for the animation itself needs the frame data read (sprite codes at the frames of the script).
- The result codes the collision routines leave in object +0x58. A negative one makes `player_fall_check` set player +0x3 to 4 (`player_sub_fall`), and `collide_hang` (0x007C0E) loops forever on a negative result; the results are set by `collide_result_0` to `_4` and `collide_result_neg`.
- Work RAM 0x123 (`ram_players_held`) beyond its visible effect. (0xa,a5) and (0xc,a5) are the page index of `test_task_b2`, and (0xa,a5) is also the boot warning timer.
- Player play sub-states 0x16, 0x1a, 0x1c, 0x1e and 0x20 of the table at 0x00A762.
- Palette fade helpers sit in bytes that neither recursive descent nor the traces reach (0x2468, 0x2498, 0x24BE-0x24EE, 0x2504-0x252E). They need entry points in `tools/entry_points.txt` once a caller or a reason is found.
- The DIP switch test prints FLIP from DSWC bit 4 masked and then shifted right by 7 (`test_flip_print`), so it always shows OFF. The game itself reads the bit correctly (`ram_flip_screen`).
- `handler_type_02` blinks a 4 by 4 tile sign when the screen has not scrolled for 0x1a4 frames. No source was found that says what the sign shows.
- The other sets (`ffightu`, `ffightj` and so on) were not compared. The word at ROM 0x072600 (`region_word`) is 4 in `ffight`.

Next steps
0. Every word jump-table and pointer-table entry has a name. 73 data labels are still `dat_`; each is an animation script or a table of animation scripts that an unnamed animation-start wrapper passes to `obj_anim_start` or `obj_anim_start_n` (the generator names a table read by one named routine OWNER_data, OWNER_data_2, ..., in a second pass also for the wrappers it names). Every named label in the source carries its address as a comment, so the `dat_XXXXXX` and `loc_XXXXXX` addresses quoted in older comments can still be found.
1. The 12 call targets that are still `loc_` (`grep -oE '(jsr|bsr)\S*\s+\(?loc_[0-9A-F]+' src/ffight.s | grep -oE 'loc_[0-9A-F]+' | sort | uniq -c | sort -rn`) are animation-start wrappers called from more than one object type (e.g. 0x036DD8 from enemy types 05 and 08) or from blocks the generator cannot assign to one routine. They stay unnamed for the reason given under Open questions. The `loc_` labels that `post_start` and `post_hang` load with `lea` are the return points the self test passes in a4, a5 or a6 to its helpers in place of a `bsr`. The other `loc_` labels are branch and loop targets.
2. Every `(d16,a5)` operand outside the self test has a name. The common fields of the 0xc0-byte objects are listed with their evidence in `tools/object_fields.txt` (reference only; the generator does not use it because the same offsets also address other work areas). Next: the type-specific fields above +0x80, and a safe way to let the generator name object fields (for example only inside routines whose a6 is known to be an object).
3. Done: Z80 traces from MAME are in `traces/z80/` and checked by `make verify`.
4. More gameplay traces with `tools/trace_bot.sh` (later stages, bosses, two players) to find code that recursive descent misses.

Other tools in this repository
- `bot/` holds the MAME Lua bot used for the gameplay traces (one or two players), scripts for test mode, the attract mode player 2 code and the sound commands, DIP switch configs in `bot/cfg/`, and small dump scripts for objects, character select and input ports.
- `port-compare/` holds the scripts that compare a native port with MAME frame by frame (work RAM dumps, sound chip writes, audio dropouts). See `port-compare/README.md`.
