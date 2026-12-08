#!/usr/bin/env python3
"""openEMS model of the integrated board's RF blocks, from sim/pcb_export.py's JSON.

    .venv/bin/python sim/pcb_openems.py board.json CONFIG OUTDIR [--res 0.1] [--engine gpu] [--setup-only]

CONFIG picks the ports (see CONFIGS). Each port is excited in turn and the full S matrix is written to
OUTDIR/s.npz (and a Touchstone file). Every copper layer is a PEC sheet, vias are PEC cylinders, the
stack-up is JLC04161H-7628 (FR4, er 4.4, tan d 0.02), and each R, C and ferrite bead in the window is a
lumped series RLC with its package inductance. The chips are not modelled: their RF pins are ports, and
every other pin is left open. sim/pcb_post.py turns the S matrix into what the chips see.
"""
import argparse
import json
import os
import re

import numpy as np
from CSXCAD import ContinuousStructure
from CSXCAD.SmoothMeshLines import SmoothMeshLines
from openEMS import openEMS
from openEMS.physical_constants import EPS0

UNIT = 1e-3
# z of each copper layer, mm (B.Cu at 0: the parts side, which hangs underneath)
Z = {'B.Cu': 0.0, 'In2.Cu': 0.2104, 'In1.Cu': 0.2104 + 1.065, 'F.Cu': 0.2104 * 2 + 1.065}
ER, TAND, F_LOSS = 4.4, 0.02, 1.5e9
F0, FC = 1.5e9, 1.3e9          # Gaussian excitation: 0.2-2.8 GHz
FREQ = np.linspace(0.3e9, 2.7e9, 961)

# ports: (name, kind, args). 'pin': chip pin to its exposed pad. 'cell': landing line end to the slot edge.
# 'ufl': U.FL centre pin up to the In2 ground plane.
CONFIGS = {
    'srcA': [('RFA+', 'pin', ('U2', '12')), ('RFA-', 'pin', ('U2', '13')),
             ('CELL1', 'cell', (151.5, 152.5, 55.7, 56.7))],
    'srcB': [('RFB+', 'pin', ('U2', '14')), ('RFB-', 'pin', ('U2', '15')), ('J5', 'ufl', ('J5',))],
    'det': [('CELL2', 'cell', (151.5, 152.5, 243.3, 244.3)), ('INHI', 'pin', ('U3', '14')),
            ('INLO', 'pin', ('U3', '15'))],
}
EXPOSED_PAD = {'U2': '33', 'U3': '17'}
REFINE = {'U2': 0.0625, 'U3': 0.0625}   # finer mesh over these packages (pin pitch 0.5/0.65 mm)


