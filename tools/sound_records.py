#!/usr/bin/env python3
"""The unread records of the sound ROM (0x6B50 to 0x6F88) under the reading of NOTES.md: list them, or
write each as a MIDI file.

usage: sound_records.py AUDIO.BIN              the records split into their parts
       sound_records.py AUDIO.BIN --midi DIR   DIR/record_XXXX.mid for each record

The reading (a guess that splits these bytes with none left over; no code reads them): a record is a
number byte, segments and 0x00. A segment is a byte 0xff, 0xf0 or 0x0f, a command (0x02; 0x03 with a count
and the address of an earlier segment to repeat from; 0x06 with one more byte), a byte for how long the
notes sound, a byte for the time to the next segment, a voice mask and one entry per voice of the mask.
An entry is a flag byte, a byte for each set bit 0 to 4 (instrument, output side, volume, a value of
unknown meaning, a pitch offset) and a note byte.
For the MIDI file each record is turned into channel data of the sound program in use (a copy of the ROM
image in memory gets it at 0x0BA0) and written by tools/sound_midi.py. The note byte is taken as the note
value of that program, a repeat is played at most three more times, and one time unit is two updates of
a channel set (1/31 second): the speed is not in the data, this one was chosen by ear."""
import os, sys
import sound_midi

START, END, PLACE, TEMPO = 0x6B50, 0x6F89, 0x0BA0, 0x80
LENGTHS = {3: (1, 0), 6: (2, 0), 12: (3, 0), 24: (4, 0), 48: (5, 0), 96: (6, 0), 192: (7, 0),
           2: (1, 1), 4: (2, 1), 8: (3, 1), 16: (4, 1), 32: (5, 1), 64: (6, 1), 128: (7, 1)}     # units: (length index, mode bit 5)


def record(rom, a):
    """(address after the record, number byte, segments)."""
    p, segments = a + 1, []
    while rom[p]:
        segment = {"at": p, "set": rom[p], "command": rom[p + 1]}
        if segment["set"] not in (0xff, 0xf0, 0x0f) or segment["command"] not in (2, 3, 6):
            sys.exit(f"0x{p:04x}: the bytes do not follow the reading")
        p += 2
        if segment["command"] == 3:
            segment["repeat"] = (rom[p], rom[p + 1] << 8 | rom[p + 2])
            p += 3
        segment["sound"] = rom[p]
        if segment["command"] == 6:
            segment["extra"] = rom[p + 1]
            p += 1
        segment["step"], segment["mask"], segment["entries"] = rom[p + 1], rom[p + 2], []
        p += 3
        for _ in range(bin(segment["mask"]).count("1")):
            count = bin(rom[p] & 0x1f).count("1")
            segment["entries"].append((rom[p], list(rom[p + 1:p + 1 + count]), rom[p + 1 + count]))
            p += count + 2
        segments.append(segment)
    return p + 1, rom[a], segments


def channel_data(segments):
    """One list of channel data bytes per voice of the record."""
    order = []
    for i, segment in enumerate(segments):
        order.append(segment)
        target = [k for k, s in enumerate(segments) if "repeat" in segment and s["at"] == segment["repeat"][1]]
        if target:
            order += segments[target[0]:i + 1] * min(max(segment["repeat"][0], 1), 3)
    voices = sorted({bit for s in order for bit in range(8) if s["mask"] >> bit & 1})
    streams = []
    for number, voice in enumerate(voices):
        out, mode = ([0x05, TEMPO >> 8, TEMPO & 0xff] if number == 0 else []) + [0x08, 0x22, 0x07, 0x7a, 0x18, 0xc0], 0
        for segment in order:
            left, pieces = max(2, segment["step"]), []
            while left >= 2:
                pieces.append(max(n for n in LENGTHS if n <= left and left - n != 1))
                left -= pieces[-1]
            bits = [bit for bit in range(8) if segment["mask"] >> bit & 1]
            entry = segment["entries"][bits.index(voice)] if voice in bits else None
            for k, units in enumerate(pieces):
                index, table = LENGTHS[units]
                if table != mode:
                    out.append(0x00)
                    mode = table
                if entry is None or k or entry[2] in (0, 0xff):
                    out.append(index << 5)                  # a rest
                    continue
                flag, values, note = entry[0], list(entry[1]), entry[2]
                if flag & 1:
                    instrument = values.pop(0)
                    out += [0x08, instrument] if instrument < 100 else []
                if flag & 2:
                    out += [0x18, {0x80: 0x80, 0x40: 0x40}.get(values.pop(0), 0xc0)]
                if flag & 4:
                    out += [0x07, 0x70 + min(values.pop(0), 15)]
                if flag & 8:
                    values.pop(0)
                if flag & 16:
                    out += [0x0c, values.pop(0)]
                octave = min(7, (note - 1) // 12)
                out += [0x06, max(8, min(255, 256 * min(segment["sound"], units) // units)), 0x09, octave, index << 5 | note - 12 * octave]
        streams.append(out + [0x17])
    return streams


rom = open(sys.argv[1], "rb").read()
a = START
while a < END:
    end, number, segments = record(rom, a)
    if len(sys.argv) > 2 and segments:
        image, place, tracks, tempos = bytearray(rom), PLACE, [], []
        for stream in channel_data(segments):
            image[place:place + len(stream)] = bytes(stream)
            notes, tempo, units, looped = sound_midi.play(bytes(image), place)
            tracks.append(notes)
            tempos += tempo
            place += len(stream)
        os.makedirs(sys.argv[3], exist_ok=True)
        open(os.path.join(sys.argv[3], f"record_{a:04X}.mid"), "wb").write(sound_midi.midi_file(tracks, tempos))
    elif len(sys.argv) == 2:
        print(f"record 0x{a:04X}: number 0x{number:02x}")
        for s in segments:
            entries = " ".join("[%02x:%s>%02x]" % (f, " ".join("%02x" % v for v in values), note) for f, values, note in s["entries"])
            print(f"    set {s['set']:02x} command {s['command']:02x}"
                  + (" repeat %d from 0x%04X" % s["repeat"] if "repeat" in s else "") + (" extra %02x" % s["extra"] if "extra" in s else "")
                  + f" sound {s['sound']:02x} step {s['step']:02x} mask {s['mask']:02x} {entries}")
    a = end
