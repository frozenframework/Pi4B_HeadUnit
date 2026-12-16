"""
Route styles: "fastest" (Valhalla's own choice) and "manual" - fewer stops, for a stick shift: fewer
traffic lights, fewer stops where a small road meets a bigger one, fewer turns (left turns most),
even when the drive is longer - and, with hills, no hill starts: a stop at the top of a climb is
avoided, a stop at the bottom of a slope (going down to it) is welcome.

How "manual" picks a route:
  1. candidates: Valhalla's fastest route and its alternatives, plus routes asked for with turns made
     expensive and highways preferred (MANUAL_COSTING), each with their alternatives;
  2. each candidate is walked edge by edge (Valhalla trace_attributes): traffic lights are in the map
     data; a likely stop is where the route enters or crosses a more important road without a light
     (stop signs aren't in Valhalla's data, but that's where they are); turns come from the directions;
  3. hills (HILLS): the ground's height along the route (built into the routing map, see
     maps/build-routing.py --elevation) gives the slope of the last APPROACH_M metres before each stop
     - a light, a likely stop sign, or a left turn where you may wait for a gap - in the direction you
     drive. Uphill (a hill start) costs extra, downhill makes the stop cheaper. When the best route
     still has a hill start, Valhalla is asked again with that approach left out (exclude_locations),
     so a way around it can be found;
  4. the one with the lowest "time + stops + hills" score wins, as long as it takes at most MAX_EXTRA
     longer than the fastest.
Without height data in the map (older maps) the hills are simply not counted.
"""
import json, math
import hu_route_avoid as A                      # (roads the driver asked to avoid stay avoided)

MANUAL_COSTING = {"maneuver_penalty": 30, "use_highways": 1.0, "use_living_streets": 0.0, "service_penalty": 60}
WEIGHTS = {"signal": 25, "stop": 20, "left": 14, "right": 8, "uturn": 30}     # seconds each, on top of the drive time
MAX_EXTRA = 0.5                                                                 # at most 50 % longer than the fastest
RANK = {"motorway": 0, "trunk": 1, "primary": 2, "secondary": 3, "tertiary": 4, "unclassified": 5,
        "residential": 6, "service_other": 7}
TURNS = {10: "right", 11: "right", 12: "uturn", 13: "uturn", 14: "left", 15: "left"}   # Valhalla maneuver types
ATTRS = ["edge.road_class", "edge.use", "edge.roundabout", "node.traffic_signal", "node.intersecting_edge.road_class",
         "edge.end_shape_index", "elevation"]

# ---- hills
APPROACH_M = 50          # the slope where the car waits: the last 50 m before the stop
UP_FROM, DOWN_FROM = 4.0, -3.0   # % grade: from 4 % up is a hill start, from 3 % down is a downhill stop
CHANCE = {"stop": 1.0, "signal": 0.5, "left": 0.3}   # how often you actually stop there (a light is green half the time)
# per preset: up(g) = extra seconds for a stop on an uphill of g %, down(w) = seconds taken off a downhill stop
# whose normal weight is w
HILLS = {
    "light":    {"up": lambda g: 15,                                              "down": lambda w: 5},
    "balanced": {"up": lambda g: min(10 * (g - UP_FROM), 80),                     "down": lambda w: 0.5 * w},
    "strong":   {"up": lambda g: min(20 * (g - UP_FROM), 160) + (600 if g >= 8 else 0), "down": lambda w: 0.9 * w},
}
HILL_ROUNDS = 2          # times Valhalla is asked again around the worst hill starts (1 on a quick reroute)
HILL_AVOID_MAX = 3       # approaches left out per ask
NO_DATA = -400           # Valhalla's "no height here" is -500

def preset(name):
    return HILLS.get(name) if name else None

def _node_kind(e, nxt):
    """What the car most likely does at the node between edge e and the next: "signal", "stop" or None."""
    node = e.get("end_node") or {}
    if node.get("traffic_signal"): return "signal"
    if e.get("use") == "ramp" or nxt.get("use") == "ramp" or e.get("roundabout") or nxt.get("roundabout"):
        return None                                      # merging from a ramp, roundabouts: no full stop
    inc, out = RANK.get(e.get("road_class"), 7), RANK.get(nxt.get("road_class"), 7)
    cross = min((RANK.get(x.get("road_class"), 7) for x in node.get("intersecting_edges", [])), default=9)
    if out < inc or cross < min(inc, out): return "stop"   # onto a bigger road, or across one: most likely a stop
    return None

