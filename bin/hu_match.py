"""
Which road the car is really on, from its last GPS fixes (Valhalla's map matching), for rerouting.

A GPS fix can land 30-60 m to the side - on a highway, right on the frontage road next to the main lanes
(or the other direction's lanes). The map then thinks the car left the route, and a new route from that
fix starts on the frontage road; the car is still on the main lanes, so it's "off" again: a reroute loop.

Map matching looks at the last ~20 s of fixes as one path: a car on the main lanes can't be on the
frontage road a second later without an exit ramp, so the jump is put back on the main lanes. The map
then either keeps the route (the matched spot is on it: GPS drift, no reroute) or routes from the matched
spot, on the road the car is on, in its direction.

    match(actor, trail) -> {"ok", "pos": [lon, lat], "heading", "off_m", "road"} or {"ok": False, "why"}
trail: [[lon, lat, unix time, eph or None], ...], oldest first (positions are used here only, never kept).
"""
import json, math

MIN_POINTS = 4
ATTRS = ["edge.begin_heading", "edge.end_heading", "edge.names", "edge.length",
         "matched.point", "matched.type", "matched.edge_index", "matched.distance_from_trace_point",
         "matched.distance_along_edge"]

def _dist(a, b):
    """Metres between two [lon, lat] points."""
    k = math.pi / 180
    x = (b[0] - a[0]) * k * math.cos((a[1] + b[1]) / 2 * k); y = (b[1] - a[1]) * k
    return math.hypot(x, y) * 6371000

def _heading(e, frac):
    """The road's direction at a point part-way along an edge (0..1)."""
    h0, h1 = e.get("begin_heading"), e.get("end_heading")
    if h0 is None: return h1
    if h1 is None: return h0
    d = ((h1 - h0 + 540) % 360) - 180
    return (h0 + d * max(0.0, min(1.0, frac))) % 360

def request(trail):
    pts, accs = [], []
    for p in trail:
        q = {"lon": float(p[0]), "lat": float(p[1])}
        if len(p) > 2 and p[2] is not None: q["time"] = int(p[2])
        pts.append(q)
        if len(p) > 3 and p[3] is not None: accs.append(float(p[3]))
    acc = max(8.0, min(40.0, sorted(accs)[len(accs) // 2] if accs else 15.0))
    return {"shape": pts, "costing": "auto", "shape_match": "map_snap",
            "trace_options": {"gps_accuracy": acc, "search_radius": max(50.0, acc * 3)},
            "filters": {"attributes": ATTRS, "action": "include"}}

def match(actor, trail):
    trail = [p for p in (trail or []) if isinstance(p, (list, tuple)) and len(p) >= 2][-25:]
    if len(trail) < MIN_POINTS: return {"ok": False, "why": "few_points"}
    if _dist(trail[0], trail[-1]) < 30: return {"ok": False, "why": "not_moving"}
    raw = actor.trace_attributes(json.dumps(request(trail)))
    r = json.loads(raw) if isinstance(raw, str) else raw
    mp, edges = r.get("matched_points") or [], r.get("edges") or []
    for i in range(len(mp) - 1, -1, -1):                  # the newest fix that matched a road
        m = mp[i]
        if m.get("type") != "matched" or m.get("edge_index") is None or m["edge_index"] >= len(edges): continue
        e = edges[m["edge_index"]]
        frac = (m.get("distance_along_edge") or 0) if (m.get("distance_along_edge") or 0) <= 1 else 0.5
        if len(mp) - 1 - i > 3: break                         # (only old fixes matched: not where the car is now)
        pos = [m["lon"], m["lat"]]
        return {"ok": True, "pos": pos, "heading": _heading(e, frac), "off_m": round(_dist(pos, trail[-1][:2]), 1),
                "age": len(mp) - 1 - i, "road": (e.get("names") or [None])[0]}
    return {"ok": False, "why": "no_match"}
