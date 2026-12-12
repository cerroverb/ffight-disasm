#!/usr/bin/env python3
"""Write the channel data of the Z80 sound ROM as a MIDI file, and compare note sequences.

usage: sound_midi.py AUDIO.BIN OUT.mid STREAM...      streams (hex addresses) become the tracks of OUT.mid
       sound_midi.py AUDIO.BIN --header4 ADDRESS OUT.mid   the channels of a header with four pointers
       sound_midi.py AUDIO.BIN --compare-with OTHER.BIN STREAM...   the same against the sounds of another ROM
       sound_midi.py AUDIO.BIN --sound N OUT.mid      the channels of sound N of sound_table
       sound_midi.py AUDIO.BIN --compare STREAM...    best matches of each stream among the sounds of sound_table

The rules are those of the sound program (src/audio.s): a byte of 0x20 and up is a note, bits 5-7 its
length index and bits 0-4 the note (0 a rest); lower bytes are the commands of chan_command_table. Lengths
come from note_length_table (or _2 with mode bit 5, or _3 for one note after command 0x02). The note value is
the note plus the octave (command 0x09, times 12), plus 0x18 with mode bit 3, plus the shifts of commands
0x0a and 0x0b; fm_freq_write takes key code key_code_table[value - 1], which puts value 58 at the A of 440 Hz
(YM2151 key code 0x4a at 3.579545 MHz), so the MIDI note is value + 11. A length unit lasts 256 / tempo
updates of the channel set; a set is updated on every second timer A tick (timer A value 0x240: 124.85 Hz).
The MIDI file uses 24 ticks per quarter note, one tick per length unit. A track ends where its data ends
(command 0x17) or where a jump (command 0x16) goes back to a place already played with the same counters."""
import sys

ARGS = [0, 0, 0, 0, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 3, 3, 3, 3, 3, 3, 3, 3, 2, 0, 1, 1]
LENGTHS = ([3, 6, 0x0c, 0x18, 0x30, 0x60, 0xc0], [2, 4, 8, 0x10, 0x20, 0x40, 0x80], [0, 9, 0x12, 0x24, 0x48, 0x90, 0])
UPDATES_PER_SECOND = 3579545 / (64 * (1024 - 0x240)) / 2


def play(rom, start, limit=200000):
    """(notes, tempos, units, looped): notes are (unit, length, MIDI note), tempos (unit, tempo word)."""
    a, mode, octave, offset, shift, unit = start, 0, 0, 0, 0, 0
    counters = [0, 0, 0, 0]
    notes, tempos, seen = [], [], set()
    while unit < limit and a < 0x8000:
        b = rom[a]
        if b >= 0x20:
            table = LENGTHS[2] if mode & 0x10 else LENGTHS[1] if mode & 0x20 else LENGTHS[0]
            mode &= ~0x10
            length = table[(b >> 5) - 1]
            if b & 0x1f:
                value = (b & 0x1f) + octave + (0x18 if mode & 8 else 0) + offset + shift
                notes.append((unit, length, value + 11))
            unit += length
            a += 1
            continue
        if b >= len(ARGS):
            raise ValueError(f"command 0x{b:02x} at 0x{a:04x}")
        args = rom[a + 1:a + 1 + ARGS[b]]
        target = args[-2] << 8 | args[-1] if 0x0e <= b <= 0x16 else None
        a += 1 + ARGS[b]
        if b == 0x00:
            mode ^= 0x20
        elif b == 0x01:
            mode ^= 0x40
        elif b == 0x02:
            mode |= 0x10
        elif b == 0x03:
            mode ^= 0x08
        elif b == 0x04:
            mode = mode & 0x97 | args[0]
        elif b == 0x05:
            tempos.append((unit, args[0] << 8 | args[1]))
        elif b == 0x09:
            octave = args[0] * 12 & 0xff
        elif b == 0x0a:
            shift = args[0]
        elif b == 0x0b:
            offset = args[0]
        elif 0x0e <= b <= 0x11:
            k = b - 0x0e
            if counters[k] == 0:
                counters[k] = args[0]
                a = target
            else:
                counters[k] -= 1
                if counters[k]:
                    a = target
        elif 0x12 <= b <= 0x15:
            k = b - 0x12
            if counters[k] == 1:
                counters[k] = 0
                mode = mode & 0x97 | args[0]
                a = target
        elif b == 0x16:
            state = (target, tuple(counters))
            if state in seen:
                return notes, tempos, unit, True
            seen.add(state)
            a = target
        elif b == 0x17:
            return notes, tempos, unit, False
    return notes, tempos, unit, True


