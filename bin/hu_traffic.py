"""
Traffic for routing and arrival times, online or not.

Valhalla takes a speed for each road (each direction of it) from, best first: live traffic, a week's
profile, the day / night averages, the map's own default. This fills the first with what's known now:

  - live: TomTom's traffic flow (when the head unit has internet during a drive - a phone hotspot, or
    the home / work Wi-Fi at the start) and TxDOT's DriveTexas road closures (free, statewide)
  - when there's no internet: a prediction for this hour of the week, from every traffic speed seen
    before (each TomTom answer, and the car's own GPS speed on the roads it drives), kept per road
  - live wins over the prediction while it's fresh (LIVE_TTL); closures until DriveTexas says they end

How it reaches Valhalla: traffic.tar next to the routing tiles, a file with one 8-byte speed per road
direction for every tile (Valhalla's own live-traffic format, read from memory while it routes). Writing a
road's speed into it changes the next route at once - no new tiles. It's created sparse (only the roads
written take room on the SD card). Routes ask for it with date_time "current" (bin/hu-bridge.py).

    TrafficTar(path)             open (mmap) a traffic.tar; .set(edge, kph), .close_road(edge), .clear(edge)
    build_skeleton(tiles, out)   a traffic.tar for a routing tiles tar (the tiles' index.bin, their headers)
    Profile(db)                  speeds seen, by road and hour of the week (sqlite); .add(), .predict()
    pack(kph) / unpack(raw)      Valhalla's TrafficSpeed bits

Edge ids are Valhalla GraphIds (level | tile << 3 | index << 25), from map matching (trace_attributes
edge.id). They change when the map is rebuilt: the profile also keeps each road's OSM way id, heading and
a point on it, and finds it again in new tiles (Profile.remap). No trips are kept: per road, per hour of
the week, an average speed. Nothing of it goes into the diagnostics but counts.
"""
import json, math, mmap, os, sqlite3, struct, tarfile, threading, time
from pathlib import Path

BLOCK = tarfile.BLOCKSIZE
INDEX = "index.bin"
ENTRY = struct.Struct("<QLL")                       # (data offset, tile id, size): tiles' and traffic's index.bin
HEADER = struct.Struct("<2Q4I")                     # traffic tile: tile id, last update, edge count, version, spare x2
SPEED = struct.Struct("<Q")
VERSION = 3
GRAPHTILE_SKIP = 40                                 # graph tile header: the edge count's bit field starts here
UNKNOWN = 127                                       # (7-bit speed: "no speed")
LIVE_TTL = 15 * 60                                  # seconds a live speed is used before the prediction takes over

# ---------------------------------------------------------------- TrafficSpeed (valhalla/baldr/traffic_tile.h)
#  overall_encoded_speed:7  encoded_speed1:7  encoded_speed2:7  encoded_speed3:7  breakpoint1:8  breakpoint2:8
#  congestion1:6  congestion2:6  congestion3:6  has_incidents:1  spare:1        (low bits first)
# Speeds in 2 km/h steps; breakpoint1 0 = no live data for this edge (the file starts all zeros).
def pack(kph, congestion=0, incident=False):
    """One speed over the whole edge; kph 0 = closed."""
    s = max(0, min(UNKNOWN - 1, int(round(kph / 2))))
    if kph > 0: s = max(1, s)
    c = max(0, min(63, int(congestion)))
    v = s | s << 7 | UNKNOWN << 14 | UNKNOWN << 21 | 255 << 28 | 0 << 36 | c << 44 | int(bool(incident)) << 62
    return v

def unpack(v):
    return {"overall": (v & 127) * 2, "speed1": (v >> 7 & 127) * 2, "breakpoint1": v >> 28 & 255,
            "congestion1": v >> 44 & 63, "incident": bool(v >> 62 & 1), "valid": (v >> 28 & 255) != 0}

def congestion(kph, free_kph):
    """Valhalla's congestion level 1 (free) .. 63 (stopped) from the speed and the free-flow speed."""
    if not free_kph or kph is None: return 0
    return max(1, min(63, int(round(1 + 62 * max(0.0, 1 - kph / free_kph)))))

def split_edge(edge):
    """GraphId -> (tile id = level | tile << 3, index of the edge in its tile)."""
    return edge & 0x1FFFFFF, edge >> 25

# ---------------------------------------------------------------- the file
def _read_index(f):
    f.seek(0); h = tarfile.TarInfo.frombuf(f.read(BLOCK), tarfile.ENCODING, "surrogateescape")
    if h.name != INDEX: return None
    raw = f.read(h.size)
    return [ENTRY.unpack_from(raw, i) for i in range(0, len(raw) - ENTRY.size + 1, ENTRY.size)]

def _tar_header(name, size, mtime):
    t = tarfile.TarInfo(name); t.size = size; t.mtime = int(mtime); t.type = tarfile.REGTYPE; t.mode = 0o644
    return t.tobuf(tarfile.USTAR_FORMAT)

