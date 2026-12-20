"""
Pace notes from a road's shape, for stage rally (apps/nav/track.js). The line is the road between the stage's
start and finish from the map (a route), or the car's own line from a recce - either way a list of [lon, lat].

  resampled  every STEP m along the line; the heading at each point, then the curvature (how fast the heading
             turns, per metre), smoothed over a few points so GPS jitter and map kinks don't make corners
  corners    stretches turning the same way faster than STRAIGHT_R; next to each other with a short gap: one
             corner; turning less than MIN_TURN degrees in all: not called
  graded     by the tightest radius, 1 = slowest .. 6 = fastest:  1 < 20 m, 2 < 35, 3 < 55, 4 < 85, 5 < 130, 6 the rest
             (a hairpin: turning 135 degrees or more, tighter than 30 m; a square: about 90 degrees, short and tight)
  more       "tightens" (the second half much tighter), "opens" (much wider), "long" (an arc of 90 m or more)
  between    the distance to the next corner, rounded the way co-drivers call it (30, 50, 80, 100, 150, ...),
             "into" when it comes right after (under 25 m)

  notes(line) -> [{"at": metres from the start where the corner begins, "end": where it ends, "dir": "left"|"right",
                   "grade": 1..6, "kind": "hairpin"|"square"|"", "mods": [...], "next": "into"|"100"|..., "text": "left 4 tightens, 100",
                   "lon", "lat"}]
"""
import math

STEP = 5.0                 # m between resampled points
STRAIGHT_R = 250.0         # wider than this: straight (not called)
MIN_TURN = 12.0            # degrees: less in all is a kink, not a corner
JOIN_M = 15.0              # a gap this short between two bends the same way: one corner
GRADES = [(20, 1), (35, 2), (55, 3), (85, 4), (130, 5)]
CALLS = [30, 50, 80, 100, 120, 150, 200, 250, 300, 400, 500, 600, 800, 1000]
R = 6371008.8


def _xy(line):
    lat0 = math.radians(sum(p[1] for p in line) / len(line)); k = math.cos(lat0)
    lon0 = line[0][0]; la0 = line[0][1]
    return [((p[0] - lon0) * k * math.pi / 180 * R, (p[1] - la0) * math.pi / 180 * R) for p in line], (lon0, la0, k)


def _back(x, y, o):
    lon0, la0, k = o
    return [lon0 + x / (k * math.pi / 180 * R), la0 + y / (math.pi / 180 * R)]