def value(v):
    m = re.fullmatch(r'([0-9.]+)\s*([pnumkKR]?)', v.strip())
    if not m:
        return None
    mul = {'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'm': 1e-3, 'k': 1e3, 'K': 1e3, 'R': 1, '': 1}[m.group(2)]
    return float(m.group(1)) * mul


def size_code(fp):
    for s in ('0201', '0402', '0603', '0805', '1206'):
        if s in fp:
            return s
    return '0603'


ESL = {'0201': 0.3e-9, '0402': 0.45e-9, '0603': 0.65e-9, '0805': 0.85e-9, '1206': 1.1e-9}
# Parts sit H above the copper, on PEC posts the size of their pads, with the lumped element across the
# top: an element drawn on the copper layer itself would short to any pour that runs between its pads.
# The posts and the gap already give about 0.3 nH, so the element adds only the rest of the package ESL.
H = 0.3
L_GEOM = 0.3e-9


def part_model(f):
    """(R, L, C) of a 2-pad part as a series RLC, None to skip it, 'short' for a 0 ohm link."""
    ref, v = f['ref'], f['value']
    if f['dnp'] or v.upper() == 'DNP' or len(f['pads']) != 2:
        return None
    esl = max(ESL[size_code(f['fp'])] - L_GEOM, 0.05e-9)
    if ref.startswith('FB'):
        return (600.0, esl, None)          # 600R at 100 MHz; mostly resistive in the GHz range
    x = value(v)
    if x is None:
        return None
    if ref.startswith('C'):
        esr = 0.005 if x >= 1e-6 else 0.03 if x >= 1e-8 else 0.1
        # 10 nF and up: only ESR and ESL matter above 300 MHz (100 nF is 0.5 ohm at 3 GHz), and a real
        # capacitor would hold charge for milliseconds, so the simulation would never end
        return (esr, esl, None) if x >= 1e-8 else (esr, esl, x)
    if ref[0] in 'RL':
        return 'short' if x == 0 else (x, esl, None)
    return None


def pad(fps, ref, num):
    for f in fps:
        if f['ref'] == ref:
            for p in f['pads']:
                if p['num'] == num:
                    return p
    raise KeyError((ref, num))


def gap_box(a, b, width=None, z=0.0):
    """Flat box at height z between the facing edges of pad bboxes a and b, along the axis joining them."""
    ax, ay = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    bx, by = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    if abs(bx - ax) >= abs(by - ay):
        d = 0
        lo, hi = (a[2], b[0]) if bx > ax else (b[2], a[0])
        w = width if width else min(a[3] - a[1], b[3] - b[1])
        c = (ay + by) / 2 if abs(ay - by) < w / 2 else ay
        return d, [lo, c - w / 2, z], [hi, c + w / 2, z]
    d = 1
    lo, hi = (a[3], b[1]) if by > ay else (b[3], a[1])
    w = width if width else min(a[2] - a[0], b[2] - b[0])
    c = (ax + bx) / 2 if abs(ax - bx) < w / 2 else ax
    return d, [c - w / 2, lo, z], [c + w / 2, hi, z]


def pin_port_box(fps, ref, num):
    """From the pin pad's centre to the facing edge of the exposed pad, as wide as the pin pad."""
    p = pad(fps, ref, num)['bbox']
    ep = pad(fps, ref, EXPOSED_PAD[ref])['bbox']
    pcx, pcy = (p[0] + p[2]) / 2, (p[1] + p[3]) / 2
    ecx, ecy = (ep[0] + ep[2]) / 2, (ep[1] + ep[3]) / 2
    if abs(pcx - ecx) > abs(pcy - ecy):          # pin on the left/right side: port along x
        w = p[3] - p[1]
        hi = ep[0] if pcx < ecx else ep[2]
        return 0, [pcx, pcy - w / 2, 0], [hi, pcy + w / 2, 0]
    w = p[2] - p[0]
    hi = ep[1] if pcy < ecy else ep[3]
    return 1, [pcx - w / 2, pcy, 0], [pcx + w / 2, hi, 0]


def ufl_port_box(fps, ref):
    """Vertical port from the U.FL centre pad up to the In2 ground plane (its shell is grounded to the board)."""
    f = next(f for f in fps if f['ref'] == ref)
    sig = next(p for p in f['pads'] if p['num'] == '1')
    x, y = sig['x'], sig['y']
    return 2, [x - 0.2, y - 0.2, Z['B.Cu']], [x + 0.2, y + 0.2, Z['In2.Cu']]


def build(d, cfg, res, excite):
    x0, y0, x1, y1 = d['window']
    fdtd = openEMS(EndCriteria=1e-4, NrTS=300000)   # 300k steps = 40 ns
    fdtd.SetGaussExcite(F0, FC)
    fdtd.SetBoundaryCond(['PML_8'] * 4 + ['MUR', 'MUR'])
    csx = ContinuousStructure()
    fdtd.SetCSX(csx)
    mesh = csx.GetGrid()
    mesh.SetDeltaUnit(UNIT)

    # mesh: res everywhere in the window, finer over the chips
    fps = d['footprints']
    xl, yl = [x0, x1], [y0, y1]
    for f in fps:
        if f['ref'] in REFINE:
            r = REFINE[f['ref']]
            bb = [min(p['bbox'][0] for p in f['pads']) - 0.5, min(p['bbox'][1] for p in f['pads']) - 0.5,
                  max(p['bbox'][2] for p in f['pads']) + 0.5, max(p['bbox'][3] for p in f['pads']) + 0.5]
            xl += list(np.arange(bb[0], bb[2] + r / 2, r))
            yl += list(np.arange(bb[1], bb[3] + r / 2, r))
    xl = SmoothMeshLines(sorted(set(np.round(xl, 4))), res, 1.3)
    yl = SmoothMeshLines(sorted(set(np.round(yl, 4))), res, 1.3)
    zt = Z['F.Cu']
    zl = list(np.linspace(0, Z['In2.Cu'], 4)) + list(np.linspace(Z['In2.Cu'], Z['In1.Cu'], 7)) + \
        list(np.linspace(Z['In1.Cu'], zt, 4))
    zl = SmoothMeshLines(sorted(set(np.round(zl + [-H, -H / 2, -4.0, zt + 4.0], 5))), 0.6, 1.4)
    mesh.AddLine('x', xl)
    mesh.AddLine('y', yl)
    mesh.AddLine('z', zl)

    kappa = 2 * np.pi * F_LOSS * EPS0 * ER * TAND
    fr4 = csx.AddMaterial('FR4', epsilon=ER, kappa=kappa)
    fr4.AddBox([x0 - 1, y0 - 1, 0], [x1 + 1, y1 + 1, zt], priority=1)

    cu = csx.AddMetal('copper')
    for lname, polys in d['copper'].items():
        for o in polys:
            pts = np.array(o).T
            cu.AddPolygon(pts, norm_dir='z', elevation=Z[lname], priority=10)
    for v in d['vias']:
        cu.AddCylinder([v['x'], v['y'], 0], [v['x'], v['y'], zt], max(v['drill'], 0.2) / 2, priority=10)

    nparts = 0
    for f in fps:
        m = part_model(f)
        if m is None:
            continue
        a, b = f['pads'][0]['bbox'], f['pads'][1]['bbox']
        for bb in (a, b):
            cu.AddBox([bb[0], bb[1], -H], [bb[2], bb[3], 0], priority=10)
        dirn, start, stop = gap_box(a, b, z=-H)
        if m == 'short':
            cu.AddBox(start, stop, priority=10)
            continue
        R, L, C = m
        kw = {'R': R, 'L': L}
        if C is not None:
            kw['C'] = C
        le = csx.AddLumpedElement('LE_' + f['ref'], ny=dirn, caps=False, LEtype=1, **kw)
        le.AddBox(start, stop, priority=5)
        nparts += 1

    ports = []
    for i, (name, kind, args) in enumerate(CONFIGS[cfg]):
        if kind == 'pin':
            dirn, start, stop = pin_port_box(fps, *args)
        elif kind == 'ufl':
            dirn, start, stop = ufl_port_box(fps, *args)
        else:
            xa, xb, ya, yb = args
            dirn, start, stop = 0, [xa, ya, Z['F.Cu']], [xb, yb, Z['F.Cu']]
        ports.append(fdtd.AddLumpedPort(i + 1, 50, start, stop, 'xyz'[dirn], excite=1 if i == excite else 0,
                                        priority=20))
    return fdtd, csx, ports, nparts, (len(xl), len(yl), len(zl))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('json')
    ap.add_argument('config', choices=sorted(CONFIGS))
    ap.add_argument('outdir')
    ap.add_argument('--res', type=float, default=0.1)
    ap.add_argument('--engine', default=None)
    ap.add_argument('--setup-only', action='store_true')
    ap.add_argument('--only', type=int, default=None, help='excite only this port (1-based)')
    a = ap.parse_args()
    d = json.load(open(a.json))
    n = len(CONFIGS[a.config])
    os.makedirs(a.outdir, exist_ok=True)
    S = np.zeros((n, n, len(FREQ)), complex)
    done = np.zeros(n, bool)
    if os.path.exists(os.path.join(a.outdir, 's.npz')):
        z = np.load(os.path.join(a.outdir, 's.npz'))
        S, done = z['S'], z['done']
    for j in range(n):
        if done[j] or (a.only and j + 1 != a.only):
            continue
        fdtd, csx, ports, nparts, cells = build(d, a.config, a.res, j)
        run = os.path.join(a.outdir, 'run%d' % (j + 1))
        print('%s port %d: %d lumped parts, mesh %s = %.1f M cells' % (a.config, j + 1, nparts, cells,
              np.prod(cells) / 1e6), flush=True)
        kw = {'verbose': 1}
        if a.engine:
            kw['engine'] = a.engine
        fdtd.Run(run, cleanup=True, setup_only=a.setup_only, **kw)
        if a.setup_only:
            return
        for p in ports:
            p.CalcPort(run, FREQ, ref_impedance=50)
        for i, p in enumerate(ports):
            S[i, j] = p.uf_ref / ports[j].uf_inc
        done[j] = True
        np.savez(os.path.join(a.outdir, 's.npz'), S=S, f=FREQ, done=done,
                 names=[c[0] for c in CONFIGS[a.config]])
    if done.all():
        with open(os.path.join(a.outdir, 's.s%dp' % n), 'w') as fh:
            fh.write('! %s %s\n# Hz S RI R 50\n' % (a.json, a.config))
            for k, f in enumerate(FREQ):
                row = ' '.join('%.6e %.6e' % (S[i, j, k].real, S[i, j, k].imag)
                               for i in range(n) for j in range(n))
                fh.write('%.6e %s\n' % (f, row))
    print('done', a.outdir, done)


if __name__ == '__main__':
    main()
