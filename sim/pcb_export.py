#!/usr/bin/env python3
"""Export a window of a KiCad board to JSON for the openEMS model (sim/pcb_openems.py).

Runs in KiCad's own Python (it needs pcbnew):

    /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 \
        sim/pcb_export.py board.kicad_pcb x0 y0 x1 y1 out.json

Coordinates are KiCad's, in mm. For each copper layer it writes the copper (filled zones, tracks,
pads, via rings) clipped to the window and fractured into simple polygons, so holes become slits
that CSXCAD can draw. It also writes the vias and plated holes, and every footprint in the window
with its pads, value and side, so the model can place lumped parts and ports.
"""
import json
import sys

import pcbnew

LAYERS = ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']
NM = 1e6
MAXERR = int(0.005 * NM)


def poly_rect(x0, y0, x1, y1):
    s = pcbnew.SHAPE_POLY_SET()
    s.NewOutline()
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        s.Append(int(x * NM), int(y * NM))
    return s


def outlines(ps):
    out = []
    for i in range(ps.OutlineCount()):
        o = ps.Outline(i)
        out.append([[o.CPoint(j).x / NM, o.CPoint(j).y / NM] for j in range(o.PointCount())])
    return out


def main():
    path, x0, y0, x1, y1, dst = sys.argv[1], *map(float, sys.argv[2:6]), sys.argv[6]
    b = pcbnew.LoadBoard(path)
    win = poly_rect(x0, y0, x1, y1)
    lid = {n: b.GetLayerID(n) for n in LAYERS}
    res = {'board': path, 'window': [x0, y0, x1, y1], 'copper': {}, 'vias': [], 'footprints': []}

    for name, l in lid.items():
        ps = pcbnew.SHAPE_POLY_SET()
        for z in b.Zones():
            if z.GetIsRuleArea() or not z.IsOnLayer(l) or not z.IsFilled():
                continue
            ps.BooleanAdd(z.GetFilledPolysList(l))
        for t in b.GetTracks():
            if t.IsOnLayer(l):
                t.TransformShapeToPolygon(ps, l, 0, MAXERR, pcbnew.ERROR_INSIDE)
        for f in b.GetFootprints():
            for p in f.Pads():
                if p.IsOnLayer(l) and p.FlashLayer(l):
                    p.TransformShapeToPolygon(ps, l, 0, MAXERR, pcbnew.ERROR_INSIDE)
        ps.Simplify()
        ps.BooleanIntersection(win)
        ps.Fracture()
        res['copper'][name] = outlines(ps)

    def inwin(x, y, m=0.0):
        return x0 - m <= x <= x1 + m and y0 - m <= y <= y1 + m

    for t in b.GetTracks():
        if t.GetClass() == 'PCB_VIA':
            x, y = t.GetPosition().x / NM, t.GetPosition().y / NM
            if inwin(x, y):
                res['vias'].append({'x': x, 'y': y, 'drill': t.GetDrill() / NM, 'net': t.GetNetname()})
    for f in b.GetFootprints():
        pads = []
        for p in f.Pads():
            x, y = p.GetPosition().x / NM, p.GetPosition().y / NM
            if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and inwin(x, y):
                res['vias'].append({'x': x, 'y': y, 'drill': p.GetDrillSize().x / NM, 'net': p.GetNetname()})
            bb = p.GetBoundingBox()
            pads.append({'num': p.GetNumber(), 'net': p.GetNetname(), 'x': x, 'y': y,
                         'bbox': [bb.GetLeft() / NM, bb.GetTop() / NM, bb.GetRight() / NM, bb.GetBottom() / NM],
                         'smd': p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD})
        fx, fy = f.GetPosition().x / NM, f.GetPosition().y / NM
        if pads and any(inwin(p['x'], p['y']) for p in pads):
            res['footprints'].append({'ref': f.GetReference(), 'value': f.GetValue(), 'x': fx, 'y': fy,
                                      'side': b.GetLayerName(f.GetLayer()), 'rot': f.GetOrientationDegrees(),
                                      'fp': f.GetFPIDAsString(), 'dnp': bool(f.IsDNP()), 'pads': pads})
    with open(dst, 'w') as fh:
        json.dump(res, fh)
    print('wrote', dst, {k: len(v) for k, v in res['copper'].items()}, 'vias', len(res['vias']),
          'footprints', len(res['footprints']))


if __name__ == '__main__':
    main()
