#!/usr/bin/env python3
"""
Race tracks for track mode (apps/nav/track.js): every road course and kart track OpenStreetMap has in the
region's extract, with its outline, for the head unit to recognise a track on arrival and draw it.

    python maps/build-tracks.py hu-maps-work/us-latest.osm.pbf -o HEADUNIT_MAPS/tracks.json.gz

What's a track: ways tagged highway=raceway (the track itself, pit lanes, paddock roads) and leisure=track
with sport=motor / karting, joined where they share points; named from their own names or the nearest named
track area / point (sport=motor or karting) within 1.5 km. Left out: drag strips, motocross, horse, bicycle,
running and RC tracks (by tag or name), drag strips by their shape too (one straight line, no loop), and
anything under MIN_LENGTH_M. A start/finish line isn't in the map:
the head unit asks for it on the first visit (and keeps it).

Works in pieces, so a big extract (the whole US is 12 GB) can be read a few minutes at a time and picked up
again where it stopped (--seconds: stop after about that long; run again to continue). The work goes to
--work (default: beside the output), and is reused while the extract is the same file.

Output: {"version": 1, "built", "source", "tracks": [{"id", "name", "kind": "road"|"kart", "bbox": [w, s, e, n],
"length_m", "lines": [[[lon, lat], ...], ...]}]} (lines simplified to ~3 m, gzip-compressed JSON).
"""
import argparse, gzip, json, math, os, re, struct, sys, time, zlib
from pathlib import Path

MIN_LENGTH_M = 300
NAME_RADIUS_M = 1500
SIMPLIFY_M = 3.0
SPORTS_OK = {"motor", "motorsport", "karting", "motor_racing", "autocross", "racing"}
SPORTS_NO = {"drag_racing", "motocross", "horse_racing", "cycling", "running", "athletics", "rc_car", "model_aerodrom",
             "bmx", "dog_racing", "equestrian", "speedway", "skateboard", "ice_racing", "kart_cross"}
NAME_NO = re.compile(r"drag ?(way|strip|racing)|\bmx\b|motocross|motor ?cross|\bhorse|\bbmx\b|\brc\b|r/c|radio control|"
                     r"bicycle|velodrome|running track|dog track|mud bog|off[- ]?road park", re.I)
CHUNK_BLOBS = 400

def log(*a): print(*a, flush=True)

# ---------------------------------------------------------------- reading the .pbf in pieces
def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]; i += 1; v |= (c & 0x7F) << s; s += 7
        if c < 0x80: return v, i

def blob_index(path):
    """[(offset, length, type)] of every blob (header + data) - from the headers only (seeks past the data)."""
    out = []
    with open(path, "rb") as f:
        off = 0
        while True:
            n = f.read(4)
            if len(n) < 4: break
            hl = struct.unpack(">I", n)[0]; h = f.read(hl)
            i, typ, size = 0, "", 0
            while i < len(h):
                key, i = _varint(h, i); field, wt = key >> 3, key & 7
                if wt == 2:
                    ln, i = _varint(h, i)
                    if field == 1: typ = h[i:i + ln].decode()
                    i += ln
                elif wt == 0:
                    v, i = _varint(h, i)
                    if field == 3: size = v
                else: raise ValueError("unexpected blob header")
            f.seek(size, 1); total = 4 + hl + size
            out.append((off, total, typ)); off += total
    return out

def chunk_file(path, index, a, b, dest):
    """A small .pbf: the file's header blob and blobs a..b (a .pbf is just blobs one after another)."""
    with open(path, "rb") as f, open(dest, "wb") as o:
        hdr = next(x for x in index if x[2] == "OSMHeader")
        f.seek(hdr[0]); o.write(f.read(hdr[1]))
        for off, ln, typ in index[a:b]:
            if typ != "OSMData": continue
            f.seek(off); o.write(f.read(ln))

# ---------------------------------------------------------------- the two passes
def _keep_way(tags):
    hw, le, sp = tags.get("highway"), tags.get("leisure"), set((tags.get("sport") or "").split(";"))
    if sp & SPORTS_NO or NAME_NO.search(tags.get("name") or ""): return None
    if hw == "raceway": return "track"
    if le == "track" and sp & SPORTS_OK: return "track"
    if tags.get("name") and sp & SPORTS_OK: return "area"                 # the track's grounds: its name
    return None