def count(edges, maneuvers):
    """{signal, stop, left, right, uturn} along a route: edges from trace_attributes, maneuvers from the route."""
    c = {"signal": 0, "stop": 0, "left": 0, "right": 0, "uturn": 0}
    for i, e in enumerate(edges[:-1]):                   # (the last node is the destination)
        k = _node_kind(e, edges[i + 1])
        if k: c[k] += 1
    for m in maneuvers:
        k = TURNS.get(m.get("type"))
        if k: c[k] += 1
    return c

def decode6(s):
    out, i, lat, lon = [], 0, 0, 0
    while i < len(s):
        vals = []
        for _ in range(2):
            shift = res = 0
            while True:
                b = ord(s[i]) - 63; i += 1; res |= (b & 0x1F) << shift; shift += 5
                if b < 0x20: break
            vals.append(~(res >> 1) if res & 1 else res >> 1)
        lat += vals[0]; lon += vals[1]; out.append((lon / 1e6, lat / 1e6))
    return out

def _metres(a, b):
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * 111195.0

def _along(shape):
    d = [0.0]
    for a, b in zip(shape, shape[1:]): d.append(d[-1] + _metres(a, b))
    return d

def _point_at(shape, cum, dist):
    """(lon, lat) dist metres along the shape."""
    dist = max(0.0, min(dist, cum[-1]))
    for j in range(1, len(cum)):
        if cum[j] >= dist:
            seg = cum[j] - cum[j - 1] or 1.0; f = (dist - cum[j - 1]) / seg
            a, b = shape[j - 1], shape[j]
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
    return shape[-1]

def approach_grade(elev, interval, dist, total):
    """Slope in % (+ uphill in the driving direction) over the APPROACH_M before dist, or None."""
    if not elev or dist < 15: return None
    def h(d):
        x = max(0.0, min(d, total)) / interval; i = int(x)
        if i + 1 >= len(elev): return elev[-1]
        return elev[i] + (elev[i + 1] - elev[i]) * (x - i)
    back = min(APPROACH_M, dist)
    a, b = h(dist - back), h(dist)
    if a <= NO_DATA or b <= NO_DATA: return None
    return (b - a) / back * 100.0

def stop_points(edges, maneuvers, shape, elev, interval):
    """Where the car may stop, with the slope it waits on: [{kind, grade, at: (lon, lat) on the approach}].
    kind: signal / stop at nodes; left = a left turn at a node with neither (you may wait for a gap)."""
    cum = _along(shape); total = cum[-1] if cum else 0.0
    out, taken = [], []
    for i, e in enumerate(edges[:-1]):
        k = _node_kind(e, edges[i + 1]); j = e.get("end_shape_index")
        if not k or j is None or j >= len(cum): continue
        out.append((k, cum[j])); taken.append(cum[j])
    for m in maneuvers:
        j = m.get("begin_shape_index")
        if TURNS.get(m.get("type")) != "left" or j is None or j >= len(cum): continue
        if any(abs(cum[j] - t) < 8 for t in taken): continue   # a left at a light or stop sign: counted there
        out.append(("left", cum[j]))
    return [{"kind": k, "grade": approach_grade(elev, interval, d, total),
             "at": _point_at(shape, cum, d - min(25, d / 2))} for k, d in out]

def hill_seconds(points, hills):
    """Seconds the hills add (or take off) for these stop points, with a HILLS preset."""
    if not hills: return 0.0
    s = 0.0
    for p in points:
        g = p["grade"]
        if g is None: continue
        if g >= UP_FROM: s += CHANCE[p["kind"]] * hills["up"](g)
        elif g <= DOWN_FROM: s -= CHANCE[p["kind"]] * hills["down"](WEIGHTS[p["kind"]])
    return s

def score(time_s, c, w=WEIGHTS, hills=None):
    return time_s + sum(w[k] * c[k] for k in w) + hill_seconds(c.get("points", ()), hills)

def stops(c): return c["signal"] + c["stop"]

