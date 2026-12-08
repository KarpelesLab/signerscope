#!/usr/bin/env python3
"""Turn sim/pcb_openems.py's S matrices into what the chips see, and plot rev 0.2 against rev 0.3.

    .venv/bin/python sim/pcb_post.py RESULTS_DIR

RESULTS_DIR holds <rev>_<config>/s.npz. For each config:

- srcA / srcB: the ADF4351 output is an open-collector differential pair, modelled as a current source
  (+I into the + pin, -I into the - pin) with C_PIN to ground on each pin. The output port (the cell, or
  J5) is loaded with 50 ohm. Plotted: power into that load, in dB relative to the rev 0.3 mean, and the
  impedance each output pin sees.
- det: the cell is a 50 ohm source at the landing line. The AD8318 input is R_IN || C_IN across
  INHI-INLO plus C_CM from each pin to ground; the log detector reads |V(INHI) - V(INLO)|.
"""
import glob
import os
import sys

import matplotlib
import numpy as np

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

Z0 = 50.0
C_PIN = 0.5e-12                 # ADF4351 RFOUT pin capacitance (assumed)
R_IN_SWEEP = (300.0, 1000.0, 3000.0)   # AD8318 differential input resistance (assumed range)
C_IN, C_CM = 0.5e-12, 0.3e-12


def notch(g, v, lo=0.6, hi=2.2, half=0.2):
    """Deepest dip below a +-half GHz running median, within lo..hi GHz: (depth dB, GHz)."""
    from scipy.ndimage import median_filter
    step = g[1] - g[0]
    base = median_filter(v, size=int(2 * half / step) | 1, mode='nearest')
    band = (g > lo) & (g < hi)
    d = (base - v)[band]
    k = np.argmax(d)
    return d[k], g[band][k]


def load(path):
    z = np.load(path)
    S, f = z['S'], z['f']
    n = S.shape[0]
    Zm = np.empty_like(S)
    eye = np.eye(n)
    for k in range(len(f)):
        s = S[:, :, k]
        Zm[:, :, k] = Z0 * (eye + s) @ np.linalg.inv(eye - s)
    return f, Zm, list(z['names'])


def solve(Zm, f, stamp, current):
    """Node voltages: Y = Z^-1 + stamp(w), V = Y^-1 I."""
    V = np.empty((Zm.shape[0], len(f)), complex)
    for k, fk in enumerate(f):
        w = 2 * np.pi * fk
        Y = np.linalg.inv(Zm[:, :, k]) + stamp(w)
        V[:, k] = np.linalg.solve(Y, current)
    return V


def source(f, Zm):
    def stamp(w):
        y = np.zeros((3, 3), complex)
        y[0, 0] = y[1, 1] = 1j * w * C_PIN
        y[2, 2] = 1 / Z0
        return y
    V = solve(Zm, f, stamp, np.array([1e-3, -1e-3, 0]))
    p = np.abs(V[2]) ** 2 / Z0
    return 10 * np.log10(p / 1e-3), V[0] / 1e-3, -V[1] / 1e-3


def detector(f, Zm, r_in):
    def stamp(w):
        y = np.zeros((3, 3), complex)
        y[0, 0] = 1 / Z0
        yd = 1 / r_in + 1j * w * C_IN
        y[1, 1] = y[2, 2] = yd + 1j * w * C_CM
        y[1, 2] = y[2, 1] = -yd
        return y
    V = solve(Zm, f, stamp, np.array([1.0 / Z0, 0, 0]))   # 1 V open-circuit source
    return 20 * np.log10(np.abs(V[1] - V[2])), V[1], V[2]


def main():
    root = sys.argv[1]
    runs = {}
    for p in sorted(glob.glob(os.path.join(root, '*_*', 's.npz'))):
        rev, cfg = os.path.basename(os.path.dirname(p)).split('_', 1)
        z = np.load(p)
        if z['done'].all():
            runs[(rev, cfg)] = load(p)
    if not runs:
        raise SystemExit('no finished runs in ' + root)
    cfgs = sorted({c for _, c in runs})
    revs = sorted({r for r, _ in runs})
    fig, axs = plt.subplots(len(cfgs), 2, figsize=(14, 4.2 * len(cfgs)), squeeze=False)
    summary = []
    for row, cfg in enumerate(cfgs):
        a0, a1 = axs[row]
        for rev in revs:
            if (rev, cfg) not in runs:
                continue
            f, Zm, names = runs[(rev, cfg)]
            g = f / 1e9
            if cfg.startswith('src'):
                p, zp, zn = source(f, Zm)
                a0.plot(g, p, label=rev)
                a1.plot(g, np.abs(zp), label='%s |Z| %s' % (rev, names[0]))
                a1.plot(g, np.abs(zn), '--', label='%s |Z| %s' % (rev, names[1]))
                band = (g > 0.6) & (g < 2.2)
                pb = p[band]
                summary.append('%s %s: output %.1f..%.1f dBm in 0.6-2.2 GHz (1 mA diff), notch %.1f dB at %.2f GHz' % (
                    rev, cfg, pb.min(), pb.max(), *notch(g, p)))
            else:
                for r_in in R_IN_SWEEP:
                    v, vh, vl = detector(f, Zm, r_in)
                    ls = {300.0: ':', 1000.0: '-', 3000.0: '--'}[r_in]
                    a0.plot(g, v, ls, label='%s Rin %g' % (rev, r_in),
                            color='C0' if rev == revs[0] else 'C1')
                    if r_in == 1000.0:
                        a1.plot(g, 20 * np.log10(np.abs(vl / vh)), label='%s |V(INLO)/V(INHI)|' % rev)
                    band = (g > 0.6) & (g < 2.2)
                    vb = v[band]
                    summary.append('%s det Rin %g: |Vd| %.1f..%.1f dB in 0.6-2.2 GHz, notch %.1f dB at %.2f GHz' % (
                        rev, r_in, vb.min(), vb.max(), *notch(g, v)))
        a0.set_title({'srcA': 'Source A: power into the cell port (dBm, 1 mA differential)',
                      'srcB': 'Source B: power into J5 (dBm, 1 mA differential)',
                      'det': 'Detector: |V(INHI)-V(INLO)| for 1 V open-circuit at the cell (dB)'}[cfg])
        a1.set_title('pin impedances (ohm)' if cfg.startswith('src') else 'INLO swing relative to INHI (dB)')
        if cfg.startswith('src'):
            a1.set_yscale('log')
        for a in (a0, a1):
            a.axvspan(1.3, 1.5, color='0.9')
            a.set_xlabel('GHz')
            a.grid(alpha=0.3)
            a.legend(fontsize=7)
    plt.tight_layout()
    out = os.path.join(root, 'compare.png')
    plt.savefig(out, dpi=110)
    print('\n'.join(summary))
    print('wrote', out)


if __name__ == '__main__':
    main()
