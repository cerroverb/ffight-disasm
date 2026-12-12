#!/usr/bin/env python3
"""List every sound command of the game: what it plays and which 68000 routines send it.

usage: sound_catalog.py ROMSET.zip AUDIO.BIN FFIGHT.S > build/sound_catalog.txt
       sound_catalog.py ROMSET.zip --wav DIR      every sample as DIR/sample_NN.wav, decoded by ffmpeg
                                                  (its adpcm_ima_oki decoder: OKI/Dialogic ADPCM)

For each entry of sound_table (src/audio.s): a sample sound (OKI sample number, with its place and length
in the sample ROM) or a piece with channels (the samples its OKI channels 8 to 11 select with command
0x08), and the places of the 68000 source (the last label before the instruction) that load the number into d0 right before a branch or call
to a sound routine, or that call a wrapper whose name ends in the number (obj_sound_3d, sound_put_5f).
The sample ROM is ff_18.11c followed by ff_19.12c. Its header has 8 bytes per sample number: start and
end address, 3 bytes each (layout as read by MAME's okim6295 device). A sample byte holds two 4-bit ADPCM
samples; the length in seconds assumes 7575.76 samples a second (1 MHz clock, pin 7 high: the setting of
MAME's CPS1 driver, not checked on hardware here)."""
import os, re, subprocess, sys, zipfile

ARGS = [0, 0, 0, 0, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 3, 3, 3, 3, 3, 3, 3, 3, 2, 0, 1, 1]
RATE = 1000000 / 132
SOUND_ROUTINES = ("sound_play", "sound_play_not_demo", "obj_sound", "sound_queue_put")

romset = zipfile.ZipFile(sys.argv[1])
oki = romset.read("ff_18.11c") + romset.read("ff_19.12c")
if sys.argv[2] == "--wav":
    os.makedirs(sys.argv[3], exist_ok=True)
    for number in range(1, 128):
        entry = oki[8 * number:8 * number + 6]
        start, end = int.from_bytes(entry[:3], "big") & 0x3ffff, int.from_bytes(entry[3:], "big") & 0x3ffff
        if end > start:
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "u8", "-c:a", "adpcm_ima_oki", "-ar", str(round(RATE)), "-ac", "1",
                            "-i", "-", os.path.join(sys.argv[3], f"sample_{number:02x}.wav")],
                           input=oki[start:end + 1], check=True)
    sys.exit()
rom = open(sys.argv[2], "rb").read()
source = open(sys.argv[3]).read().split("\n")


def sample(number):
    entry = oki[8 * number:8 * number + 6]
    start, end = int.from_bytes(entry[:3], "big") & 0x3ffff, int.from_bytes(entry[3:], "big") & 0x3ffff
    if end <= start:
        return f"sample 0x{number:02x} (no data)"
    return f"sample 0x{number:02x} (0x{start:05X}-0x{end:05X}, {(end - start + 1) * 2 / RATE:.2f} s)"


def channel_samples(start):
    """Sample numbers that command 0x08 selects in the channel data from start (jumps followed)."""
    numbers, seen, work = [], set(), [start]
    while work:
        a = work.pop()
        while a not in seen:
            seen.add(a)
            b = rom[a]
            if b >= 0x20:
                a += 1
                continue
            n = 1 + ARGS[b]
            if b == 8 and rom[a + 1] not in numbers:
                numbers.append(rom[a + 1])
            if 0x0e <= b <= 0x16:
                work.append(rom[a + n - 2] << 8 | rom[a + n - 1])
            if b in (0x16, 0x17):
                break
            a += n
    return numbers


# routines of the 68000 source that send each number
senders = {}
routine = None
for i, line in enumerate(source):
    label = re.match(r"([A-Za-z_]\w*):", line)
    if label and not re.search(r"_(loop|skip|ret|entry|part|sub)(_\d+)?$", label.group(1)):
        routine = label.group(1)
    loaded = re.fullmatch(r"\tmove\.w\t#0x([0-9a-f]+),d0", line)
    if loaded and i + 1 < len(source):
        target = re.search(r"\t(?:jmp|jsr|bra|bsr)(?:\.[sw])?\t\(?(\w+)\)?", source[i + 1])
        if target and target.group(1) in SOUND_ROUTINES:
            senders.setdefault(int(loaded.group(1), 16), set()).add(routine)
    wrapper = re.search(r"\t(?:jmp|jsr|bra|bsr)(?:\.[sw])?\t\(?((?:obj_sound|sound_put)_([0-9a-f]{2}))\)?", line)
    if wrapper and routine != wrapper.group(1):
        senders.setdefault(int(wrapper.group(2), 16), set()).add(routine)

for number in range(rom[0x1000]):
    header = rom[0x1003 + 2 * number] << 8 | rom[0x1004 + 2 * number]
    if not header:
        what = "none"
    elif rom[header] & 0x80:
        what = f"{sample(rom[header + 1])}, OKI voice bits 0x{rom[header + 3]:02x}, priority {rom[header + 4]}"
    else:
        pointers = [rom[header + 1 + 2 * c] << 8 | rom[header + 2 + 2 * c] for c in range(12)]
        fm = sum(1 for p in pointers[:8] if rom[p] != 0x17)
        drums = [n for p in pointers[8:] if rom[p] != 0x17 for n in channel_samples(p)]
        what = f"piece with {fm} YM2151 channels" + (", priority %d" % rom[header] if rom[header] else ", channel set B")
        if drums:
            what += "; samples of its OKI channels: " + ", ".join(sample(n) for n in dict.fromkeys(drums))
    print(f"sound 0x{number:02x}: {what}")
    for name in sorted(senders.get(number, [])):
        print(f"    sent by {name}")
others = sorted(n for n in senders if n >= rom[0x1000])
print("numbers sent that are not in sound_table (commands of sound_command_system, 0xf0 and up, and others): "
      + ", ".join(f"0x{n:02x}" for n in others))