def resample(line, step=STEP):
    """[(x, y)] in metres every `step` m along the line, and the origin to turn them back into lon/lat."""
    pts, o = _xy([p for i, p in enumerate(line) if i == 0 or p != line[i - 1]])
    out = [pts[0]]; carry = 0.0
    for a, b in zip(pts, pts[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg == 0: continue
        d = step - carry
        while d <= seg:
            out.append((a[0] + (b[0] - a[0]) * d / seg, a[1] + (b[1] - a[1]) * d / seg)); d += step
        carry = seg - (d - step)
    if len(pts) > 1 and math.hypot(out[-1][0] - pts[-1][0], out[-1][1] - pts[-1][1]) > step / 2: out.append(pts[-1])
    return out, o


def _smooth(v, n):
    out = []
    for i in range(len(v)):
        a, b = max(0, i - n), min(len(v), i + n + 1)
        out.append(sum(v[a:b]) / (b - a))
    return out


def curvature(pts, step=STEP):
    """Signed curvature at each point (1/m; + = turning right, as headings go clockwise)."""
    n = len(pts)
    if n < 5: return [0.0] * n
    hd = []
    for i in range(n):
        a, b = pts[max(0, i - 1)], pts[min(n - 1, i + 1)]
        hd.append(math.atan2(b[0] - a[0], b[1] - a[1]))          # (clockwise from north)
    k = [0.0] * n
    w = 1                                                         # (one step either side: 10 m - short tight bends keep their radius)
    for i in range(n):
        a, b = max(0, i - w), min(n - 1, i + w)
        if b == a: continue
        d = (hd[b] - hd[a] + math.pi) % (2 * math.pi) - math.pi
        k[i] = d / ((b - a) * step)
    return _smooth(k, 1)


def grade_for(r):
    for lim, g in GRADES:
        if r < lim: return g
    return 6


def call_dist(m):
    if m < 25: return "into"
    return str(min(CALLS, key=lambda c: abs(c - m)))


def corners(pts, step=STEP):
    k = curvature(pts, step); n = len(pts); kmin = 1.0 / STRAIGHT_R
    runs, i = [], 0
    while i < n:
        if abs(k[i]) < kmin: i += 1; continue
        s = 1 if k[i] > 0 else -1; j = i
        while j + 1 < n and k[j + 1] * s >= kmin: j += 1
        runs.append([i, j, s]); i = j + 1
    joined = []
    for r in runs:                                                # (two bends the same way, close together: one corner)
        if joined and joined[-1][2] == r[2] and (r[0] - joined[-1][1]) * step <= JOIN_M: joined[-1][1] = r[1]
        else: joined.append(r)
    out = []
    for a, b, s in joined:
        turn = abs(sum(k[a:b + 1]) * step) * 180 / math.pi
        if turn < MIN_TURN: continue
        rmin = 1.0 / max(abs(x) for x in k[a:b + 1])
        mid = (a + b) // 2
        r1 = 1.0 / max(abs(x) for x in k[a:mid + 1]); r2 = 1.0 / max(abs(x) for x in k[mid:b + 1])
        kmax = max(abs(x) for x in k[a:b + 1])
        core = sum(1 for x in k[a:b + 1] if abs(x) >= 0.6 * kmax) * step      # (the bend itself, not the smoothing's spread)
        out.append({"a": a, "b": b, "dir": "right" if s > 0 else "left", "turn": turn, "r": rmin, "r1": r1, "r2": r2,
                    "len": (b - a) * step, "core": core})
    return out


def smooth_line(pts, m):
    """Positions averaged over +-m metres along the line (a recce's GPS line: its jitter isn't a corner)."""
    n = max(1, int(round(m / STEP)))
    if n < 1 or len(pts) < 3: return pts
    out = []
    for i in range(len(pts)):
        a, b = max(0, i - n), min(len(pts), i + n + 1)
        out.append((sum(p[0] for p in pts[a:b]) / (b - a), sum(p[1] for p in pts[a:b]) / (b - a)))
    return out


def notes(line, step=STEP, smooth_m=0.0):
    """The pace notes for a line of [lon, lat] (see the top). smooth_m: for a GPS line (a recce), ~15 m; a map line: 0."""
    if not line or len(line) < 2: return []
    pts, o = resample(line, step)
    if smooth_m: pts = smooth_line(pts, smooth_m)
    cs = corners(pts, step); out = []
    for i, c in enumerate(cs):
        kind, mods = "", []
        if c["turn"] >= 135 and c["r"] < 30: kind = "hairpin"
        elif 70 <= c["turn"] <= 110 and c["len"] <= 30 and c["r"] < 25: kind = "square"
        g = grade_for(c["r"])
        if not kind:
            if c["r2"] < c["r1"] * 0.7 and c["len"] >= 25: mods.append("tightens")
            elif c["r2"] > c["r1"] * 1.4 and c["len"] >= 25: mods.append("opens")
            if c["core"] >= 90 and c["turn"] >= 45: mods.append("long")
        nxt = call_dist((cs[i + 1]["a"] - c["b"]) * step) if i + 1 < len(cs) else ""
        head = f"{kind} {c['dir']}" if kind else f"{c['dir']} {g}"
        text = " ".join([head] + mods) + (f", {nxt}" if nxt and nxt != "into" else " into" if nxt == "into" else "")
        lon, lat = _back(*pts[c["a"]], o)
        out.append({"at": round(c["a"] * step, 1), "end": round(c["b"] * step, 1), "dir": c["dir"], "grade": g, "kind": kind, "mods": mods,
                    "next": nxt, "text": text, "lon": round(lon, 7), "lat": round(lat, 7)})
    return out


def regrade(note, grade):
    """A note after the driver changed its grade (Settings: the notes list) - the text follows."""
    g = max(1, min(6, int(grade)))
    head = f"{note['kind']} {note['dir']}" if note.get("kind") else f"{note['dir']} {g}"
    nxt = note.get("next") or ""
    return {**note, "grade": g, "text": " ".join([head] + list(note.get("mods") or [])) + (f", {nxt}" if nxt and nxt != "into" else " into" if nxt == "into" else "")}


def length_m(line):
    pts, _ = _xy(line) if line else ([], None)
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def along(line, p):
    """Metres along `line` to the nearest point of it from p = [lon, lat] (a voice note kept when the stage's
    line changes - a recce after the map's line)."""
    if not line or len(line) < 2: return 0.0
    pts, o = _xy(line)
    lat0 = math.radians(sum(x[1] for x in line) / len(line)); k = math.cos(lat0)
    q = ((p[0] - o[0]) * k * math.pi / 180 * R, (p[1] - o[1]) * math.pi / 180 * R)
    best, cum, s = None, 0.0, 0.0
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy; seg = math.sqrt(L)
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / L))
        d = math.hypot(a[0] + t * dx - q[0], a[1] + t * dy - q[1])
        if best is None or d < best: best, s = d, cum + t * seg
        cum += seg
    return round(s, 1)
