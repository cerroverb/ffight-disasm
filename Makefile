# Build and verify. The build reads only src/; the ROM is used by tools/gen.py and the verifier never needs it.
CROSS  ?= m68k-linux-gnu-
export CROSS
AS      = $(CROSS)as -m68000 --register-prefix-optional
LD      = $(CROSS)ld
OBJCOPY = $(CROSS)objcopy
CROSS_Z80 ?= z80-unknown-coff-

all: verify

build/ffight.o: src/ffight.s
	@mkdir -p build
	$(AS) -al=build/ffight.lst -o $@ $<

build/ffight.bin: build/ffight.o
	$(LD) -n -Ttext=0 -e 0 -o build/ffight.elf $<
	$(OBJCOPY) -O binary -j .text build/ffight.elf $@

build/audio.bin: src/audio.s
	@mkdir -p build
	$(CROSS_Z80)as -al=build/audio.lst -o build/audio.o $<
	$(CROSS_Z80)objcopy -O binary build/audio.o $@

verify: build/ffight.bin build/audio.bin
	python3 -I verify/verify_maincpu.py build/ffight.bin
	python3 -I verify/check_coverage.py build/ffight.lst traces/*.txt
	python3 -I verify/verify_audiocpu.py build/audio.bin
	python3 -I verify/check_coverage.py --z80 build/audio.lst traces/z80/*.txt

clean:
	rm -rf build/ffight.* build/audio.*

.PHONY: all verify clean
