#!/usr/bin/env python3
"""
Your past drives (a Google Maps Timeline export) -> a starting traffic profile for the head unit
(bin/hu_traffic.py), so its predictions are good from the first drive instead of after weeks.

    python3 tools/timeline-traffic.py ~/Downloads/Timeline.json HEADUNIT_MAPS/valhalla_tiles.tar -o traffic-seed.json

Runs on your computer (needs pyvalhalla, Python 3.12+ on ARM Linux / any on x86). The Timeline file never
leaves it: the result holds only, per road (each direction), an average speed for each hour of the week -
no trips, no visits, no dates. Then send it to the head unit:

    python3 tools/push-traffic.py traffic-seed.json --host miata-headunit.local      (over Wi-Fi, SSH on)
    or copy traffic-seed.json to the top of a USB stick and plug it into the head unit

How: Timeline keeps, for each drive ("in passenger vehicle"), its start and end, and every few minutes a
point with the minute it was there. The points are map matched as one path (the roads between them, the
right side of a divided highway); between two points at least LEG_MIN minutes apart, how much longer the
drive took than the roads' usual speeds allow (ratio) says how slow traffic was. Every road of that stretch gets its usual speed divided by that ratio, in the hour of the
week it was driven (Central time unless --tz). A stretch is skipped when it can't be what was driven
(faster than the router allows by a lot, a stop in it - much slower than possible - or a whole drive
whose matched roads add up far from its points' own path). Minute times are coarse, so each counts
for WEIGHT of a GPS-learned sample.
"""
import argparse, json, math, re, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

GAP_M = 15000                   # points farther apart than this: matched separately
LEG_MIN = 4.0                   # minutes between the points of one stretch (Timeline's times are whole minutes)
RATIO = (0.6, 3.0)              # the drive vs the router's free-flow time: outside this, not believed
WEIGHT = 0.3
VEHICLE = {"in passenger vehicle", "in_passenger_vehicle", "driving", "in vehicle", "in_vehicle", "in car"}

def latlon(s):
    """'geo:30.1,-95.4' or '30.1°, -95.4°' -> (lat, lon)."""
    if not s: return None
    if isinstance(s, dict): s = s.get("latLng") or s.get("point") or ""
    m = re.findall(r"-?\d+(?:\.\d+)?", str(s))
    return (float(m[0]), float(m[1])) if len(m) >= 2 else None

