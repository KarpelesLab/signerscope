# Board RF layout in openEMS: rev 0.2 against rev 0.3

> Status: **simulation, not yet confirmed on the bench.** It points at the detector's INLO decoupling,
> not the synthesizer's RFOUTA- termination, as the cause of the rev 0.2 notch near 1.4 GHz, and it
> shows rev 0.3 without it.

Rev 0.2 has a 12-15 dB notch around 1.4 GHz on every board. Rev 0.3 moves every part round U2 (ADF4351)
and U3 (AD8318) to its pin, on the theory that the long traces of rev 0.2 resonate. This page checks
that theory with a 3D FDTD model ([openEMS](https://openems.de)) of the copper of both boards.

![rev 0.2 against rev 0.3](img/board_em_compare.png)

## What changed between the layouts

![rev 0.2 against rev 0.3: the RF stubs](img/rev02_vs_rev03_stubs.png)

Red is the stub that was long in rev 0.2: INLO to its decoupling C22 (22 mm, now 1.6 mm) and
RFOUTA- to its termination C4/R6 (45 mm, now 5.9 mm). RFOUTA+ to C3 is the 50 ohm line itself.

## Results

| block | rev 0.2 (as built, `1d36dfe`) | rev 0.3 |
|---|---|---|
| **Detector**: \|V(INHI) - V(INLO)\| from the cell | **notch 19-28 dB deep at 1.47 GHz** (1.53 GHz on the finer mesh) | flat, -12.5 to -8.9 dB, no notch |
| Source A: power into the cell | smooth, -29.1 to -25.4 dBm (1 mA differential), ripple < 0.5 dB above 1.9 GHz | smooth, -29.0 to -26.6 dBm |
| Source B: power into J5 | -19.0 to -16.7 dBm, one sharp dip at 2.3 GHz | broad hump, -18.2 to -12.4 dBm (peak 1.9 GHz) |

**The detector is the cause.** In rev 0.2, INLO reaches its 1 nF decoupling (C22) through 22 mm of
trace. That trace and the pin's capacitance resonate: INLO's voltage rises above INHI's near 1.2 GHz,
and near 1.47 GHz it equals INHI in amplitude and phase, so the AD8318's differential input sees
almost nothing. In rev 0.3, C22 is 1.6 mm from the pin and INLO stays at least 25 dB below INHI up to
1.5 GHz.

The notch's frequency depends mainly on INLO's capacitance to ground inside the chip, which is not
known (`C_CM` in `sim/pcb_post.py`): 1.67 GHz with none, 1.47 GHz with 0.3 pF, 1.17 GHz with 1 pF.
The measured 1.4 GHz fits about 0.4 pF. The depth is barely affected by the input resistance (300 ohm
to 3 kohm). Rev 0.3 shows no notch for any of these values.

**The source is not.** RFOUTA- in rev 0.2 reaches its termination through 45 mm of trace, but the
trace is loaded by 50 ohm at both ends (R6 to the rail, C4 + R7 to ground), so it can't ring hard
enough to cut the output: the pin sees a smooth 30-60 ohm. Rev 0.3 is smoother still (RFOUTA- sees
28-46 ohm).

**Why "a NanoVNA driving the detector directly shows no deep notch" doesn't contradict it.** The notch is
a cancellation between INHI and INLO inside the AD8318. The detector's input impedance stays smooth
(S11 about -16 dB at 1.4 GHz in the model), so a reflection measurement can't see it. Only the
AD8318's output can. If that test read the AD8318 while a NanoVNA was the source, the model and the
test disagree, and the test wins. How the 2026-11-17 test was wired and what it read was not recorded, so it
needs repeating: NanoVNA CH0 as a CW source into the detector's input (RX_A), the board's `adc`
command reading the AD8318, stepping across 1.2-1.7 GHz. The model predicts a dip of 15 dB or more
near 1.4 GHz on rev 0.2.

**Output B is a usable reference.** J5 has no notch on either board, so with the bring-up firmware's
`out b` (fixed in this commit: AUX output enable is DB8, not DB9) J5 shows whether the synthesizer's
own output is flat.

## Model

- `sim/pcb_export.py` (KiCad's Python) cuts a window out of the board: the copper of all four
  layers (filled zones, tracks, pads), the vias, and every footprint with its pads and value. Windows:
  x 140-218, y 40-80 mm (source) and y 220-260 mm (detector).
- `sim/pcb_openems.py` builds the model: every layer a PEC sheet, vias PEC cylinders, JLC04161H-7628
  as FR4 (er 4.4, tan d 0.02), air 4 mm above and below, PML on the four sides (planes and tracks run
  into it, as if the board continued), 0.1 mm mesh with 0.0625 mm over U2 and U3: 12.5-12.8 M cells.
- Each R, C and ferrite bead is a series RLC 0.3 mm above its pads on PEC posts, like the real part.
  An element drawn on the copper layer shorts to any pour that runs between its pads, which rev 0.3
  has under several parts. Package ESL: 0.45 nH (0402), 0.65 nH (0603), 0.85 nH (0805), of which the
  posts give about 0.3 nH. Capacitors of 10 nF and more are ESR + ESL only. Ferrite beads are 600 ohm.
- The chips are not modelled. Their RF pins are 50 ohm ports to the exposed pad; every other pin is
  open. The cell is a 50 ohm port across the landing line's 1 mm gap, at the end where the ramp is
  soldered; J5 is a port from its centre pad to the ground plane.
- `sim/pcb_post.py` turns the S matrices into what the chips see. The ADF4351 is a differential current
  source (+I, -I) with 0.5 pF per pin. The AD8318 is R_IN || 0.5 pF across INHI-INLO with C_CM to
  ground on each pin; the cell drives it from 50 ohm.

Checks: on a test line, a 49.9 ohm element gives S11 -9.6 dB and S21 -3.5 dB (ideal -9.54/-3.52) with a
ground strip under it. On the board, RFA+ sees 24.6 ohm at 300 MHz (R5 against the 10 dB pad: 25 ohm),
and the cell gets -13.3 dB from port 1 (hand calculation -13.2 dB). The S matrices are reciprocal to
within 0.009 and passive. On a 0.07 mm mesh (23 M cells) the rev 0.2 notch moves from 1.47 to 1.53 GHz
and from 19.5 to 18.9 dB; rev 0.3 is unchanged (`sim/results/board_em/fine_mesh/`).

Not modelled: the chips' internals (supply rejection, output saturation, the real input network), the
cell itself (ruled out on the bench), the shield cans, and copper thickness.

## Running

openEMS v0.37 or later, built from [openEMS-Project](https://github.com/thliebig/openEMS-Project) with
its Python modules into `.venv` (`./update_openEMS.sh ~/opt/openEMS --disable-GUI --python` with the
venv active; no VTK needed). Then:

```sh
sh sim/board_em.sh            # exports both revisions, runs 18 excitations, plots; ~2 h on an M5 Max GPU
.venv/bin/python sim/pcb_post.py sim/results/board_em   # re-plot from the saved S matrices
```

Each excitation is 3-6 minutes on the GPU engine (about 5 Gcell/s).
