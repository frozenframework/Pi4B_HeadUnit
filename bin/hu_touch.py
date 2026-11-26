"""
Touch that lands where the finger is, on a turned screen.

The desktop (labwc) turns the picture (kanshi "transform 90") but NOT the touch: labwc's own manual
says touch has to be turned with libinput's calibration matrix. setup.d/20-display.sh writes the
matrix for the screen's rotation into labwc's rc.xml (matrix_for_rotation); DISPLAY_TOUCH_MATRIX in
headunit.conf overrides it for a panel whose touch sensor is mounted differently.

Settings > Developer > Touch test: tap the targets; analyse() compares where each tap was meant to
go with where it landed and works out the correction: none, a turn or mirror (snapped to one of the
eight exact ones), or a shift / stretch (fitted). The fixed matrix = correction x current matrix.

Matrices are libinput's: six numbers [a b c d e f], normalized device (x, y) -> (a x + b y + c, d x + e y + f).
For wlroots' transform 90 a point (x, y) of the turned picture is at panel position (y, 1 - x), so touch
needs (u, v) -> (1 - v, u): [0 -1 1 1 0 0] (labwc's "90 deg cw", and Waveshare's table).
"""
import json, math, re
from pathlib import Path

IDENTITY = [1, 0, 0, 0, 1, 0]
ROTATION = {0: [1, 0, 0, 0, 1, 0], 90: [0, -1, 1, 1, 0, 0], 180: [-1, 0, 1, 0, -1, 1], 270: [0, 1, 0, -1, 0, 1]}
# the eight ways touch can be turned or mirrored (as maps from where it should land to where it lands)
ORIENTATIONS = {"ok": [1, 0, 0, 0, 1, 0], "turned_90": [0, -1, 1, 1, 0, 0], "turned_180": [-1, 0, 1, 0, -1, 1],
                "turned_270": [0, 1, 0, -1, 0, 1], "mirrored_lr": [-1, 0, 1, 0, 1, 0], "mirrored_ud": [1, 0, 0, 0, -1, 1],
                "swapped": [0, 1, 0, 1, 0, 0], "swapped_turned": [0, -1, 1, -1, 0, 1]}
OK_PX = 40            # average miss (screen pixels) that still counts as lined up
SNAP = 0.08           # how close (fraction of the screen) to an exact turn / mirror to call it that

def matrix_for_rotation(deg):
    return list(ROTATION.get(int(deg) % 360, IDENTITY))

def parse(text):
    """'0,-1,1,1,0,0' or '0 -1 1 1 0 0' -> six floats, or None."""
    try:
        v = [float(x) for x in re.split(r"[,\s]+", str(text).strip()) if x]
    except ValueError:
        return None
    return v if len(v) == 6 and all(math.isfinite(x) and abs(x) <= 10 for x in v) else None

def fmt(m, sep=" "):
    return sep.join(("%g" % round(x, 4)) for x in m)

def m3(m): return [[m[0], m[1], m[2]], [m[3], m[4], m[5]], [0.0, 0.0, 1.0]]
def m6(a): return [a[0][0], a[0][1], a[0][2], a[1][0], a[1][1], a[1][2]]
def mul(a, b):
    """a x b for six-number matrices (b first, then a)."""
    A, B = m3(a), m3(b)
    return m6([[sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)] for i in range(3)])
def inverse(m):
    a, b, c, d, e, f = m; det = a * e - b * d
    if abs(det) < 1e-9: raise ValueError("not invertible")
    ia, ib, id_, ie = e / det, -b / det, -d / det, a / det
    return [ia, ib, -(ia * c + ib * f), id_, ie, -(id_ * c + ie * f)]
def apply(m, x, y): return m[0] * x + m[1] * y + m[2], m[3] * x + m[4] * y + m[5]