def when(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def dist_m(a, b):
    k = math.pi / 180
    x = (b[1] - a[1]) * k * math.cos((a[0] + b[0]) / 2 * k); y = (b[0] - a[0]) * k
    return math.hypot(x, y) * 6371000

def read_timeline(path):
    d = json.load(open(path))
    segs = d.get("semanticSegments", []) if isinstance(d, dict) else d
    drives, pts = [], []
    for s in segs:
        if "timelinePath" in s:
            t0 = when(s["startTime"])
            for p in s["timelinePath"]:
                ll = latlon(p.get("point"))
                t = when(p["time"]) if p.get("time") else t0 + timedelta(minutes=float(p.get("durationMinutesOffsetFromStartTime") or 0))
                if ll: pts.append((t, ll))
        a = s.get("activity")
        if a:
            kind = str((a.get("topCandidate") or {}).get("type", "")).lower().replace("_", " ")
            if kind in VEHICLE or kind.replace(" ", "_") in VEHICLE:
                st, en = latlon(a.get("start")), latlon(a.get("end"))
                if st and en:
                    drives.append({"t0": when(s["startTime"]), "t1": when(s["endTime"]), "a": st, "b": en,
                                   "m": float(a.get("distanceMeters") or 0)})
    pts.sort(key=lambda x: x[0])
    return drives, pts

def drive_points(dv, pts, times):
    """The drive's own points (Timeline's path, about one a minute, between its start and end time). Its
    start / end places only when they're near the path: Timeline sometimes puts them tens of km off (and its
    distance with them), the path is what was driven. Spikes (a point off to the side and back) are dropped."""
    import bisect
    i, j = bisect.bisect_left(times, dv["t0"] - timedelta(seconds=30)), bisect.bisect_right(times, dv["t1"] + timedelta(seconds=30))
    seq = [pts[k] for k in range(i, j)]
    if seq and dist_m(dv["a"], seq[0][1]) < 3000: seq.insert(0, (dv["t0"], dv["a"]))
    if seq and dist_m(dv["b"], seq[-1][1]) < 3000: seq.append((dv["t1"], dv["b"]))
    if not seq: seq = [(dv["t0"], dv["a"]), (dv["t1"], dv["b"])]
    seq = [q for k, q in enumerate(seq) if k == 0 or (q[1] != seq[k - 1][1] and q[0] > seq[k - 1][0])]
    changed = True
    while changed and len(seq) > 2:
        changed = False
        for k in range(1, len(seq) - 1):
            a, b, c = seq[k - 1][1], seq[k][1], seq[k + 1][1]
            if dist_m(a, b) + dist_m(b, c) > 2 * dist_m(a, c) + 1000:
                del seq[k]; changed = True; break
    return seq

def match_drive(actor, seq):
    """A drive's points (minutes apart) matched to roads as one path (map matching works out the roads
    between them and which side of a divided highway): (edges, matched points, shape [(lat, lon)]) or None."""
    shape = [{"lat": p[1][0], "lon": p[1][1], "time": int(p[0].timestamp())} for p in seq]
    req = {"shape": shape, "costing": "auto", "shape_match": "map_snap",
           "trace_options": {"search_radius": 75, "gps_accuracy": 35, "interpolation_distance": 10},
           "filters": {"attributes": ["edge.id", "edge.way_id", "edge.begin_heading", "edge.speed", "edge.length", "edge.begin_shape_index",
                                      "edge.source_percent_along", "edge.target_percent_along",
                                      "matched.edge_index", "matched.type", "matched.distance_along_edge", "shape"], "action": "include"}}
    try:
        r = json.loads(actor.trace_attributes(json.dumps(req)))
    except Exception:
        return None
    mp = r.get("matched_points") or []
    if len(mp) != len(seq) or sum(1 for m in mp if m.get("type") == "matched") < 0.7 * len(mp): return None
    sh = r.get("shape")
    if isinstance(sh, str):
        from valhalla.utils import decode_polyline
        sh = [(q[1], q[0]) for q in decode_polyline(sh)]
    return r.get("edges") or [], mp, sh or []

def stretches(seq, got, tz, agg, roads, st):
    """Between matched points at least LEG_MIN minutes apart: the slowdown against the roads' usual speeds,
    added to each road of the stretch for its hour of the week. Returns how many stretches counted."""
    edges, mp, shape = got
    legs = 0
    k0 = 0                                               # stretches between matched points >= LEG_MIN apart
    for k in range(1, len(seq)):
        if (seq[k][0] - seq[k0][0]).total_seconds() < LEG_MIN * 60 and k != len(seq) - 1: continue
        m0, m1 = mp[k0], mp[k]
        if m0.get("edge_index") is None or m1.get("edge_index") is None: k0 = k; continue
        i0, i1 = m0["edge_index"], m1["edge_index"]
        secs = (seq[k][0] - seq[k0][0]).total_seconds()
        if i1 < i0 or secs < 120: k0 = k; continue
        f0, f1 = (m0.get("distance_along_edge") or 0), (m1.get("distance_along_edge") or 0)
        free = 0.0
        for ei in range(i0, i1 + 1):
            e = edges[ei]                                  # (the first / last edge's length is only the part driven)
            L = (e.get("length") or 0) * 1000 / max(1e-6, (e.get("target_percent_along", 1) or 1) - (e.get("source_percent_along", 0) or 0))
            part = (f1 - f0) if i0 == i1 else (1 - f0) if ei == i0 else f1 if ei == i1 else 1.0
            if e.get("speed"): free += max(0.0, part) * L / (e["speed"] / 3.6)
        if free < 60: k0 = k; continue
        ratio = secs / free
        if not RATIO[0] <= ratio <= RATIO[1]:
            st["legs_skipped"] += 1; k0 = k; continue
        h = bucket(seq[k0][0] + (seq[k][0] - seq[k0][0]) / 2, tz); legs += 1
        for ei in range(i0, i1 + 1):
            e = edges[ei]
            if e.get("id") is None or not e.get("speed"): continue
            acc = agg.setdefault((e["id"], h), [0.0, 0.0]); acc[0] += e["speed"] / ratio * WEIGHT; acc[1] += WEIGHT
            if e["id"] not in roads:
                bi = e.get("begin_shape_index"); q = shape[bi] if shape and bi is not None and bi < len(shape) else None
                roads[e["id"]] = [e["id"], e.get("way_id"), e.get("begin_heading"),
                                  round(q[1], 5) if q else None, round(q[0], 5) if q else None, e["speed"]]
        k0 = k
    return legs

def bucket(t, tz):
    lt = t.astimezone(tz)
    return lt.weekday() * 24 + lt.hour

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("timeline"); ap.add_argument("tiles")
    ap.add_argument("-o", "--out", default="traffic-seed.json"); ap.add_argument("--tz", default="America/Chicago")
    args = ap.parse_args()
    from zoneinfo import ZoneInfo
    from valhalla import Actor, get_config
    tz = ZoneInfo(args.tz)
    cfg = get_config(tile_extract=args.tiles, tile_dir="", verbose=False)
    cfg["meili"]["default"]["breakage_distance"] = GAP_M                # (Timeline's points are minutes - km - apart)
    cfg["meili"]["default"]["max_route_distance_factor"] = 3
    cfg["mjolnir"]["max_cache_size"] = 400 * 1000 * 1000                  # (a 4 GB computer: road trips touch many tiles)
    actor = Actor(cfg)
    drives, pts = read_timeline(args.timeline)
    import bisect
    times = [p[0] for p in pts]
    agg, roads = {}, {}
    st = {"drives": len(drives), "used": 0, "skipped_short": 0, "skipped_distance": 0, "legs": 0, "legs_skipped": 0, "no_route": 0}
    t_start = time.time()
    for n, dv in enumerate(drives):
        if dv["m"] and dv["m"] < 1500 or (dv["t1"] - dv["t0"]).total_seconds() < 180:
            st["skipped_short"] += 1; continue
        seq = drive_points(dv, pts, times)
        if len(seq) < 2: st["skipped_short"] += 1; continue
        path_m = sum(dist_m(seq[k][1], seq[k + 1][1]) for k in range(len(seq) - 1))
        parts, cur = [], [seq[0]]                            # split where the points are far apart (a gap in Timeline)
        for q in seq[1:]:
            if dist_m(cur[-1][1], q[1]) > GAP_M * 0.8 or (q[0] - cur[-1][0]).total_seconds() > 1800:
                parts.append(cur); cur = []
            cur.append(q)
        parts.append(cur)
        matched = [(part, match_drive(actor, part)) for part in parts if len(part) >= 2]
        matched = [(part, g) for part, g in matched if g]
        if not matched: st["no_route"] += 1; continue
        total_m = sum((e.get("length") or 0) for _, g in matched for e in g[0]) * 1000
        if not path_m or not 0.8 <= total_m / path_m <= 1.6:               # the roads matched aren't the drive
            st["skipped_distance"] += 1; continue
        legs = sum(stretches(part, g, tz, agg, roads, st) for part, g in matched)
        if legs: st["used"] += 1; st["legs"] += legs
        if n % 50 == 0:
            print(f"  {n + 1}/{len(drives)} drives, {len(roads)} roads, {time.time() - t_start:.0f} s", flush=True)
    built = None
    man = Path(args.tiles).parent / "manifest.json"
    if man.exists():
        try: built = json.loads(man.read_text()).get("built")
        except ValueError: pass
    seed = {"format": 1, "source": "google-timeline", "built": built, "made": int(time.time()), "weight": WEIGHT,
            "roads": list(roads.values()), "speeds": [[e, h, round(s / w, 1), round(w, 2)] for (e, h), (s, w) in agg.items()],
            "stats": st}
    Path(args.out).write_text(json.dumps(seed))
    hours = len({h for _, h in agg})
    print(f"done: {st['used']} of {st['drives']} drives used ({st['legs']} stretches), {len(roads)} roads, "
          f"{len(agg)} road-hours over {hours} hours of the week -> {args.out}")
    print("skipped:", {k: v for k, v in st.items() if k.startswith(("skipped", "legs_skipped", "no_route"))})

if __name__ == "__main__":
    main()
