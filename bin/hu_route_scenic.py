"""
Scenic routes: the prettier way there, at most MAX_EXTRA longer than the fastest.

Every 50 m along a route gets a local score 0..1 from four things (WEIGHTS):
  curves  - how twisty the road is around here: the bend every 15 m from the points 30 m before and after,
            in the Curvature project's way (roadcurvature.com): radius 100-175 m x1, 60-100 m x1.3,
            30-60 m x1.6, under 30 m x2, straight 0; turns onto another road don't count. The curve-metres
            per mile in the 800 m around the spot, on a log scale (1,000 and up is full marks).
  nature  - what's beside the road (bin/hu_landcover.py, from the USGS land-cover map): water within
            ~150 m counts most, then woods / brush / prairie / rock around, then farmland and parks.
  road    - a drive, not an errand: no freeway (a divided highway counts a little), not built up (the
            routing map's road density), no traffic light close by.
  hills   - climbing and descending around here (the heights in the routing map), metres per km, on a log
            scale (60 m/km and up is full marks).
A route's score is the average of its spots; "scenic miles" are the spots scoring 0.5 or more. Something the
map can't tell (no land-cover file, no heights) is left out and the rest count for its share.

Which routes are compared: Valhalla's fastest and its alternatives; the same with freeways avoided; the
shortest; and routes bent through points to either side of the straight line (15 % and 30 % of the trip's
length out), so a lake road or a ridge road a few miles off can be found. The best by score - a little
less for every minute more - that takes at most MAX_EXTRA longer than the fastest wins.
"""
import bisect, json, math
import hu_landcover as LC
import hu_route_style as S

WEIGHTS = {
    "balanced": {"curves": 0.35, "nature": 0.30, "road": 0.20, "hills": 0.15},
    "driver":   {"curves": 0.45, "hills": 0.25, "road": 0.20, "nature": 0.10},   # driver's roads (the Miata)
}
MAX_EXTRA = 0.5            # at most 50 % longer than the fastest
TIME_COST = 0.10           # score given up per 100 % extra time (so a tie goes to the quicker way)
STEP = 50.0                # metres between scored spots
AROUND = 400.0             # curves and hills: the 800 m around a spot
FAN = (0.15, -0.15, 0.30, -0.30)
SCENIC_AT = 0.5
CURVE_STEP, ARM = 15.0, 2
BUCKETS = [(30, 2.0), (60, 1.6), (100, 1.3), (175, 1.0)]

def weights(name):
    return WEIGHTS.get(name or "balanced", WEIGHTS["balanced"])

def _xy(pts, lat0):
    k = math.cos(math.radians(lat0))
    return [(p[0] * 111195.0 * k, p[1] * 111195.0) for p in pts]

def _radius(a, b, c):
    ab, bc, ca = math.dist(a, b), math.dist(b, c), math.dist(c, a)
    cross = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
    return math.inf if cross < 1e-9 else ab * bc * ca / (2 * cross)

def _weight(r):
    for lim, w in BUCKETS:
        if r < lim: return w
    return 0.0

def _resample(p, step):
    """Points every `step` metres along the polyline p, and how far along each is."""
    out, d = [p[0]], [0.0]
    carry, run = 0.0, 0.0
    for a, b in zip(p, p[1:]):
        L = math.dist(a, b); x = step - carry
        while x <= L:
            f = x / L; out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)); d.append(run + x); x += step
        carry = L - (x - step); run += L
    return out, d

def curve_profile(shape, junctions):
    """(positions, curve-metres) every CURVE_STEP m; nothing counted within 40 m of a turn onto another road."""
    lat0 = sum(p[1] for p in shape) / len(shape)
    rs, d = _resample(_xy(shape, lat0), CURVE_STEP)
    w = [0.0] * len(rs); J = sorted(junctions); j = 0
    for i in range(ARM, len(rs) - ARM):
        while j < len(J) and J[j] < d[i] - 40: j += 1
        if j < len(J) and abs(J[j] - d[i]) < 40: continue
        w[i] = CURVE_STEP * _weight(_radius(rs[i - ARM], rs[i], rs[i + ARM]))
    return d, w

def _window_sum(pos, val, centres, half):
    """For each centre, the sum of val at pos within +-half (pos sorted)."""
    pre = [0.0]
    for v in val: pre.append(pre[-1] + v)
    out = []
    for c in centres:
        a = bisect.bisect_left(pos, c - half); b = bisect.bisect_right(pos, c + half)
        out.append(pre[b] - pre[a])
    return out

