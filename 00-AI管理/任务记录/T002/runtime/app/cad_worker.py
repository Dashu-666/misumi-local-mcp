"""Isolated FreeCAD process. No CAD writes. A fresh STEP import for every request."""
import os
import sys

# FreeCAD can initialise __main__ again. Import it before defining any helpers.
sys.path.insert(0, os.path.dirname(sys.executable))
import FreeCAD as App
import Part
import sys, json, math


class Uncertain(Exception):
    pass


def require(value, reason):
    if not value:
        raise Uncertain(reason)


def measure(body):
    """MCSLC R01: analytic cylinders, end faces, split hubs and real section arcs."""
    # Recognition tolerances concern topology; CAD comparison is done separately.
    eps = 1.e-6
    cylinders = [(f, f.Surface) for f in body.Faces if isinstance(f.Surface, Part.Cylinder)]
    outer = [(f, c) for f, c in cylinders if f.Orientation == 'Forward']
    require(outer, "未识别主体外圆")
    face, cylinder = max(outer, key=lambda p: p[0].Area)
    radius = cylinder.Radius
    axis = cylinder.Axis
    # This rule is approved for the vendor's positive X longitudinal orientation.
    require(abs(axis.x) > 1 - 1.e-10, "模型朝向超出当前规则")
    center = cylinder.Center
    y, z = center.y, center.z

    def coaxial(c):
        return (abs(abs(c.Axis.x) - 1) < 1.e-10 and
                math.hypot(c.Center.y - y, c.Center.z - z) < eps)

    hubs = [(f, c) for f, c in cylinders if f.Orientation == 'Reversed' and coaxial(c)]
    ends = [f for f in body.Faces if isinstance(f.Surface, Part.Plane)
            and abs(f.Surface.Axis.x) > 1 - 1.e-10]
    require(len(ends) >= 2, "缺少端面")
    left, right = min(ends, key=lambda f: f.CenterOfMass.x), max(ends, key=lambda f: f.CenterOfMass.x)
    a, b = left.CenterOfMass.x, right.CenterOfMass.x
    length = left.distToShape(right)[0]
    require(0 < length and abs(length - (b-a)) < eps, "端面距离不一致")
    bb = body.optimalBoundingBox(False)
    require(max(abs(bb.XMin-a), abs(bb.XMax-b), abs(bb.YLength-2*radius),
                abs(bb.ZLength-2*radius)) < 1.e-4, "精确包络与主圆柱或端面不一致")

    def section(x):
        plane = Part.makePlane(4*radius, 4*radius, App.Vector(x, y-2*radius, z-2*radius),
                               App.Vector(1,0,0), App.Vector(0,1,0))
        arcs = []
        for e in body.section(plane).Edges:
            c = e.Curve
            if isinstance(c, Part.Circle) and math.hypot(c.Location.y-y,c.Location.z-z) < eps:
                arcs.append((c.Radius, e.Length))
        require(arcs, "无同轴截面圆弧")
        return arcs

    mid = section((a+b)/2)
    require(abs(max(r for r, _ in mid)-radius) < eps, "中截面与主体外径不一致")

    def bore(end, direction):
        x = end.CenterOfMass.x
        matches = [(f,c) for f,c in hubs if abs(
            (f.BoundBox.XMin if direction == 1 else f.BoundBox.XMax) - x) < eps]
        require(matches, "端部没有同轴孔段")
        r = matches[0][1].Radius
        depth = max(f.BoundBox.XLength for f, _ in matches)
        require(0 < r < radius and 0 < depth < length/2 and
                all(abs(c.Radius - r) < eps for _,c in matches), "轴孔半径或孔段不唯一")
        # With a split standard bore the outer perimeter on an end face consists of
        # two slit walls and arcs of the OD chamfer and the bore. No separate key seat.
        boundary = end.OuterWire.Edges
        require(sum(isinstance(e.Curve,Part.Line) for e in boundary) == 2 and
                all(isinstance(e.Curve,(Part.Line,Part.Circle)) for e in boundary),
                "端面开口不符合标准孔夹持结构")
        slices = []
        for ratio in (.25, .85):
            pos = x+direction*depth*ratio
            arcs = section(pos)
            coverage = sum(l for rad, l in arcs if abs(rad-r) < eps)
            require(abs(min(rad for rad, _ in arcs)-r) < eps and coverage > 1.7*math.pi*r,
                    "轴孔截面与圆柱面不一致")
            slices.append(round(pos, 7))
        return 2*r, depth, slices

    d1, l1, slices1 = bore(left,1)
    d2, l2, slices2 = bore(right,-1)
    # Two narrow annuli are separated from the central spacer in this exported model.
    rings = []
    for f, c in hubs:
        bb = f.BoundBox
        if bb.XMin <= a+l1+eps or bb.XMax >= b-l2-eps or bb.XLength >= length/20:
            continue
        if abs(f.Area - 2*math.pi*c.Radius*bb.XLength) < eps:
            rings.append((bb.XMin,bb.XMax))
    require(len(rings) == 2 and min(r[1] for r in rings) < (a+b)/2 < max(r[0] for r in rings),
            "双膜片结构未确认")
    return {
        'measurements_mm': {'D': 2*radius, 'd1': d1, 'd2': d2, 'L': length},
        'geometry_evidence': {
            'end_faces_x_mm': [round(a, 7),round(b, 7)],
            'bore_spans_mm': [round(l1,7),round(l2,7)],
            'sections_x_mm': slices1 + [round((a+b)/2,7)] + slices2,
            'annuli_x_mm': [[round(lo,7),round(hi,7)] for lo,hi in sorted(rings)],
            'profile': '标准孔开口夹持、双膜片布局'
        }
    }


def check(request):
    root = Part.read(request['path'])
    solids = root.Solids
    valid = (not root.isNull() and root.isValid() and len(solids) == 3
             and all(s.isValid() and s.Volume > 0 and s.Shells and
                     all(sh.isClosed() for sh in s.Shells) for s in solids))
    report = {'solid_count': len(solids), 'valid_closed': bool(valid),
              'cad_engine': 'FreeCAD '+'.'.join(App.Version()[:3])+' / OCC '+Part.OCC_VERSION}
    if not valid:
        return {**report, 'error': 'GEOMETRY_ERROR', 'reason':'需要三个有效、闭合、正体积的实体'}
    if request['measure']:
        try:
            report.update(measure(max(solids, key=lambda s:s.Volume)))
        except Uncertain as err:
            return {**report, 'error':'UNVERIFIED','reason':str(err)}
    return report


if __name__ == '__main__':
    for raw in sys.stdin.buffer:
        try:
            data = check(json.loads(raw))
            output = json.dumps(data, ensure_ascii=True, allow_nan=False)
        except Exception as exc:
            output = json.dumps({'error':'GEOMETRY_ERROR', 'reason':'FreeCAD 读取或几何计算失败',
                                 'exception':type(exc).__name__})
        print('MCP_CAD_RESULT '+output, flush=True)