def pass_ways(chunk, st):
    import osmium
    from osmium.filter import TagFilter
    fp = osmium.FileProcessor(str(chunk), osmium.osm.NODE | osmium.osm.WAY).with_filter(
        TagFilter(("highway", "raceway"), ("leisure", "track"), ("sport", "motor"), ("sport", "karting"), ("sport", "motorsport"),
                  ("sport", "motor_racing"), ("sport", "autocross")))
    for o in fp:
        tags = dict(o.tags)
        if o.is_node():
            sp = set((tags.get("sport") or "").split(";"))
            if tags.get("name") and sp & SPORTS_OK and not sp & SPORTS_NO and not NAME_NO.search(tags["name"]):
                st["points"].append([round(o.location.lon, 6), round(o.location.lat, 6), tags["name"], "karting" in sp])
            continue
        kind = _keep_way(tags)
        if not kind: continue
        st["ways"].append({"id": o.id, "kind": kind, "name": tags.get("name") or "", "kart": "karting" in (tags.get("sport") or ""),
                           "nodes": [n.ref for n in o.nodes]})

def pass_nodes(chunk, need, st):
    import osmium
    from osmium.filter import IdFilter
    fp = osmium.FileProcessor(str(chunk), osmium.osm.NODE).with_filter(IdFilter(need))
    for o in fp:
        if o.location.valid(): st["loc"][str(o.id)] = [round(o.location.lon, 6), round(o.location.lat, 6)]

# ---------------------------------------------------------------- putting tracks together
def _m(a, b):
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * 111195.0

def simplify(pts, tol=SIMPLIFY_M):
    if len(pts) < 3: return pts
    if len(pts) > 3 and pts[0] == pts[-1]:                # a closed loop: each half on its own (the ends are the same point)
        h = len(pts) // 2
        return simplify(pts[:h + 1], tol) + simplify(pts[h:], tol)[1:]
    lat0 = sum(p[1] for p in pts) / len(pts); k = math.cos(math.radians(lat0))
    xy = [(p[0] * k * 111195.0, p[1] * 111195.0) for p in pts]
    keep = [False] * len(pts); keep[0] = keep[-1] = True; stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop(); (x1, y1), (x2, y2) = xy[a], xy[b]; L = math.hypot(x2 - x1, y2 - y1) or 1e-9
        best, bi = -1.0, None
        for i in range(a + 1, b):
            d = abs((x2 - x1) * (y1 - xy[i][1]) - (x1 - xy[i][0]) * (y2 - y1)) / L
            if d > best: best, bi = d, i
        if bi is not None and best > tol: keep[bi] = True; stack += [(a, bi), (bi, b)]
    return [p for p, k_ in zip(pts, keep) if k_]

def drag_strip(lines):
    """A drag strip, not a circuit: no line closes a loop and the longest runs nearly straight end to end."""
    if any(_m(l[0], l[-1]) < 30 for l in lines if len(l) > 3): return False
    l = max(lines, key=lambda l: sum(_m(a, b) for a, b in zip(l, l[1:])))
    run = sum(_m(a, b) for a, b in zip(l, l[1:])) or 1
    return _m(l[0], l[-1]) / run > 0.85 and run > 250