def varlen(n):
    out = [n & 0x7f]
    while n > 0x7f:
        n >>= 7
        out.insert(0, n & 0x7f | 0x80)
    return bytes(out)


def midi_file(tracks, tempos):
    def chunk(events):
        data, last = bytearray(), 0
        for tick, order, message in sorted(events):
            data += varlen(tick - last) + message
            last = tick
        data += b"\x00\xff\x2f\x00"
        return b"MTrk" + len(data).to_bytes(4, "big") + bytes(data)
    conductor = []
    for unit, tempo in sorted(set(tempos)) or [(0, 0x199)]:
        # a quarter note of 24 units lasts 24 * 256 / tempo updates
        microseconds = round(24 * 256 / tempo / UPDATES_PER_SECOND * 1e6)
        conductor.append((unit, 0, b"\xff\x51\x03" + microseconds.to_bytes(3, "big")))
    chunks = [chunk(conductor)]
    for channel, notes in enumerate(tracks):
        events = []
        for unit, length, note in notes:
            if 0 <= note < 128 and length:
                events.append((unit, 1, bytes((0x90 | channel % 16, note, 100))))
                events.append((unit + length, 0, bytes((0x80 | channel % 16, note, 0))))
        chunks.append(chunk(events))
    return b"MThd" + (6).to_bytes(4, "big") + (1).to_bytes(2, "big") + len(chunks).to_bytes(2, "big") \
        + (24).to_bytes(2, "big") + b"".join(chunks)


def sound_streams(rom, number):
    header = rom[0x1003 + 2 * number] << 8 | rom[0x1004 + 2 * number]
    if not header or rom[header] & 0x80:
        return []
    return [rom[header + 1 + 2 * c] << 8 | rom[header + 2 + 2 * c] for c in range(12)]


def steps(notes):
    """The melody as (interval to the next note, length) pairs: the same tune in another key matches."""
    return [(b[2] - a[2], a[1]) for a, b in zip(notes, notes[1:])]


def main():
    rom = open(sys.argv[1], "rb").read()
    if sys.argv[2] in ("--compare", "--compare-with"):
        # --compare-with OTHER.BIN: the sounds of another ROM with the same sound program are the library
        other_rom, words = (open(sys.argv[3], "rb").read(), sys.argv[4:]) if sys.argv[2] == "--compare-with" \
            else (rom, sys.argv[3:])
        library = []
        for number in range(other_rom[0x1000]):
            for channel, start in enumerate(sound_streams(other_rom, number)):
                if other_rom[start] != 0x17:
                    library.append((number, channel, steps(play(other_rom, start)[0])))
        for word in words:
            mine = steps(play(rom, int(word, 16))[0])
            grams = {tuple(mine[i:i + 6]) for i in range(len(mine) - 5)}
            scores = []
            for number, channel, other in library:
                theirs = {tuple(other[i:i + 6]) for i in range(len(other) - 5)}
                if grams and theirs:
                    scores.append((len(grams & theirs) / len(grams), number, channel))
            best = sorted(scores, reverse=True)[:3]
            print(word, len(mine) + 1, "notes;", "; ".join(f"{s:.0%} of its 6-note runs in sound 0x{n:02x} channel {c}"
                                                            for s, n, c in best))
        return
    if sys.argv[2] == "--header4":      # a header of a priority byte and four channel pointers (the cut music)
        header = int(sys.argv[3], 16)
        starts = [rom[header + 1 + 2 * c] << 8 | rom[header + 2 + 2 * c] for c in range(4)]
        starts, out = [s for s in starts if rom[s] != 0x17], sys.argv[4]
    elif sys.argv[2] == "--sound":
        starts = [s for s in sound_streams(rom, int(sys.argv[3], 0)) if rom[s] != 0x17]
        out = sys.argv[4]
    else:
        out, starts = sys.argv[2], [int(word, 16) for word in sys.argv[3:]]
    tracks, tempos = [], []
    for start in starts:
        notes, tempo, units, looped = play(rom, start)
        tracks.append(notes)
        tempos += tempo
        print(f"0x{start:04X}: {len(notes)} notes, {units} units, {'loops' if looped else 'ends'}")
    open(out, "wb").write(midi_file(tracks, tempos))


if __name__ == "__main__":
    main()
