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
point with the minute it was there. Between two points at least LEG_MIN minutes apart, the router's
fastest way and its time are worked out; how much longer the drive really took (ratio) says how slow
traffic was. Every road of that stretch gets its usual speed divided by that ratio, in the hour of the
week it was driven (Central time unless --tz). A stretch is skipped when it can't be what was driven
(faster than the router allows by a lot, a stop in it - much slower than possible - or a whole drive
whose roads add up far from the distance Timeline measured). Minute times are coarse, so each counts
for WEIGHT of a GPS-learned sample.
"""
import argparse, json, math, re, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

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
    actor = Actor(get_config(tile_extract=args.tiles, tile_dir="", verbose=False))
    drives, pts = read_timeline(args.timeline)
    import bisect
    times = [p[0] for p in pts]
    agg, roads = {}, {}
    st = {"drives": len(drives), "used": 0, "skipped_short": 0, "skipped_distance": 0, "legs": 0, "legs_skipped": 0, "no_route": 0}
    t_start = time.time()
    for n, dv in enumerate(drives):
        if dv["m"] and dv["m"] < 1500 or (dv["t1"] - dv["t0"]).total_seconds() < 180:
            st["skipped_short"] += 1; continue
        i, j = bisect.bisect_right(times, dv["t0"]), bisect.bisect_left(times, dv["t1"])
        seq = [(dv["t0"], dv["a"])] + [pts[k] for k in range(i, j)] + [(dv["t1"], dv["b"])]
        legs, cur = [], seq[0]
        for p in seq[1:]:                                    # stretches at least LEG_MIN minutes long
            if (p[0] - cur[0]).total_seconds() >= LEG_MIN * 60 or p is seq[-1]:
                if dist_m(cur[1], p[1]) >= 500 and (p[0] - cur[0]).total_seconds() >= 120: legs.append((cur, p))
                cur = p
        out, total_m = [], 0.0
        for a, b in legs:
            req = {"locations": [{"lat": a[1][0], "lon": a[1][1]}, {"lat": b[1][0], "lon": b[1][1]}], "costing": "auto"}
            try:
                trip = json.loads(actor.route(json.dumps(req)))["trip"]
            except Exception:
                st["no_route"] += 1; continue
            secs = (b[0] - a[0]).total_seconds(); free = trip["summary"]["time"]; total_m += trip["summary"]["length"] * 1000
            ratio = secs / max(free, 1)
            if not RATIO[0] <= ratio <= RATIO[1]:
                st["legs_skipped"] += 1; continue
            ta = json.loads(actor.trace_attributes(json.dumps({"encoded_polyline": trip["legs"][0]["shape"], "shape_format": "polyline6",
                    "costing": "auto", "shape_match": "map_snap", "trace_options": {"search_radius": 10, "gps_accuracy": 5},
                    "filters": {"attributes": ["edge.id", "edge.way_id", "edge.begin_heading", "edge.speed", "edge.begin_shape_index",
                                               "shape"], "action": "include"}})))
            shape = ta.get("shape")
            if isinstance(shape, str):
                from valhalla.utils import decode_polyline
                shape = [(p[1], p[0]) for p in decode_polyline(shape)]
            h = bucket(a[0] + (b[0] - a[0]) / 2, tz)
            out.append((h, ratio, ta.get("edges") or [], shape or []))
        if not out: continue
        if dv["m"] and total_m and not 0.65 <= total_m / dv["m"] <= 1.5:        # the roads worked out aren't the drive
            st["skipped_distance"] += 1; continue
        st["used"] += 1; st["legs"] += len(out)
        for h, ratio, edges, shape in out:
            for e in edges:
                if e.get("id") is None or not e.get("speed"): continue
                kph = e["speed"] / ratio
                s = agg.setdefault((e["id"], h), [0.0, 0.0]); s[0] += kph * WEIGHT; s[1] += WEIGHT
                if e["id"] not in roads:
                    bi = e.get("begin_shape_index"); p = shape[bi] if shape and bi is not None and bi < len(shape) else None
                    p = (p.get("lat"), p.get("lon")) if isinstance(p, dict) else p
                    roads[e["id"]] = [e["id"], e.get("way_id"), e.get("begin_heading"),
                                      round(p[1], 5) if p else None, round(p[0], 5) if p else None, e["speed"]]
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
