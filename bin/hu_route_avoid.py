"""
Roads to keep off, asked for on the way (voice commands: "avoid all major roads", "traffic ahead").

  roads   highways - freeways and divided highways (Valhalla's use_highways 0)
          major    - those and the other big through roads (US / state highways: primary): Valhalla is
                     asked with freeways avoided, a few ways are compared (its alternatives and ways bent to
                     either side), and the one with the least major road wins - a little less for every
                     minute more, never more than MAX_EXTRA longer than the first, and never one with more
                     freeway on it than the first
          tolls, unpaved, ferries - Valhalla's own options
  around  the stretch of the route ahead to go around (traffic, a wreck, a closed road): points on it
          (exclude_locations). When there's no other way, the route is made without it (around_failed).

They travel in the route request (route_request in bin/hu-bridge.py): costing_options.auto and
exclude_locations. The route styles and the camera avoidance add their own options with merge(), so a
road the driver said to avoid stays avoided whatever else is asked.
"""
import json, math

ROADS = ("major", "highways", "tolls", "unpaved", "ferries")
MAJOR = {"motorway", "trunk", "primary"}
FREEWAY = {"motorway", "trunk"}
MAX_EXTRA = 0.6            # at most 60 % longer than the first way found without the big roads
TIME_COST = 0.25           # major-road share given up per 100 % extra time
AROUND_MAX = 60

def clean(roads):
    return sorted({r for r in (roads or []) if r in ROADS})

def costing(roads):
    """The Valhalla auto costing options for these roads to avoid."""
    c = {}
    if "highways" in roads or "major" in roads: c["use_highways"] = 0.0
    if "tolls" in roads: c["use_tolls"] = 0.0
    if "ferries" in roads: c["use_ferry"] = 0.0
    if "unpaved" in roads: c["exclude_unpaved"] = True
    return c

def around_locations(pts):
    """[[lon, lat, heading?], ...] from the map -> exclude_locations (each on the road going that way)."""
    out = []
    for p in (pts or [])[:AROUND_MAX]:
        try:
            lon, lat = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (-180 <= lon <= 180 and -90 <= lat <= 90): continue
        loc = {"lon": lon, "lat": lat}
        if len(p) > 2 and p[2] is not None: loc.update(heading=int(p[2]) % 360, heading_tolerance=45)
        out.append(loc)
    return out

def merge(req, costing=None, exclude=None, **extra):
    """req with a style's / the cameras' own costing options and exclusions added - what the driver asked
    to avoid (already in req) wins, and their exclusions are kept."""
    mine = ((req.get("costing_options") or {}).get("auto") or {})
    co = {**(costing or {}), **mine}
    out = {**req, **extra, "costing_options": {"auto": co} if co else {}}
    ex = list(req.get("exclude_locations") or []) + list(exclude or [])
    if ex: out["exclude_locations"] = ex
    else: out.pop("exclude_locations", None)
    return out

def decode6(s):
    coords, idx, lat, lon = [], 0, 0, 0
    while idx < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[idx]) - 63; idx += 1
                result |= (b & 0x1F) << shift; shift += 5
                if b < 0x20: break
            d = ~(result >> 1) if result & 1 else (result >> 1)
            if which == 0: lat += d
            else: lon += d
        coords.append((lon / 1e6, lat / 1e6))
    return coords

def major_share(actor, trip, classes=MAJOR):
    """How much of a trip is on major roads (0..1), by length (or on these road classes)."""
    try:
        ta = json.loads(actor.trace_attributes(json.dumps({"encoded_polyline": trip["legs"][0]["shape"], "shape_format": "polyline6",
                                                           "costing": "auto", "shape_match": "walk_or_snap",
                                                           "filters": {"attributes": ["edge.road_class", "edge.length"], "action": "include"}})))
    except Exception:
        return 1.0                                       # (can't tell: counted as the worst, never picked for it)
    tot = sum(e.get("length") or 0 for e in ta.get("edges", [])) or 1.0
    return sum(e.get("length") or 0 for e in ta.get("edges", []) if e.get("road_class") in classes) / tot

def _through(req, lon, lat):
    locs = req["locations"]
    return {**req, "locations": [locs[0], {"lon": lon, "lat": lat, "type": "through", "radius": 2000}, locs[-1]]}

def plan_major(actor, req, quick=False):
    """(trip, info) off the major roads as far as it's worth: info = {major: % of the way, candidates}."""
    def ask(r, extra=None, alternates=0):
        try:
            got = json.loads(actor.route(json.dumps(merge(r, {"use_highways": 0.0, **(extra or {})}, alternates=alternates))))
        except Exception:
            return []
        return [got["trip"]] + [a["trip"] for a in got.get("alternates", [])]
    seen, cands = set(), []
    def add(trips):
        for t in trips:
            if len(t.get("legs", [])) != 1: continue
            k = (round(t["summary"]["length"], 2), round(t["summary"]["time"]))
            if k in seen: continue
            seen.add(k); cands.append((t, major_share(actor, t), major_share(actor, t, FREEWAY)))
    add(ask(req, None, 0 if quick else 2))
    if not cands: raise RuntimeError("no route")
    if not quick:
        a, b = req["locations"][0], req["locations"][-1]
        k = math.cos(math.radians((a["lat"] + b["lat"]) / 2))
        dx, dy = (b["lon"] - a["lon"]) * k, b["lat"] - a["lat"]; D = math.hypot(dx, dy)
        if D * 111195 > 3000:
            mx, my = (a["lon"] + b["lon"]) / 2, (a["lat"] + b["lat"]) / 2
            for off in (0.15, -0.15):
                px, py = -dy / D * off * D, dx / D * off * D
                add(ask(_through(req, mx + px / k, my + py)))
    t0 = cands[0][0]["summary"]["time"] or 1; fw0 = cands[0][2]
    ok = [c for c in cands if c[0]["summary"]["time"] <= t0 * (1 + MAX_EXTRA) and c[2] <= fw0 + 0.02]
    t, share, _ = min(ok, key=lambda c: c[1] + TIME_COST * max(0.0, c[0]["summary"]["time"] - t0) / t0)
    return t, {"major": round(100 * share), "candidates": len(cands)}