ATTRS = ["edge.names", "edge.road_class", "edge.density", "edge.begin_shape_index", "edge.end_shape_index",
         "node.traffic_signal", "elevation"]

def measure(actor, trip, lc=None):
    """The scenic make-up of one Valhalla trip: {score parts per spot, means, scenic metres}."""
    leg = trip["legs"][0]
    shape = S.decode6(leg["shape"]); cum = S._along(shape); total = cum[-1] if cum else 0.0
    length_m = trip["summary"]["length"] * (1609.344 if trip["summary"].get("units") == "miles" else 1000.0)
    interval = max(10.0, min(30.0, round(length_m / 4000.0)))
    edges, elev = [], []
    try:
        ta = json.loads(actor.trace_attributes(json.dumps({"encoded_polyline": leg["shape"], "shape_format": "polyline6", "costing": "auto",
                                                           "shape_match": "edge_walk", "elevation_interval": interval,
                                                           "filters": {"attributes": ATTRS, "action": "include"}})))
        edges, elev = ta.get("edges", []), ta.get("elevation") or []
    except Exception:
        pass
    if elev and max(elev) <= S.NO_DATA: elev = []
    if total < STEP or not edges:
        return {"score": 0.0, "scenic_m": 0.0, "parts": {}, "spots": 0}
    # edges along the route: where each starts, and turns onto another road
    starts = [cum[min(e.get("begin_shape_index", 0), len(cum) - 1)] for e in edges]
    junctions = [starts[i] for i in range(1, len(edges)) if set(edges[i - 1].get("names") or []) != set(edges[i].get("names") or [])]
    signals = [cum[min(e.get("end_shape_index", 0), len(cum) - 1)] for e in edges[:-1] if (e.get("end_node") or {}).get("traffic_signal")]
    # the spots
    step = max(STEP, total / 3000.0)              # (long drives: at most 3,000 spots)
    spots = [i * step for i in range(int(total // step) + 1)]
    cpos, cw = curve_profile(shape, junctions)
    curve_sum = _window_sum(cpos, cw, spots, AROUND)
    if elev:                                   # climbing + descending around each spot, smoothed (3 heights)
        sm = [sum(elev[max(0, i - 1):i + 2]) / len(elev[max(0, i - 1):i + 2]) for i in range(len(elev))]
        epos = [i * interval for i in range(len(sm))]
        dz = [0.0] + [abs(sm[i] - sm[i - 1]) for i in range(1, len(sm))]
        hill_sum = _window_sum(epos, dz, spots, AROUND)
    ei = 0; parts_sum = {"curves": 0.0, "nature": 0.0, "road": 0.0, "hills": 0.0}; parts_n = dict.fromkeys(parts_sum, 0)
    local = []; j = 0
    res = lc.res if lc else 60
    r_water = max(1, int(round(150 / res))); r_green = max(1, int(round(120 / res)))
    for k, d in enumerate(spots):
        while ei + 1 < len(edges) and starts[ei + 1] <= d: ei += 1
        while j < len(cum) - 2 and cum[j + 1] < d: j += 1
        a, b = shape[j], shape[min(j + 1, len(shape) - 1)]; L = (cum[min(j + 1, len(cum) - 1)] - cum[j]) or 1.0
        f = min(1.0, max(0.0, (d - cum[j]) / L)); lon = a[0] + (b[0] - a[0]) * f; lat = a[1] + (b[1] - a[1]) * f
        span = min(d + AROUND, total) - max(d - AROUND, 0.0) or 1.0
        p = {}
        cpm = curve_sum[k] / span * 1609.344
        p["curves"] = min(1.0, math.log1p(cpm / 50.0) / math.log1p(1000.0 / 50.0))
        if elev:
            mpk = hill_sum[k] / span * 1000.0
            p["hills"] = min(1.0, math.log1p(mpk / 5.0) / math.log1p(60.0 / 5.0))
        if lc is not None:
            wn = lc.window(lon, lat, r_water)
            if any(c != 0 for c in wn):
                gr = wn if r_green == r_water else lc.window(lon, lat, r_green); n = len(gr) or 1
                water = 1.0 if LC.WATER in wn else 0.0
                green = sum(1 for c in gr if c in LC.GREEN) / n
                opn = sum(1 for c in gr if c in LC.OPEN) / n
                p["nature"] = min(1.0, 1.5 * water + 0.7 * green + 0.3 * opn)
        e = edges[ei]; rc = e.get("road_class")
        q = 0.0 if rc == "motorway" else 0.4 if rc == "trunk" else 1.0
        q *= 1.0 - min(1.0, (e.get("density") or 0) / 10.0)
        si = bisect.bisect_left(signals, d - 150)
        if si < len(signals) and signals[si] <= d + 150: q *= 0.6
        p["road"] = q
        local.append(p)
        for kk, v in p.items(): parts_sum[kk] += v; parts_n[kk] += 1
    return {"spots": len(spots), "step": step, "local": local, "parts": {k: parts_sum[k] / parts_n[k] for k in parts_sum if parts_n[k]},
            "heights": bool(elev), "landcover": parts_n["nature"] > 0}

def score(m, w):
    """(route score 0..1, scenic metres) for a measure() result with these weights."""
    loc = m.get("local") or []
    if not loc: return 0.0, 0.0
    tot = 0.0; scenic = 0
    for p in loc:
        ws = sum(w[k] for k in p); s = sum(w[k] * v for k, v in p.items()) / ws if ws else 0.0
        tot += s; scenic += s >= SCENIC_AT
    return tot / len(loc), scenic * m.get("step", STEP)

def _through(req, lon, lat):
    locs = req["locations"]
    return {**req, "locations": [locs[0], {"lon": lon, "lat": lat, "type": "through", "radius": 2000}, locs[-1]]}

def candidates(actor, req, quick=False, lc=None):
    """[(trip, measure, source)] - the fastest first."""
    def ask(r, costing=None, alternates=0):
        try:
            got = json.loads(actor.route(json.dumps({**r, "costing_options": {"auto": costing} if costing else {}, "alternates": alternates})))
        except Exception:
            return []
        return [got["trip"]] + [a["trip"] for a in got.get("alternates", [])]
    seen, out = set(), []
    def add(trips, src):
        for t in trips:
            if len(t.get("legs", [])) != 1: continue
            key = (round(t["summary"]["length"], 2), round(t["summary"]["time"]))
            if key in seen: continue
            seen.add(key); out.append((t, measure(actor, t, lc), src))
    add(ask(req, None, 0 if quick else 2)[:1 if quick else 3], "fastest")
    if not out: return out
    add(ask(req, {"use_highways": 0.0}, 1 if quick else 2), "no_freeway")
    if not quick:
        add(ask(req, {"shortest": True}), "shortest")
        a, b = req["locations"][0], req["locations"][-1]
        k = math.cos(math.radians((a["lat"] + b["lat"]) / 2))
        dx, dy = (b["lon"] - a["lon"]) * k, b["lat"] - a["lat"]; D = math.hypot(dx, dy)
        if D * 111195 > 3000:
            mx, my = (a["lon"] + b["lon"]) / 2, (a["lat"] + b["lat"]) / 2
            for off in FAN:                               # out to the side of the straight line, both ways
                px, py = -dy / D * off * D, dx / D * off * D
                add(ask(_through(req, mx + px / k, my + py), {"use_highways": 0.2}), "fan")
    return out

def best(cands, w):
    limit = cands[0][0]["summary"]["time"] * (1 + MAX_EXTRA); tf = cands[0][0]["summary"]["time"] or 1
    def obj(c):
        s, _ = score(c[1], w)
        return s - TIME_COST * (c[0]["summary"]["time"] - tf) / tf
    return max((c for c in cands if c[0]["summary"]["time"] <= limit), key=obj)

def info_of(m, w, fastest=None):
    s, sm = score(m, w)
    return {"score": round(100 * s), "scenic_m": round(sm), "parts": {k: round(100 * v) for k, v in m.get("parts", {}).items()},
            **({"fastest": fastest} if fastest is not None else {})}

def plan(actor, req, quick=False, style="balanced", lc=None):
    """The scenic route for a Valhalla route request. Returns (trip, info):
    info = {score 0-100, scenic_m, parts, fastest: {time, score, scenic_m}} for the screen."""
    w = weights(style)
    cands = candidates(actor, req, quick, lc)
    if not cands: raise RuntimeError("no route")
    t, m, _ = best(cands, w)
    f = cands[0]; fs, fm = score(f[1], w)
    return t, {**info_of(m, w), "fastest": None if quick else {"time": round(f[0]["summary"]["time"]), "score": round(100 * fs), "scenic_m": round(fm)},
               "candidates": len(cands), "weights": style}