def build_skeleton(tiles_tar, out, progress=None, stop=None):
    """traffic.tar for every tile of tiles_tar: index.bin, then per tile a header and its edges' zero speeds.
    The zeros are left as holes (a sparse file). Written beside out and renamed over it when complete."""
    tiles_tar, out = Path(tiles_tar), Path(out)
    with open(tiles_tar, "rb") as f:
        index = _read_index(f)
        if index is None: raise ValueError(f"{tiles_tar}: no index.bin first (bin/hu_valhalla_tar.py)")
        counts = []
        for n, (off, tid, size) in enumerate(sorted(index, key=lambda e: e[1])):
            f.seek(off + GRAPHTILE_SKIP); bits = struct.unpack("<Q", f.read(8))[0]
            counts.append((tid, bits >> 21 & 0x1FFFFF))
            if progress and n % 2000 == 0: progress(n, len(index))
            if stop and stop(): return False
    now = time.time(); tmp = out.with_name(out.name + ".part")
    entries, pos = [], BLOCK + ((ENTRY.size * len(counts) + BLOCK - 1) // BLOCK) * BLOCK
    for tid, n in counts:
        size = HEADER.size + SPEED.size * n
        entries.append((pos + BLOCK, tid, size, n)); pos += BLOCK + ((size + BLOCK - 1) // BLOCK) * BLOCK
    with open(tmp, "wb") as f:
        f.write(_tar_header(INDEX, ENTRY.size * len(entries), now))
        f.write(b"".join(ENTRY.pack(off, tid, size) for off, tid, size, _ in entries))
        for off, tid, size, n in entries:
            level, rest = tid & 7, tid >> 3
            name = f"{level}/{rest // 1000000:03d}/{rest // 1000 % 1000:03d}/{rest % 1000:03d}.gph" if level == 2 else \
                   f"{level}/{rest // 1000:03d}/{rest % 1000:03d}.gph"
            f.seek(off - BLOCK); f.write(_tar_header(name, size, now))
            f.write(HEADER.pack(tid, 0, n, VERSION, 0, 0))          # the speeds after it: a hole (zeros)
        f.truncate(pos + 2 * BLOCK)                                   # (tar ends with two zero blocks)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, out)
    return True

def skeleton_fits(tiles_tar, out):
    """The traffic.tar was made for these tiles (same tile ids, and newer than them)."""
    try:
        if Path(out).stat().st_mtime < Path(tiles_tar).stat().st_mtime: return False
        with open(tiles_tar, "rb") as a, open(out, "rb") as b:
            return sorted(e[1] for e in _read_index(a)) == sorted(e[1] for e in _read_index(b))
    except (OSError, TypeError, ValueError):
        return False

class TrafficTar:
    """A traffic.tar opened for writing speeds (Valhalla reads the same file while it routes)."""
    def __init__(self, path):
        self.path = Path(path); self.f = open(self.path, "r+b")
        idx = _read_index(self.f)
        if idx is None: raise ValueError(f"{path}: not a traffic extract")
        self.tiles = {tid: (off, size) for off, tid, size in idx}
        self.mm = mmap.mmap(self.f.fileno(), 0)
        self.lock = threading.Lock()
    def _at(self, edge):
        tid, i = split_edge(edge)
        t = self.tiles.get(tid)
        if not t: return None
        off, size = t
        n = HEADER.unpack_from(self.mm, off)[2]
        return off + HEADER.size + SPEED.size * i if i < n else None
    def write(self, edge, raw):
        at = self._at(edge)
        if at is None: return False
        with self.lock: SPEED.pack_into(self.mm, at, raw)
        return True
    def read(self, edge):
        at = self._at(edge)
        return None if at is None else SPEED.unpack_from(self.mm, at)[0]
    def set(self, edge, kph, free_kph=None, incident=False):
        return self.write(edge, pack(kph, congestion(kph, free_kph), incident))
    def close_road(self, edge):
        return self.write(edge, pack(0, 63, True))
    def clear(self, edge):
        return self.write(edge, 0)
    def touch(self):
        """Stamp the tiles' last-update time (seconds) - for the diagnostics."""
        now = int(time.time())
        with self.lock:
            for off, _ in self.tiles.values(): struct.pack_into("<Q", self.mm, off + 8, now)
    def flush(self):
        try: self.mm.flush()
        except (OSError, ValueError): pass
    def close(self):
        try: self.mm.close(); self.f.close()
        except (OSError, ValueError): pass

# ---------------------------------------------------------------- the profile (what was seen before)
BUCKETS = 168                                        # hours of the week, Monday 0:00 = 0 (local time)
def bucket(t=None):
    lt = time.localtime(time.time() if t is None else t)
    return lt.tm_wday * 24 + lt.tm_hour

class Profile:
    """Average speeds per road (edge) and hour of the week, from every source, in sqlite.
    Each new speed moves the average by at least 1/MAX_N of the difference, so old patterns fade."""
    MAX_N = 30
    PRIOR = 1.0
    def __init__(self, path):
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL"); self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS road (edge INTEGER PRIMARY KEY, way INTEGER, heading INTEGER, lon REAL, lat REAL,
                                             free_kph REAL, map TEXT);
            CREATE TABLE IF NOT EXISTS speed (edge INTEGER, hour INTEGER, kph REAL, n REAL, src TEXT, t INTEGER,
                                              PRIMARY KEY (edge, hour));
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
            CREATE INDEX IF NOT EXISTS speed_hour ON speed (hour);""")
        if "base_kph" not in [r[1] for r in self.db.execute("PRAGMA table_info(road)")]:
            self.db.execute("ALTER TABLE road ADD COLUMN base_kph REAL"); self.db.commit()
        self.lock = threading.Lock()
    def meta(self, k, v=None):
        with self.lock:
            if v is None:
                r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r and r[0]
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, str(v))); self.db.commit()
    def road(self, edge, way=None, heading=None, lon=None, lat=None, free_kph=None, map_id=None, base_kph=None):
        """Remember where a road is (to find it again in a new map), its free-flow speed and the map's speed for it."""
        with self.lock:
            self.db.execute("""INSERT INTO road (edge, way, heading, lon, lat, free_kph, map, base_kph) VALUES (?,?,?,?,?,?,?,?)
                               ON CONFLICT(edge) DO UPDATE SET
                               way=coalesce(excluded.way, way), heading=coalesce(excluded.heading, heading),
                               lon=coalesce(excluded.lon, lon), lat=coalesce(excluded.lat, lat),
                               free_kph=coalesce(excluded.free_kph, free_kph), map=coalesce(excluded.map, map),
                               base_kph=coalesce(excluded.base_kph, base_kph)""",
                            (edge, way, None if heading is None else int(heading), None if lon is None else round(lon, 5),
                             None if lat is None else round(lat, 5), free_kph, map_id, base_kph))
            self.db.commit()
    def add(self, samples, t=None, src="gps"):
        """samples: [(edge, kph, weight), ...] seen at time t."""
        h = bucket(t); now = int(time.time() if t is None else t)
        with self.lock:
            for edge, kph, wgt in samples:
                if kph is None or kph < 0 or kph > 250: continue
                r = self.db.execute("SELECT kph, n FROM speed WHERE edge=? AND hour=?", (edge, h)).fetchone()
                if r:
                    n = min(self.MAX_N, r[1] + wgt); k = r[0] + (kph - r[0]) * wgt / n
                    self.db.execute("UPDATE speed SET kph=?, n=?, src=?, t=? WHERE edge=? AND hour=?", (k, n, src, now, edge, h))
                else:
                    self.db.execute("INSERT INTO speed VALUES (?,?,?,?,?,?)", (edge, h, kph, wgt, src, now))
            self.db.commit()
    def import_seed(self, seed, map_id, same_map, src="timeline"):
        """A starting profile made elsewhere (tools/timeline-traffic.py): roads [edge, way, heading, lon, lat,
        base_kph] and speeds [edge, hour, kph, weight], merged like seen speeds. Made on the same map (built
        stamp): its road ids are this map's; else they're found again (remap)."""
        roads, speeds = seed.get("roads") or [], seed.get("speeds") or []
        tag = map_id if same_map else "seed"
        with self.lock:
            for r in roads:
                edge, way, heading, lon, lat, base = (list(r) + [None] * 6)[:6]
                self.db.execute("""INSERT INTO road (edge, way, heading, lon, lat, map, base_kph) VALUES (?,?,?,?,?,?,?)
                                   ON CONFLICT(edge) DO UPDATE SET way=coalesce(way, excluded.way), heading=coalesce(heading, excluded.heading),
                                   lon=coalesce(lon, excluded.lon), lat=coalesce(lat, excluded.lat), base_kph=coalesce(base_kph, excluded.base_kph),
                                   map=CASE WHEN map IS NULL THEN excluded.map ELSE map END""",
                                (int(edge), way, None if heading is None else int(heading), lon, lat, tag, base))
            for edge, hour, kph, w in speeds:
                if not (0 <= int(hour) < BUCKETS) or not (0 < float(kph) < 250) or float(w) <= 0: continue
                r = self.db.execute("SELECT kph, n FROM speed WHERE edge=? AND hour=?", (int(edge), int(hour))).fetchone()
                if r:
                    n = min(self.MAX_N, r[1] + w); k = r[0] + (kph - r[0]) * w / n
                    self.db.execute("UPDATE speed SET kph=?, n=? WHERE edge=? AND hour=?", (k, n, int(edge), int(hour)))
                else:
                    self.db.execute("INSERT INTO speed VALUES (?,?,?,?,?,?)", (int(edge), int(hour), float(kph), float(w), src, int(time.time())))
            self.db.commit()
        return len(roads), len(speeds)
    def predict(self, hour=None):
        """{edge: kph} for this hour of the week; roads with nothing for it borrow the same hour of the
        other weekdays (Mon-Fri) or weekend days, then the hours either side. Pulled toward the map's own
        speed for the road by one sample's worth (PRIOR): one jam seen once doesn't make that hour slow
        every week; seen again and again, it does."""
        h = bucket() if hour is None else hour
        day, hr = divmod(h, 24)
        same = [d for d in (range(5) if day < 5 else (5, 6)) if d != day]
        hours = sorted({h} | {d * 24 + hr for d in same} | {day * 24 + x for x in (hr - 1, hr + 1) if 0 <= x < 24})
        with self.lock:
            rows = self.db.execute(f"SELECT edge, hour, kph, n FROM speed WHERE hour IN ({','.join('?' * len(hours))})", hours).fetchall()
            base = dict(self.db.execute("SELECT edge, base_kph FROM road WHERE base_kph IS NOT NULL").fetchall())
        best = {}
        for edge, hh, kph, n in rows:
            d, x = divmod(hh, 24)
            rank = 0 if hh == h else 1 if (x == hr and d in same) else 2 if (d == day and abs(x - hr) == 1) else None
            if rank is None: continue
            b = best.get(edge)
            if b is None or rank < b[0]: best[edge] = [rank, kph * n, n]
            elif rank == b[0]: b[1] += kph * n; b[2] += n
        out = {}
        for e, (rank, s, n) in best.items():
            if n <= 0: continue
            w = self.PRIOR * (1 + rank)                     # (borrowed hours count for less)
            out[e] = round((s + base[e] * w) / (n + w), 1) if e in base else round(s / n, 1)
        return out
    def free_speeds(self):
        with self.lock:
            return dict(self.db.execute("SELECT edge, free_kph FROM road WHERE free_kph IS NOT NULL").fetchall())
    def counts(self):
        with self.lock:
            roads = self.db.execute("SELECT count(DISTINCT edge) FROM speed").fetchone()[0]
            by = dict(self.db.execute("SELECT src, count(*) FROM speed GROUP BY src").fetchall())
            hours = self.db.execute("SELECT count(DISTINCT hour) FROM speed").fetchone()[0]
        return {"roads": roads, "hours": hours, "by_source": by}
    def remap(self, actor, map_id, limit=200):
        """After a map update: each road's new edge id, from its point, heading and OSM way (locate).
        Returns (moved, lost)."""
        with self.lock:
            rows = self.db.execute("SELECT edge, way, heading, lon, lat FROM road WHERE map IS NOT ? LIMIT ?",
                                   (map_id, limit)).fetchall()
        moved = lost = 0
        for edge, way, heading, lon, lat in rows:
            new = None
            if lon is not None and way:
                try:
                    r = json.loads(actor.locate(json.dumps({"locations": [{"lon": lon, "lat": lat}], "costing": "auto", "verbose": True})))
                    for e in (r[0].get("edges") or []):
                        wid = (e.get("edge_info") or {}).get("way_id"); gid = (e.get("edge_id") or {}).get("value")
                        hd = e.get("heading")                    # (the road's direction at the point)
                        if wid == way and gid is not None and (heading is None or hd is None or abs(((hd - heading + 540) % 360) - 180) < 60):
                            new = gid; break
                except Exception:
                    new = None
            with self.lock:
                if new is None:
                    self.db.execute("DELETE FROM speed WHERE edge=?", (edge,)); self.db.execute("DELETE FROM road WHERE edge=?", (edge,)); lost += 1
                else:
                    if new != edge:
                        self.db.execute("DELETE FROM speed WHERE edge=?", (new,)); self.db.execute("DELETE FROM road WHERE edge=?", (new,))
                        self.db.execute("UPDATE speed SET edge=? WHERE edge=?", (new, edge))
                    self.db.execute("UPDATE road SET edge=?, map=? WHERE edge=?", (new, map_id, edge)); moved += 1
                self.db.commit()
        return moved, lost

# ---------------------------------------------------------------- matching lines to roads
def dist_m(a, b):
    k = math.pi / 180
    x = (b[0] - a[0]) * k * math.cos((a[1] + b[1]) / 2 * k); y = (b[1] - a[1]) * k
    return math.hypot(x, y) * 6371000

def densify(coords, step=40.0):
    out = [list(coords[0])]
    for a, b in zip(coords, coords[1:]):
        d = dist_m(a, b); n = max(1, int(d // step))
        for i in range(1, n + 1):
            out.append([a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n])
    return out

def match_line(actor, coords, radius=25.0):
    """The roads (directed edges, in the line's direction) under a line [[lon, lat], ...]:
    [{"edge", "way", "length_km", "heading", "lon", "lat", "speed"}], or [] when it doesn't fit roads."""
    pts = densify(coords)
    if len(pts) < 2: return []
    req = {"shape": [{"lon": p[0], "lat": p[1]} for p in pts[:400]], "costing": "auto", "shape_match": "map_snap",
           "trace_options": {"search_radius": radius, "gps_accuracy": 10},
           "filters": {"attributes": ["edge.id", "edge.way_id", "edge.length", "edge.begin_heading", "edge.speed",
                                      "matched.type", "matched.edge_index", "matched.point"], "action": "include"}}
    try:
        r = json.loads(actor.trace_attributes(json.dumps(req)))
    except Exception:
        return []
    mp = r.get("matched_points") or []
    good = sum(1 for m in mp if m.get("type") == "matched")
    if not mp or good < 0.8 * len(mp): return []             # (a line that isn't on roads: not used)
    where = {}
    for m in mp:
        i = m.get("edge_index")
        if m.get("type") == "matched" and i is not None and i not in where: where[i] = (m.get("lon"), m.get("lat"))
    out = []
    for i, e in enumerate(r.get("edges") or []):
        if e.get("id") is None or i not in where: continue
        lon, lat = where[i]
        out.append({"edge": e["id"], "way": e.get("way_id"), "length_km": e.get("length"), "heading": e.get("begin_heading"),
                    "lon": lon, "lat": lat, "speed": e.get("speed")})
    return out

def bearing(a, b):
    k = math.pi / 180
    y = math.sin((b[0] - a[0]) * k) * math.cos(b[1] * k)
    x = math.cos(a[1] * k) * math.sin(b[1] * k) - math.sin(a[1] * k) * math.cos(b[1] * k) * math.cos((b[0] - a[0]) * k)
    return (math.degrees(math.atan2(y, x)) + 360) % 360

def to_line(p, line):
    """(metres from point p to the polyline, index of the nearest segment)."""
    best = (float("inf"), 0)
    for i, (a, b) in enumerate(zip(line, line[1:])):
        k = math.cos(p[1] * math.pi / 180)
        ax, ay, bx, by, px, py = a[0] * k, a[1], b[0] * k, b[1], p[0] * k, p[1]
        dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
        d = dist_m(p, [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t])
        if d < best[0]: best = (d, i)
    return best

def angle(a, b):
    return abs(((a - b + 540) % 360) - 180)

# ---------------------------------------------------------------- online sources
TOMTOM_FLOW = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/12/json?point={lat:.6f},{lon:.6f}&unit=KMPH&openLr=false&key={key}"
DRIVETEXAS = ("https://services.arcgis.com/KTcxiTD9dsQw4r7Z/ArcGIS/rest/services/DriveTexas_Lines/FeatureServer/0/query"
              "?where=1%3D1&geometry={w:.4f},{s:.4f},{e:.4f},{n:.4f}&geometryType=esriGeometryEnvelope&inSR=4326"
              "&spatialRel=esriSpatialRelIntersects&outFields=OBJECTID,CNSTRNT_TYPE_CD,TRVL_DRCT_CD,COND_START_TS,"
              "COND_END_TS,CNSTRNT_DELAY_FLAG&outSR=4326&resultRecordCount=2000&f=geojson")
# DriveTexas condition types: closed (a closure, high water) or slower (a share of the road's usual speed)
DT_CLOSED = {"Z", "F"}
DT_SLOWER = {"A": 0.5, "I": 0.6, "D": 0.7}          # accident, snow / ice, damage; construction: 0.75 when it delays
DT_BEARING = {"N": 0, "E": 90, "S": 180, "W": 270}

def http_get(url, timeout=8):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Pi4B-HeadUnit"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

def online_now():
    """Internet right now (NetworkManager's own check), without sending anything."""
    import shutil, subprocess
    if shutil.which("nmcli"):
        try:
            r = subprocess.run(["nmcli", "-t", "-f", "CONNECTIVITY", "general"], capture_output=True, text=True, timeout=4)
            return r.stdout.strip() == "full"
        except (OSError, subprocess.SubprocessError):
            pass
    import socket
    try: socket.create_connection(("api.tomtom.com", 443), timeout=3).close(); return True
    except OSError: return False

# ---------------------------------------------------------------- the engine (bin/hu-bridge.py runs it)
class Engine:
    """Everything above, run every CYCLE seconds by the bridge (cycle()), plus what it's told: the car's
    GPS fixes (fix()), the route being driven (set_route() / end_route())."""
    CYCLE = 30
    AHEAD_M, STEP_M = 25000, 2000                       # live speeds asked for this far along the route, this far apart
    PER_CYCLE = 4                                       # TomTom questions at most per cycle
    DT_EVERY = 15 * 60                                  # DriveTexas: every 15 minutes while online
    def __init__(self, folder, tiles_tar, with_actor, enabled, key_file, log=None, usage=None, http=None, online=None,
                 status_file=None, conf=None, now=time.time, media_root=None, manifest=None):
        self.dir = Path(folder); self.dir.mkdir(parents=True, exist_ok=True)
        self.tiles, self.tar_path = Path(tiles_tar), self.dir / "traffic.tar"
        self.with_actor, self.enabled, self.key_file = with_actor, enabled, Path(key_file)
        self.log = log or (lambda *a: None); self.usage = usage or (lambda *a, **k: None)
        self.http, self.online_fn, self.now = http or http_get, online or online_now, now
        self.status_file = Path(status_file) if status_file else None
        self.inbox = self.dir / "import"                  # starting profiles: tools/push-traffic.py puts them here
        self.media_root = Path(media_root) if media_root else None      # (or a USB stick: traffic-seed*.json at its top)
        self.manifest = Path(manifest) if manifest else self.dir.parent / "maps" / "manifest.json"
        conf = conf or {}
        self.month_cap, self.day_cap = int(conf.get("TRAFFIC_TOMTOM_MONTH", 15000)), int(conf.get("TRAFFIC_TOMTOM_DAY", 600))
        self.profile = Profile(self.dir / "profile.sqlite")
        with self.profile.lock:
            self.profile.db.executescript("""
                CREATE TABLE IF NOT EXISTS event (id TEXT PRIMARY KEY, kind TEXT, start INTEGER, end INTEGER, seen INTEGER,
                                                  bbox TEXT, edges TEXT);
                CREATE TABLE IF NOT EXISTS written (edge INTEGER PRIMARY KEY);""")
        self.tar = None; self.tar_map = None; self.counts = {}; self._pred = None; self.building = None; self.live = {}; self.route = None; self.cover = []
        self.fixes, self.learned_to = [], 0.0
        self._online = (0.0, False); self._dt_at = 0.0; self._dt_box = None
        self.written = {}; self.st = {"error": "", "tomtom_at": None, "drivetexas_at": None, "learned_at": None}
        self.lock = threading.RLock()

    # ---- the file
    def map_id(self):
        try: st = self.tiles.stat(); return f"{st.st_size}-{int(st.st_mtime)}"
        except OSError: return None
    def ready(self):
        """traffic.tar there and made for the routing tiles in use (built in the background if not)."""
        if self.tar is not None and self.tar_map == self.map_id(): return True
        if not self.tiles.exists(): return False
        if self.tar_path.exists() and skeleton_fits(self.tiles, self.tar_path):
            self._open(); return True
        if self.building is None:
            self.building = {"done": 0, "of": 0}
            threading.Thread(target=self._build, name="traffic-build", daemon=True).start()
        return False
    def _build(self):
        try:
            self.log("traffic: making traffic.tar for the routing tiles")
            def prog(n, of): self.building.update(done=n, of=of)
            build_skeleton(self.tiles, self.tar_path, prog)
            self.log("traffic: traffic.tar ready")
        except Exception as e:
            self.st["error"] = f"build: {e}"[:200]; self.log(f"traffic: couldn't make traffic.tar: {e}")
        finally:
            self.building = None
    def _open(self):
        if self.tar: self.tar.close()
        self.tar = TrafficTar(self.tar_path); self.tar_map = self.map_id()
        with self.profile.lock:                          # what an earlier start wrote: stale now (live gone, or a new map)
            old = [r[0] for r in self.profile.db.execute("SELECT edge FROM written").fetchall()]
        for e in old: self.tar.clear(e)
        self._save_written({})
        if self.profile.meta("map") != self.tar_map:     # a new map: its road ids changed
            with self.profile.lock: self.profile.db.execute("DELETE FROM event"); self.profile.db.commit()
            self.profile.meta("map", self.tar_map)
    def actor_extract(self):
        """For the bridge's Valhalla config: the traffic.tar to read (None while there's none yet)."""
        return str(self.tar_path) if self.tar is not None else None

    # ---- what the bridge tells it
    def fix(self, lon, lat, speed, t=None):
        if lon is None or lat is None: return
        with self.lock:
            self.fixes.append((lon, lat, time.time() if t is None else t, speed or 0.0))
            if len(self.fixes) > 240: del self.fixes[:-240]
    def set_route(self, shape, secs=None):
        if not shape or len(shape) < 2: return
        cum = [0.0]
        for a, b in zip(shape, shape[1:]): cum.append(cum[-1] + dist_m(a, b))
        with self.lock:
            self.route = {"shape": [list(p) for p in shape], "cum": cum, "edges": None, "at": self.now(),
                          "until": self.now() + max(1800, 2.5 * (secs or 0)), "along": 0.0}
            self.cover = []
    def end_route(self):
        with self.lock: self.route = None; self.cover = []

    # ---- the cycle
    def cycle(self):
        on = self.enabled()
        if not on:
            if self.written and self.tar: self.apply(clear=True)
            self._status(on=False); return
        if not self.ready(): self._status(on=True); return
        mid = self.map_id(); self.st["error"] = ""
        try:
            moved, lost = self.with_actor(lambda a: self.profile.remap(a, mid))
            if moved or lost: self.log(f"traffic: new map: {moved} roads found again, {lost} gone")
        except Exception as e:
            self.log(f"traffic: remap: {e}")
        try: self.imports()
        except Exception as e: self.st["error"] = f"import: {e}"[:200]
        if self.route and self.now() > self.route["until"]: self.end_route()
        try: self.learn()
        except Exception as e: self.st["error"] = f"learn: {e}"[:200]
        if self.online():
            try: self.tomtom()
            except Exception as e: self.st["error"] = self._scrub(f"tomtom: {e}")
            try: self.drivetexas()
            except Exception as e: self.st["error"] = self._scrub(f"drivetexas: {e}")
        self.apply(); self._status(on=True)

    def imports(self):
        """Starting profiles waiting in the inbox or on a USB stick: merged once each (by content)."""
        import hashlib
        files = sorted(self.inbox.glob("*.json")) if self.inbox.exists() else []
        if self.media_root and self.media_root.exists():
            files += sorted(self.media_root.glob("*/traffic-seed*.json"))
        done = json.loads(self.profile.meta("imported") or "[]"); n = 0
        for f in files:
            try:
                if f.stat().st_size > 300 << 20: continue
                raw = f.read_bytes(); h = hashlib.sha1(raw).hexdigest()[:16]
                if h not in done:
                    seed = json.loads(raw)
                    if seed.get("format") != 1 or not isinstance(seed.get("speeds"), list): raise ValueError("not a traffic seed")
                    try: built = json.loads(self.manifest.read_text()).get("built")
                    except (OSError, ValueError): built = None
                    roads, speeds = self.profile.import_seed(seed, self.map_id(), bool(built) and seed.get("built") == built,
                                                             src=str(seed.get("source", "seed"))[:20])
                    done = (done + [h])[-50:]; self.profile.meta("imported", json.dumps(done)); self._pred = None; n += 1
                    self.st["imported"] = {"roads": roads, "speeds": speeds, "at": int(self.now()), "source": seed.get("source")}
                    self.log(f"traffic: imported {f.name}: {roads} roads, {speeds} road-hours"); self.usage("traffic_import", roads=roads, speeds=speeds)
                if f.parent == self.inbox: f.unlink()
            except (OSError, ValueError) as e:
                self.st["error"] = f"import {f.name}: {e}"[:200]
                if f.parent == self.inbox: f.rename(f.with_suffix(".bad"))
        return n

    def online(self):
        t, v = self._online
        if self.now() - t > 60: v = bool(self.online_fn()); self._online = (self.now(), v)
        return v
    def key(self):
        try: k = self.key_file.read_text().strip()
        except OSError: return ""
        return k if k.isalnum() and 16 <= len(k) <= 64 else ""
    def _scrub(self, msg):
        k = self.key()
        return (msg.replace(k, "<key>") if k else msg)[:200]

    # ---- the car's own speeds
    def learn(self):
        """The car's own speed on each road it just drove (the last CYCLE seconds of fixes, matched to roads;
        a few seconds before them too, so the match starts on the right road). Parked: nothing."""
        prev = self.learned_to
        with self.lock:
            fx = [f for f in self.fixes if f[2] > prev - 10]
        new = [f for f in fx if f[2] > prev]
        if len(new) < 15: return 0
        self.learned_to = new[-1][2]
        if sum(1 for f in new if f[3] > 1.0) < 5 or dist_m(new[0][:2], new[-1][:2]) < 50: return 0
        req = {"shape": [{"lon": f[0], "lat": f[1], "time": int(f[2])} for f in fx], "costing": "auto", "shape_match": "map_snap",
               "trace_options": {"search_radius": 35, "gps_accuracy": 15},
               "filters": {"attributes": ["edge.id", "edge.way_id", "edge.begin_heading", "edge.speed", "matched.type",
                                          "matched.edge_index", "matched.point"], "action": "include"}}
        try:
            r = self.with_actor(lambda a: json.loads(a.trace_attributes(json.dumps(req))))
        except Exception:
            return 0                                    # (fixes that fit no road: nothing learned)
        edges, mp = r.get("edges") or [], r.get("matched_points") or []
        per = {}
        for f, m in zip(fx, mp):
            i = m.get("edge_index")
            if f[2] <= prev or m.get("type") != "matched" or i is None or i >= len(edges): continue
            per.setdefault(i, []).append((f, m))
        samples, mid = [], self.map_id()
        for i, pts in per.items():
            e = edges[i]
            if e.get("id") is None or len(pts) < 3: continue
            kph = sum(p[0][3] for p in pts) / len(pts) * 3.6          # (once a second: the average = distance / time)
            samples.append((e["id"], round(kph, 1), min(1.0, len(pts) / 20)))
            m = pts[0][1]
            self.profile.road(e["id"], e.get("way_id"), e.get("begin_heading"), m.get("lon"), m.get("lat"), map_id=mid, base_kph=e.get("speed"))
        if samples:
            self.profile.add(samples, t=new[-1][2], src="gps"); self.st["learned_at"] = int(self.now())
        return len(samples)

    # ---- live: TomTom along the route ahead
    def budget_ok(self):
        month, day = time.strftime("%Y-%m"), time.strftime("%Y-%m-%d")
        if self.profile.meta("tt_month") != month: self.profile.meta("tt_month", month); self.profile.meta("tt_month_n", 0)
        if self.profile.meta("tt_day") != day: self.profile.meta("tt_day", day); self.profile.meta("tt_day_n", 0)
        return int(self.profile.meta("tt_month_n") or 0) < self.month_cap and int(self.profile.meta("tt_day_n") or 0) < self.day_cap
    def _count(self):
        for k in ("tt_month_n", "tt_day_n"): self.profile.meta(k, int(self.profile.meta(k) or 0) + 1)
    def _route_edges(self):
        rt = self.route
        if rt["edges"] is None:
            req = {"shape": [{"lon": p[0], "lat": p[1]} for p in rt["shape"]], "costing": "auto", "shape_match": "edge_walk",
                   "filters": {"attributes": ["edge.id", "edge.way_id", "edge.begin_heading", "edge.speed", "edge.begin_shape_index",
                                              "edge.end_shape_index"], "action": "include"}}
            try:
                r = self.with_actor(lambda a: json.loads(a.trace_attributes(json.dumps(req))))
            except Exception:
                req["shape_match"] = "map_snap"
                r = self.with_actor(lambda a: json.loads(a.trace_attributes(json.dumps(req))))
            out = []
            for e in r.get("edges") or []:
                b, en = e.get("begin_shape_index"), e.get("end_shape_index")
                if e.get("id") is None or b is None or en is None: continue
                b, en = min(b, len(rt["cum"]) - 1), min(en, len(rt["cum"]) - 1)
                out.append({"edge": e["id"], "way": e.get("way_id"), "heading": e.get("begin_heading"), "speed": e.get("speed"),
                            "a": rt["cum"][b], "b": rt["cum"][en], "p": rt["shape"][b]})
            rt["edges"] = out
        return rt["edges"]
    def _along(self):
        """How far along the route the car is (the route point nearest the last fix)."""
        rt = self.route
        with self.lock: last = self.fixes[-1] if self.fixes else None
        if not last: return rt["along"]
        best, bi = float("inf"), None
        for i, p in enumerate(rt["shape"]):
            if rt["cum"][i] < rt["along"] - 500: continue
            d = dist_m(p, last[:2])
            if d < best: best, bi = d, i
            if rt["cum"][i] > rt["along"] + 30000: break
        if bi is not None and best < 300: rt["along"] = rt["cum"][bi]
        return rt["along"]
    def _point_at(self, s):
        rt = self.route; c = rt["cum"]
        for i in range(len(c) - 1):
            if c[i + 1] >= s:
                k = (s - c[i]) / ((c[i + 1] - c[i]) or 1); a, b = rt["shape"][i], rt["shape"][i + 1]
                return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k], bearing(a, b)
        return rt["shape"][-1], bearing(rt["shape"][-2], rt["shape"][-1])
    def tomtom(self):
        key = self.key()
        if not key or not self.route: return 0
        edges = self._route_edges(); now = self.now()
        if not edges: return 0
        s0 = self._along(); end = min(self.route["cum"][-1], s0 + self.AHEAD_M)
        self.cover = [c for c in self.cover if c[2] > now and c[1] > s0]
        asked = 0; s = s0 + 100
        while s < end and asked < self.PER_CYCLE:
            if any(a <= s <= b for a, b, _ in self.cover): s += self.STEP_M / 2; continue
            if not self.budget_ok(): self.st["error"] = "tomtom: this month's / today's limit reached"; break
            p, hd = self._point_at(s)
            raw = self.http(TOMTOM_FLOW.format(lat=p[1], lon=p[0], key=key)); self._count(); asked += 1
            d = json.loads(raw).get("flowSegmentData") or {}
            line = [[c["longitude"], c["latitude"]] for c in ((d.get("coordinates") or {}).get("coordinate") or [])]
            a = b = s
            if len(line) >= 2:                          # the part of the route under TomTom's road segment
                near, seg = to_line(p, line)
                same = angle(bearing(line[seg], line[seg + 1]), hd) < 75
                lo = hi = None
                for e in edges:
                    if e["b"] < s - 20000 or e["a"] > s + 20000: continue
                    if to_line(e["p"], line)[0] < 30:
                        lo = e["a"] if lo is None else min(lo, e["a"]); hi = e["b"] if hi is None else max(hi, e["b"])
                if lo is not None and near < 60: a, b = min(lo, s - 150), max(hi, s + 150)
                else: a, b = s - 150, s + 150
                if same and near < 60 and (d.get("confidence") or 0) >= 0.5:
                    kph, free = d.get("currentSpeed"), d.get("freeFlowSpeed")
                    closed = bool(d.get("roadClosure")); obs, mid = [], self.map_id()
                    for e in edges:
                        if e["b"] > a and e["a"] < b and to_line(e["p"], line)[0] < 40:
                            self.live[e["edge"]] = (0 if closed else kph, free, now + LIVE_TTL, "tomtom")
                            if not closed and kph is not None:
                                obs.append((e["edge"], kph, 1.0))
                                self.profile.road(e["edge"], e.get("way"), e.get("heading"), e["p"][0], e["p"][1], free_kph=free, map_id=mid,
                                                  base_kph=e.get("speed"))
                    if obs: self.profile.add(obs, src="tomtom")
            self.cover.append((a, b, now + LIVE_TTL - 120)); s = b + 100
        if asked:
            self.st["tomtom_at"] = int(now); self.usage("traffic_live", asked=asked, live=sum(1 for v in self.live.values() if v[2] > now))
        return asked

    # ---- closures: DriveTexas (TxDOT)
    def drivetexas(self):
        now = self.now()
        if now - self._dt_at < self.DT_EVERY: return 0
        box = self._box()
        if not box: return 0
        self._dt_at = now
        data = json.loads(self.http(DRIVETEXAS.format(w=box[0], s=box[1], e=box[2], n=box[3]), timeout=15))
        got, added = set(), 0
        with self.profile.lock:
            known = {r[0]: r[1] for r in self.profile.db.execute("SELECT id, end FROM event").fetchall()}
        for f in data.get("features") or []:
            pr = f.get("properties") or {}; code = (pr.get("CNSTRNT_TYPE_CD") or "").strip().upper()
            if code == "C" and (pr.get("CNSTRNT_DELAY_FLAG") or "").upper() == "Y": factor = 0.75
            elif code in DT_CLOSED: factor = 0.0
            else: factor = DT_SLOWER.get(code)
            if factor is None: continue
            start = (pr.get("COND_START_TS") or 0) / 1000; end = (pr.get("COND_END_TS") or 0) / 1000 or None
            if start and start > now + 3600: continue                     # (not started yet)
            if end and end < now: continue
            eid = str(pr.get("OBJECTID")); got.add(eid)
            if eid in known: 
                with self.profile.lock:
                    self.profile.db.execute("UPDATE event SET seen=?, end=? WHERE id=?", (int(now), end and int(end), eid)); self.profile.db.commit()
                continue
            g = f.get("geometry") or {}
            parts = g.get("coordinates") or []
            if g.get("type") == "LineString": parts = [parts]
            want = DT_BEARING.get((pr.get("TRVL_DRCT_CD") or "").strip().upper()[:1])
            hit = []
            for part in parts:
                if len(part) < 2: continue
                for line in (part, part[::-1]):
                    if want is not None and angle(bearing(line[0], line[-1]), want) > 90: continue
                    for e in self.with_actor(lambda a, l=line: match_line(a, l, radius=20)):
                        kph = 0 if factor == 0 else round((e.get("speed") or 50) * factor)
                        hit.append([e["edge"], kph, e.get("speed")])
            if not hit: continue
            xs = [c[0] for p in parts for c in p]; ys = [c[1] for p in parts for c in p]
            with self.profile.lock:
                self.profile.db.execute("INSERT OR REPLACE INTO event VALUES (?,?,?,?,?,?,?)",
                                        (eid, code, int(start or now), end and int(end), int(now),
                                         json.dumps([min(xs), min(ys), max(xs), max(ys)]), json.dumps(hit)))
                self.profile.db.commit()
            added += 1
        with self.profile.lock:                          # gone from DriveTexas (cleared) where it was just asked about
            for eid, bb in self.profile.db.execute("SELECT id, bbox FROM event").fetchall():
                b = json.loads(bb)
                if eid not in got and b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1]:
                    self.profile.db.execute("DELETE FROM event WHERE id=?", (eid,))
            self.profile.db.commit()
        self.st["drivetexas_at"] = int(now)
        return added
    def _box(self):
        if self.route:
            xs = [p[0] for p in self.route["shape"]]; ys = [p[1] for p in self.route["shape"]]
            return [min(xs) - 0.02, min(ys) - 0.02, max(xs) + 0.02, max(ys) + 0.02]
        with self.lock: last = self.fixes[-1] if self.fixes else None
        if last: return [last[0] - 0.3, last[1] - 0.25, last[0] + 0.3, last[1] + 0.25]
        return None

    # ---- into traffic.tar
    def apply(self, clear=False):
        """Write what's known now: closures, then live speeds, then the prediction for this hour."""
        if not self.tar: return {}
        now = self.now(); want, src = {}, {}
        if not clear:
            h = bucket(now)
            if not self._pred or self._pred[0] != h or now - self._pred[1] > 600:        # (worked out again every 10 min)
                self._pred = (h, now, self.profile.predict(h), self.profile.free_speeds())
            _, _, pred, free = self._pred
            for e, k in pred.items():
                want[e] = pack(k, congestion(k, free.get(e))); src[e] = "predicted"
            for e, (k, fr, until, s) in list(self.live.items()):
                if until <= now: del self.live[e]; continue
                want[e] = pack(k, 63 if k == 0 else congestion(k, fr or free.get(e)), k == 0); src[e] = "live"
            with self.profile.lock:
                rows = self.profile.db.execute("SELECT end, seen, edges FROM event").fetchall()
            for end, seen, edges in rows:
                if (end and end < now) or (not end and now - (seen or 0) > 24 * 3600): continue
                for e, k, base in json.loads(edges):
                    want[e] = pack(k, 63 if k == 0 else congestion(k, base), True); src[e] = "closure" if k == 0 else "incident"
        for e, raw in want.items():
            if self.written.get(e) != raw: self.tar.write(e, raw)
        for e in set(self.written) - set(want): self.tar.clear(e)
        if set(want) != set(self.written): self._save_written(want)
        self.written = want
        self.counts = {k: sum(1 for v in src.values() if v == k) for k in ("live", "predicted", "closure", "incident")}
        return self.counts
    def _save_written(self, want):
        with self.profile.lock:
            self.profile.db.execute("DELETE FROM written")
            self.profile.db.executemany("INSERT INTO written VALUES (?)", [(e,) for e in want]); self.profile.db.commit()
        self.written = dict(want)

    # ---- for Settings and the diagnostics (counts only: no key, no places)
    def status(self, on=None):
        on = self.enabled() if on is None else on
        c = getattr(self, "counts", {}) or {}
        now = self.now(); live = c.get("live", 0)
        return {"on": on, "ready": self.tar is not None, "building": dict(self.building) if self.building else None,
                "online": self._online[1], "key": bool(self.key()),
                "source": None if not on else "live" if live else "predicted" if c.get("predicted") else None,
                "roads": c, "learned": self.profile.counts(), "route": bool(self.route),
                "tomtom": {"month": int(self.profile.meta("tt_month_n") or 0) if self.profile.meta("tt_month") == time.strftime("%Y-%m") else 0,
                           "limit": self.month_cap, "at": self.st.get("tomtom_at")},
                "drivetexas_at": self.st.get("drivetexas_at"), "learned_at": self.st.get("learned_at"), "imported": self.st.get("imported"),
                "error": self._scrub(self.st.get("error") or ""), "at": int(now)}
    def _status(self, on):
        if not self.status_file: return
        try:
            tmp = self.status_file.with_suffix(".tmp"); tmp.write_text(json.dumps(self.status(on))); os.replace(tmp, self.status_file)
        except OSError:
            pass
    def forget(self):
        """Settings > Driving > Forget traffic history: the learned speeds and roads (not the key)."""
        with self.profile.lock:
            for t in ("speed", "road", "event"): self.profile.db.execute(f"DELETE FROM {t}")
            self.profile.db.commit()
        self.live.clear(); self._pred = None
        if self.tar: self.apply()