def measure(actor, trip):
    """{signal, stop, left, right, uturn, points, heights} for one Valhalla trip (its edges walked with
    trace_attributes). points: where it may stop, with the slope; heights: False when the map has none."""
    leg = trip["legs"][0]
    length_m = trip["summary"]["length"] * (1609.344 if trip["summary"].get("units") == "miles" else 1000.0)
    interval = max(10.0, min(30.0, round(length_m / 4000.0)))     # height every 10 m (30 m on very long drives)
    edges, elev = [], []
    try:
        ta = json.loads(actor.trace_attributes(json.dumps({"encoded_polyline": leg["shape"], "shape_format": "polyline6", "costing": "auto",
                                                           "shape_match": "edge_walk", "elevation_interval": interval,
                                                           "filters": {"attributes": ATTRS, "action": "include"}})))
        edges, elev = ta.get("edges", []), ta.get("elevation") or []
    except Exception:
        pass
    if elev and max(elev) <= NO_DATA: elev = []        # a map built without heights
    c = count(edges, leg["maneuvers"])
    c["points"] = stop_points(edges, leg["maneuvers"], decode6(leg["shape"]), elev, interval) if edges else []
    c["heights"] = bool(elev)
    return c

def uphill(c):
    return [p for p in c.get("points", ()) if p["grade"] is not None and p["grade"] >= UP_FROM]

def downhill(c):
    return [p for p in c.get("points", ()) if p["grade"] is not None and p["grade"] <= DOWN_FROM]

def candidates(actor, req, quick=False, hills=None):
    """Every route worth comparing, each once: [(trip, counts, source)], the fastest first. source:
    "fastest", "alt" (Valhalla's alternatives to it), "manual" (asked for with fewer turns, highways) or
    "hills" (asked for again with the worst hill starts left out)."""
    def ask(costing_options, alternates, extra=None):
        r = json.loads(actor.route(json.dumps(A.merge(req, costing_options, (extra or {}).get("exclude_locations"), alternates=alternates))))
        return [r["trip"]] + [a["trip"] for a in r.get("alternates", [])]
    seen, out = set(), []
    def add(trips):
        for t, src in trips:
            key = (round(t["summary"]["length"], 2), round(t["summary"]["time"]))
            if key in seen: continue
            seen.add(key)
            out.append((t, measure(actor, t), src))
    if not quick:                                        # the fastest first (a reroute while driving skips it)
        got = ask(None, 2); add([(got[0], "fastest")] + [(t, "alt") for t in got[1:]])
    add([(t, "manual") for t in ask(MANUAL_COSTING, 1 if quick else 2)])
    if hills and any(c[1]["heights"] for c in out):
        avoid = []                                       # approaches left out so far (they add up)
        for _ in range(1 if quick else HILL_ROUNDS):
            best = best_manual(out, hills)
            worst = sorted(uphill(best[1]), key=lambda p: -CHANCE[p["kind"]] * hills["up"](p["grade"]))
            new = [p["at"] for p in worst if p["at"] not in avoid][:HILL_AVOID_MAX]
            if not new: break
            avoid += new
            try:
                got = ask(MANUAL_COSTING, 0 if quick else 1, {"exclude_locations": [{"lon": x, "lat": y} for x, y in avoid]})
            except Exception:
                break                                    # no way around: keep what we have
            n = len(out); add([(t, "hills") for t in got])
            if len(out) == n: break
    return out

def best_manual(cands, hills=None):
    """The lowest "time + stops (+ hills)" score among the candidates no more than MAX_EXTRA longer than the first."""
    limit = cands[0][0]["summary"]["time"] * (1 + MAX_EXTRA)
    return min((c for c in cands if c[0]["summary"]["time"] <= limit), key=lambda c: score(c[0]["summary"]["time"], c[1], hills=hills))

def info_of(c, fastest=None):
    return {"stops": stops(c), "signals": c["signal"], "turns": c["left"] + c["right"] + c["uturn"],
            "uphill": len(uphill(c)) if c.get("heights") else None, "downhill": len(downhill(c)) if c.get("heights") else None,
            **({"fastest": fastest} if fastest is not None else {})}

def plan(actor, req, quick=False, hills=None):
    """The fewer-stops route for a Valhalla route request (two locations). Returns (trip, info):
    info = {stops, signals, turns, uphill, downhill, fastest: {time, stops, uphill}} for the screen.
    hills: a HILLS preset (preset("balanced")), or None to leave hills out."""
    cands = candidates(actor, req, quick, hills)
    t, c, _ = best_manual(cands, hills)
    f = cands[0][1]
    return t, {**info_of(c), "fastest": {"time": round(cands[0][0]["summary"]["time"]), "stops": stops(f),
                                         "uphill": len(uphill(f)) if f.get("heights") else None} if not quick else None,
               "candidates": len(cands)}
