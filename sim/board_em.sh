#!/bin/sh
# openEMS comparison of the integrated board's RF blocks, rev 0.2 (as built) against rev 0.3.
# See docs/board_em.md. Needs KiCad 10 (pcbnew), and openEMS with its Python modules in .venv.
#   sh sim/board_em.sh [OUTDIR]      (default sim/results/board_em; ~2 h on an M5 Max GPU)
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=${1:-$ROOT/sim/results/board_em}
KPY=${KICAD_PYTHON:-/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3}
PY=$ROOT/.venv/bin/python
TMP=$(mktemp -d)
mkdir -p "$OUT"
cd "$ROOT"
git show 1d36dfe:hardware/integrated/integrated.kicad_pcb > "$TMP/r02.kicad_pcb"   # the boards JLC built
cp hardware/integrated/integrated.kicad_pcb "$TMP/r03.kicad_pcb"
for r in r02 r03; do
    "$KPY" sim/pcb_export.py "$TMP/$r.kicad_pcb" 140 40 218 80 "$TMP/${r}_src.json"
    "$KPY" sim/pcb_export.py "$TMP/$r.kicad_pcb" 140 220 218 260 "$TMP/${r}_det.json"
done
for c in srcA det srcB; do
    for r in r02 r03; do
        j=src; [ $c = det ] && j=det
        "$PY" sim/pcb_openems.py "$TMP/${r}_$j.json" $c "$OUT/${r}_$c" --engine "${ENGINE:-gpu}"
        rm -rf "$OUT/${r}_$c"/run*
    done
done
"$PY" sim/pcb_post.py "$OUT"
rm -rf "$TMP"
