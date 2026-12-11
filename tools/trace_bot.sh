#!/bin/bash
# usage: tools/trace_bot.sh NAME BOT_CHAR SECONDS
# Runs the bot under MAME with execution traces; writes traces/NAME.txt (68000),
# traces/z80/NAME.txt (Z80 sound CPU) and build/mame/inp/NAME.inp
# env: CPUS (default "maincpu audiocpu"), SCRIPT (autoboot script, default bot/bot.lua),
#      CFG (MAME ffight.cfg with DIP switch settings, e.g. bot/cfg/test_mode.cfg),
#      TRACE_FROM_FRAME (start the traces at this video frame; the run before it is untraced and fast)
set -e
cd "$(dirname "$0")/.."
N=$1; C=$2; T=$3
CPUS=${CPUS:-maincpu audiocpu}
SCRIPT=${SCRIPT:-bot/bot.lua}
MAME=${MAME:-$(command -v mame || echo /usr/games/mame)}
[ build/collect_pcs -nt tools/collect_pcs.c ] || { mkdir -p build; gcc -O2 -o build/collect_pcs tools/collect_pcs.c; }
W=build/mame/run_$N; mkdir -p $W build/mame/inp traces/z80
if [ -n "${CFG:-}" ]; then mkdir -p $W/cfg; cp "$CFG" $W/cfg/ffight.cfg; fi
traces=
for cpu in $CPUS; do
  case $cpu in
    maincpu)  out=traces/$N.txt; digits=6 ;;
    audiocpu) out=traces/z80/$N.txt; digits=4 ;;
    *) echo "unknown cpu $cpu"; exit 1 ;;
  esac
  traces="$traces trace $W/$cpu.fifo,$cpu,noloop;"
  [ -p $W/$cpu.fifo ] || mkfifo $W/$cpu.fifo
  build/collect_pcs $W/$cpu.fifo $out $digits > $W/collect_$cpu.log &
done
if [ -n "${TRACE_FROM_FRAME:-}" ]; then
  # irq2_vblank (0x00053E) runs once a frame: the first time it runs at that frame the traces start
  # (debugger numbers are hex, # marks decimal)
  printf 'bpset 53e,frame>=#%d,{%s bpclear 1; g}\ngo\n' "$TRACE_FROM_FRAME" "$traces" > $W/trace.cmd
else
  printf '%s\ngo\n' "$traces" | tr ';' '\n' | sed 's/^ //' > $W/trace.cmd
fi
BOT_CHAR=$C BOT_SNAP=120 SDL_VIDEODRIVER=offscreen QT_QPA_PLATFORM=offscreen "$MAME" ffight -rompath rom -debug -debugger qt \
  -debugscript $W/trace.cmd -autoboot_script $SCRIPT -video none -sound none -nothrottle -skip_gameinfo \
  -seconds_to_run $T -record $N.inp -input_directory build/mame/inp -snapshot_directory $W/snap \
  -cfg_directory $W/cfg -nvram_directory $W/nvram > $W/mame.log 2>&1
# a collector whose trace never started still waits for a writer: open and close each fifo once
for cpu in $CPUS; do : 3<>"$W/$cpu.fifo"; done
wait
for cpu in $CPUS; do echo "$N $cpu: $(cat $W/collect_$cpu.log)"; done
grep Average $W/mame.log