def assemble(ways, loc, points):
    parent = {}
    def find(x):
        while parent.setdefault(x, x) != x: parent[x] = parent[parent[x]]; x = parent[x]
        return x
    tw = [w for w in ways if w["kind"] == "track"]
    for w in tw:
        for n in w["nodes"][1:]: parent[find(n)] = find(w["nodes"][0])
    comps = {}
    for w in tw:
        line = [loc[str(n)] for n in w["nodes"] if str(n) in loc]
        if len(line) >= 2: comps.setdefault(find(w["nodes"][0]), []).append((w, line))
    areas = []
    for w in ways:
        if w["kind"] == "area" and w["name"]:
            line = [loc[str(n)] for n in w["nodes"] if str(n) in loc]
            if line: areas.append((sum(p[0] for p in line) / len(line), sum(p[1] for p in line) / len(line), w["name"], w["kart"]))
    named = areas + [tuple(p) for p in points]
    out = []
    for c in comps.values():
        lines = [l for _, l in c]; allp = [p for l in lines for p in l]
        length = sum(_m(a, b) for l in lines for a, b in zip(l, l[1:]))
        if length < MIN_LENGTH_M or drag_strip(lines): continue
        bbox = [min(p[0] for p in allp), min(p[1] for p in allp), max(p[0] for p in allp), max(p[1] for p in allp)]
        mid = [(bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2]
        names = {}
        for w, l in c:
            if w["name"]: names[w["name"]] = names.get(w["name"], 0) + sum(_m(a, b) for a, b in zip(l, l[1:]))
        near = sorted((_m(mid, (x, y)), n, kart) for x, y, n, kart in named if _m(mid, (x, y)) < NAME_RADIUS_M)
        name = near[0][1] if near else max(names, key=names.get) if names else ""
        if NAME_NO.search(name): continue
        kart = any(w["kart"] for w, _ in c) or (near and near[0][2]) or bool(re.search(r"kart", name, re.I))
        out.append({"name": name or "Race track", "kind": "kart" if kart else "road", "bbox": [round(v, 6) for v in bbox],
                    "length_m": round(length), "lines": [simplify(l) for l in lines]})
    out.sort(key=lambda t: (t["bbox"][1], t["bbox"][0]))
    for t in out:                                         # (stable across rebuilds: where it is, not a running number)
        t["id"] = "%.4f_%.4f" % ((t["bbox"][1] + t["bbox"][3]) / 2, (t["bbox"][0] + t["bbox"][2]) / 2)
    return out

# ---------------------------------------------------------------- the build, a piece at a time
def build(pbf, out, work, seconds=None, chunk_blobs=CHUNK_BLOBS):
    """True when tracks.json.gz is written; False when it stopped to be continued (--seconds)."""
    pbf, out, work = Path(pbf), Path(out), Path(work); work.mkdir(parents=True, exist_ok=True)
    stamp = f"{pbf.stat().st_size}-{int(pbf.stat().st_mtime)}"
    stf = work / "tracks-state.json"
    st = json.loads(stf.read_text()) if stf.exists() else {}
    if st.get("stamp") != stamp:
        log(f"tracks: indexing {pbf.name}"); idx = blob_index(pbf)
        st = {"stamp": stamp, "index": idx, "phase": "ways", "next": 0, "ways": [], "points": [], "loc": {}}
    t0 = time.monotonic(); idx = [tuple(x) for x in st["index"]]; tmp = work / "tracks-chunk.osm.pbf"
    def save():
        tmpf = stf.with_suffix(".tmp"); tmpf.write_text(json.dumps(st)); os.replace(tmpf, stf)
    try:
        while st["phase"] in ("ways", "nodes"):
            a = st["next"]
            if a >= len(idx):
                if st["phase"] == "ways":
                    st["phase"], st["next"] = "nodes", 0
                    log(f"tracks: {len(st['ways'])} ways, {len(st['points'])} named points; now their positions"); save(); continue
                st["phase"] = "assemble"; save(); break
            if seconds is not None and time.monotonic() - t0 > seconds:
                log(f"tracks: stopped at {a}/{len(idx)} blobs ({st['phase']}); run again to continue"); save(); return False
            b = min(len(idx), a + chunk_blobs); chunk_file(pbf, idx, a, b, tmp)
            if st["phase"] == "ways": pass_ways(tmp, st)
            else: pass_nodes(tmp, sorted({n for w in st["ways"] for n in w["nodes"]} - {int(k) for k in st["loc"]}), st)
            st["next"] = b; save()
    finally:
        tmp.unlink(missing_ok=True)
    tracks = assemble(st["ways"], st["loc"], st["points"])
    out.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "built": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": "OpenStreetMap contributors (ODbL)", "tracks": tracks}
    tmpo = out.with_suffix(".part"); tmpo.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode(), 9)); os.replace(tmpo, out)
    log(f"tracks: {len(tracks)} tracks ({sum(t['kind'] == 'kart' for t in tracks)} kart) -> {out} ({out.stat().st_size // 1024} KB)")
    return True                                         # (the work is kept: a rebuild from the same extract only joins them again)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pbf"); ap.add_argument("-o", "--out", default="tracks.json.gz")
    ap.add_argument("--work", help="where the work in progress is kept (default: beside the output)")
    ap.add_argument("--seconds", type=float, help="stop after about this long (run again to continue)")
    a = ap.parse_args()
    sys.exit(0 if build(a.pbf, a.out, a.work or Path(a.out).parent / "tracks-work", a.seconds) else 3)
