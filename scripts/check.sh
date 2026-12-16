#!/bin/bash
# Rebuilds the source from rom/ffight.zip and runs every check; exits non-zero on the first failure.
# Run it after each change: a change is only good when this passes. It does not commit or push.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f rom/ffight.zip ] || { echo "rom/ffight.zip is missing (see README)"; exit 1; }
python3 tools/combine_rom.py rom/ffight.zip rom/maincpu.bin
python3 -c "import zipfile; open('rom/audio.bin','wb').write(zipfile.ZipFile('rom/ffight.zip').read('ff_09.12b'))"
python3 tools/gen.py rom/maincpu.bin src/ffight.s | tail -1
python3 tools/genz80.py rom/audio.bin src/audio.s | tail -1
out=$(make verify 2>&1) || { echo "$out"; echo "FAIL: make verify"; exit 1; }
echo "$out" | grep -E '^(OK|FAIL)|NOT covered'
[ "$(echo "$out" | grep -c '^OK ')" -eq 6 ] || { echo "FAIL: not all six chips are OK"; exit 1; }
[ "$(echo "$out" | grep -c 'NOT covered by an instruction (FAIL): 0')" -eq 2 ] || { echo "FAIL: code coverage"; exit 1; }
mut=$(./verify/mutation_test.sh 2>&1 | tail -1)
echo "$mut"
echo "$mut" | grep -q 'caught 7 of 7 mutations, problems: 0' || { echo "FAIL: mutation test"; exit 1; }
echo "all checks passed"