def _solve3(M, v):
    M = [row[:] + [v[i]] for i, row in enumerate(M)]
    for c in range(3):
        p = max(range(c, 3), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12: raise ValueError("points in a line")
        M[c], M[p] = M[p], M[c]
        for r in range(3):
            if r != c:
                f = M[r][c] / M[c][c]
                M[r] = [M[r][k] - f * M[c][k] for k in range(4)]
    return [M[i][3] / M[i][i] for i in range(3)]

def fit(points):
    """Least-squares affine map from where taps should land to where they landed (normalized)."""
    S = [[0.0] * 3 for _ in range(3)]; bx = [0.0] * 3; by = [0.0] * 3
    for p in points:
        r = (p["tx"], p["ty"], 1.0)
        for i in range(3):
            for j in range(3): S[i][j] += r[i] * r[j]
            bx[i] += r[i] * p["ox"]; by[i] += r[i] * p["oy"]
    return _solve3(S, bx) + _solve3(S, by)

def analyse(points, current, width, height):
    """points: [{tx, ty, ox, oy}] normalized 0..1 (meant, landed). -> verdict, the miss in pixels and the
    fixed matrix (None when touch already lines up)."""
    pts = [p for p in points if all(isinstance(p.get(k), (int, float)) for k in ("tx", "ty", "ox", "oy"))]
    if len(pts) < 3: return {"verdict": "not_enough", "taps": len(pts)}
    px = lambda dx, dy: math.hypot(dx * width, dy * height)
    miss = sum(px(p["ox"] - p["tx"], p["oy"] - p["ty"]) for p in pts) / len(pts)
    out = {"taps": len(pts), "miss_px": round(miss), "current": [round(x, 4) for x in current]}
    if miss <= OK_PX:
        return {**out, "verdict": "ok", "matrix": None}
    def resid(m): return sum(math.hypot(*(a - b for a, b in zip(apply(m, p["tx"], p["ty"]), (p["ox"], p["oy"])))) for p in pts) / len(pts)
    name, best = min(((k, v) for k, v in ORIENTATIONS.items() if k != "ok"), key=lambda kv: resid(kv[1]))
    if resid(best) <= SNAP:
        A, verdict = best, name
    else:
        try: A = fit(pts)
        except ValueError: return {**out, "verdict": "not_enough"}
        verdict = "shifted"
    try:
        new = mul(inverse(A), current)
    except ValueError:
        return {**out, "verdict": "not_enough"}
    left = sum(px(*(a - b for a, b in zip(apply(inverse(A), p["ox"], p["oy"]), (p["tx"], p["ty"])))) for p in pts) / len(pts)
    return {**out, "verdict": verdict, "matrix": [round(x, 4) for x in new], "miss_after_px": round(left)}

def current_matrix(rc):
    """The touch calibration matrix in labwc's rc.xml now (identity when there's none)."""
    try: text = Path(rc).read_text()
    except OSError: return list(IDENTITY)
    m = re.search(r'<device category="touch">.*?<calibrationMatrix>([^<]*)</calibrationMatrix>', text, re.S)
    return parse(m.group(1)) if m and parse(m.group(1)) else list(IDENTITY)

def input_devices(path="/proc/bus/input/devices"):
    """Touch-capable input devices (name, USB id, event node, multitouch) from the kernel's list."""
    out = []
    try: blocks = Path(path).read_text().split("\n\n")
    except OSError: return out
    for b in blocks:
        name = re.search(r'^N: Name="([^"]*)"', b, re.M); ids = re.search(r"^I: Bus=(\w+) Vendor=(\w+) Product=(\w+)", b, re.M)
        ev = re.search(r"^H: Handlers=.*?\b(event\d+)", b, re.M); absb = re.search(r"^B: ABS=(.*)$", b, re.M)
        if not name or not absb: continue
        words = absb.group(1).split()                    # 64-bit words, highest first
        bits = sum(int(w, 16) << (64 * (len(words) - 1 - i)) for i, w in enumerate(words))
        mt = bool(bits >> 0x35 & 1)                       # ABS_MT_POSITION_X
        if not (mt or bits & 3): continue
        out.append({"name": name.group(1), "usb": f"{ids.group(2)}:{ids.group(3)}" if ids else "", "event": ev.group(1) if ev else "",
                    "multitouch": mt})
    return out

if __name__ == "__main__":                                 # (setup.d/20-display.sh, bin/hu-diag.sh)
    import sys
    if sys.argv[1:2] == ["matrix"]:                        # matrix ROTATION [OVERRIDE] -> "a b c d e f"
        print(fmt(parse(sys.argv[3]) if len(sys.argv) > 3 and parse(sys.argv[3]) else matrix_for_rotation(sys.argv[2])))
    elif sys.argv[1:2] == ["devices"]:
        print(json.dumps(input_devices(), indent=1))
