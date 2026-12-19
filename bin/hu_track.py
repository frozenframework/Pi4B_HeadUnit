"""
Track mode's data on the head unit (the screens and the timing are apps/nav/track.js + track-core.js).

  the tracks     MAPS_DIR/tracks.json.gz (maps/build-tracks.py: every road course and kart track OpenStreetMap
                 has, with its outline) and the places you saved yourself (an autocross lot), to recognise a
                 track on arrival: near(lon, lat).
  your places    DATA_DIR/track/places.json: per track its start/finish line, the autocross finish, the split
                 points and the all-time best lap (time + the lap itself, for the live delta next visit).
  sessions       DATA_DIR/track/sessions/<id>.jsonl: every fix as it comes (10 a second: time, position,
                 speed, heading, height, g, lap), written as it goes so a key-off loses at most a few seconds.
                 At the end: <id>.json (laps, splits, bests) and the files analysis apps read (export()):
                   .csv  every sample with lap, lap time and distance  (any spreadsheet; RaceRender)
                   .vbo  Racelogic VBOX text format                     (RaceChrono, VBOX Circuit Tools, ...)
                   .nmea $GPRMC + $GPGGA sentences                      (RaceRender, GPS tools)
                   .gpx  GPX 1.1 track with speed                       (most anything)
                 bundled as DATA_DIR/track/export/track-<vehicle>-<id>.tar.gz for the upload to your private
                 repo (bin/hu_diag_upload.py, encrypted for your Mac) and the HUEXPORT stick.

Positions stay on the head unit and in your encrypted uploads: never in the usage log or the diagnostics.
"""
import gzip, io, json, math, os, re, tarfile, threading, time
from datetime import datetime, timezone
from pathlib import Path

NEAR_M = 250                    # how close to a track's outline counts as "at the track"
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,60}$")
# Settings > Driving > Track mode > Analysis app: (name, the file to open, confirmed). Confirmed from the app's own
# documentation / forum: RaceChrono imports .vbo; VBOX Circuit Tools is .vbo's own app; RaceRender reads CSV, GPX
# and NMEA. The others weren't confirmed when this was written: their best guess first, and every format is
# always in the bundle anyway.
APPS = {
    "racechrono": ("RaceChrono", "vbo", True), "circuittools": ("VBOX Circuit Tools", "vbo", True), "racerender": ("RaceRender", "csv", True),
    "harrys": ("Harry's LapTimer", "vbo", False), "trackaddict": ("TrackAddict", "csv", False), "aim": ("AiM Race Studio", "vbo", False),
    "other": ("Other / not sure", "csv", True),
}
SAMPLE_KEYS = ("t", "lat", "lon", "v", "hdg", "alt", "gx", "gy", "lap")

def _m(a, b):
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[0] - a[0]) * k, b[1] - a[1]) * 111195.0

def _seg_m(p, a, b):
    """Metres from p to the segment a-b."""
    k = math.cos(math.radians(p[1])); ax, ay = (a[0] - p[0]) * k, a[1] - p[1]; bx, by = (b[0] - p[0]) * k, b[1] - p[1]
    dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
    return math.hypot(ax + t * dx, ay + t * dy) * 111195.0

class Tracks:
    def __init__(self, maps_dir, data_dir, vehicle=""):
        self.db_file = Path(maps_dir) / "tracks.json.gz"
        self.dir = Path(data_dir) / "track"; self.sessions = self.dir / "sessions"; self.export_dir = self.dir / "export"
        self.waiting = None     # () -> names of exports not uploaded yet (kept when pruning)
        self.vehicle = vehicle or "headunit"
        self._db, self._mt = [], None; self.lock = threading.Lock()

    # ---------------------------------------------------------------- the tracks
    def db(self):
        try: mt = self.db_file.stat().st_mtime
        except OSError: self._db, self._mt = [], None; return self._db
        if mt != self._mt:
            try: self._db = json.loads(gzip.decompress(self.db_file.read_bytes()))["tracks"]
            except (OSError, ValueError, KeyError): self._db = []
            self._mt = mt
        return self._db

    def places(self):
        try: p = json.loads((self.dir / "places.json").read_text())
        except (OSError, ValueError): p = {}
        return p if isinstance(p, dict) else {}

    def _save_places(self, p):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "places.json.tmp"; tmp.write_text(json.dumps(p)); os.replace(tmp, self.dir / "places.json")

    def near(self, lon, lat):
        """The track (or saved place) the car is at, or None: {id, name, kind, length_m, lines, place}."""
        best = None
        for t in self.db():
            w, s, e, n = t["bbox"]; pad = NEAR_M / 111195.0
            if not (w - pad / max(0.2, math.cos(math.radians(lat))) <= lon <= e + pad / max(0.2, math.cos(math.radians(lat))) and s - pad <= lat <= n + pad):
                continue
            d = min((_seg_m((lon, lat), a, b) for l in t["lines"] for a, b in zip(l, l[1:])), default=1e9)
            if d <= NEAR_M and (best is None or d < best[0]): best = (d, t)
        places = self.places()
        for pid, p in places.items():                     # your own places (an autocross lot): within NEAR_M of the start
            at = (p.get("start") or {}).get("a")
            if p.get("user") and at and _m((lon, lat), at) <= NEAR_M and (best is None or _m((lon, lat), at) < best[0]):
                best = (_m((lon, lat), at), {"id": pid, "name": p.get("name") or "", "kind": p.get("kind", "autocross"), "lines": [], "length_m": 0})
        if not best: return None
        t = best[1]
        return {"id": t["id"], "name": t["name"], "kind": t.get("kind", "road"), "length_m": t.get("length_m", 0), "lines": t.get("lines", []),
                "place": self.place(t["id"])}

    def place(self, pid):
        p = self.places().get(pid) or {}
        return {k: v for k, v in p.items() if k != "bestLap"} | ({"bestLap": p["bestLap"]} if p.get("bestLap") else {})

    def save_place(self, pid, data):
        """Merge what changed (name, mode, start, finish, splits, best, bestLap) into one place."""
        if not ID_RE.match(str(pid)): raise ValueError("bad place id")
        with self.lock:
            p = self.places(); cur = p.get(pid) or {}
            for k in ("name", "kind", "mode", "start", "finish", "splits", "user"):
                if k in data: cur[k] = data[k]
            if data.get("best") and (not cur.get("best") or data["best"] < cur["best"]):     # (only ever faster)
                cur["best"] = round(float(data["best"]), 3); cur["bestAt"] = int(time.time())
                if data.get("bestLap"): cur["bestLap"] = data["bestLap"]
            if data.get("clear_best"): cur.pop("best", None); cur.pop("bestLap", None)
            p[pid] = cur; self._save_places(p)
            return cur

    # ---------------------------------------------------------------- sessions
    def new_session(self, place_id, name, mode):
        self.sessions.mkdir(parents=True, exist_ok=True)
        base = time.strftime("%Y%m%d-%H%M%S"); sid, n = base, 1
        while (self.sessions / f"{sid}.meta.json").exists(): n += 1; sid = f"{base}-{n}"     # (two in the same second)
        meta = {"id": sid, "place": place_id, "name": name, "mode": mode, "vehicle": self.vehicle, "started": int(time.time())}
        (self.sessions / f"{sid}.meta.json").write_text(json.dumps(meta))
        return sid

    def append(self, sid, samples):
        if not ID_RE.match(str(sid)): raise ValueError("bad session id")
        rows = []
        for s in samples or []:
            if not isinstance(s, dict) or s.get("lat") is None or s.get("lon") is None or s.get("t") is None: continue
            rows.append(json.dumps({k: s.get(k) for k in SAMPLE_KEYS}, separators=(",", ":")))
        if rows:
            with open(self.sessions / f"{sid}.jsonl", "a") as f: f.write("\n".join(rows) + "\n")
        return len(rows)

    def samples(self, sid):
        out = []
        try:
            for line in open(self.sessions / f"{sid}.jsonl"):
                try: out.append(json.loads(line))
                except ValueError: pass                    # (a half-written last line after a power cut)
        except OSError: pass
        return out

    def finish(self, sid, summary, app="other"):
        """The session's summary and its export files, bundled for the upload / USB stick. -> the bundle's path."""
        if not ID_RE.match(str(sid)): raise ValueError("bad session id")
        meta = json.loads((self.sessions / f"{sid}.meta.json").read_text())
        meta.update(ended=int(time.time()), summary=summary or {}, app=app if app in APPS else "other")
        (self.sessions / f"{sid}.json").write_text(json.dumps(meta, indent=1))
        rows = self.samples(sid)
        base = f"track-{self.vehicle}-{sid}"
        files = {f"{base}.json": json.dumps(meta, indent=1), f"{base}.csv": to_csv(rows), f"{base}.vbo": to_vbo(rows, meta),
                 f"{base}.nmea": to_nmea(rows), f"{base}.gpx": to_gpx(rows, meta),
                 "README.txt": readme(meta)}
        self.export_dir.mkdir(parents=True, exist_ok=True)
        out = self.export_dir / f"{base}.tar.gz"; tmp = out.with_suffix(".part")
        with tarfile.open(tmp, "w:gz") as tf:
            for name, text in files.items():
                data = text.encode(); ti = tarfile.TarInfo(f"{base}/{name}"); ti.size = len(data); ti.mtime = int(time.time())
                tf.addfile(ti, io.BytesIO(data))
        os.replace(tmp, out)
        # the newest 40 kept - and any still waiting to upload (self.waiting: set by the bridge), up to 80 in all
        olds = sorted(self.export_dir.glob("track-*.tar.gz"), key=lambda p: p.stat().st_mtime)[:-40]
        waiting = self.waiting() if self.waiting else set()
        for i, old in enumerate(olds):
            if old.name in waiting and len(olds) - i <= 40: continue
            old.unlink(missing_ok=True)
        return out

    def recover(self):
        """Sessions a power cut left open (samples, no summary): exported with what was recorded."""
        done = []
        for m in self.sessions.glob("*.meta.json") if self.sessions.exists() else []:
            sid = m.name[:-10]
            if not (self.sessions / f"{sid}.json").exists() and (self.sessions / f"{sid}.jsonl").exists():
                self.finish(sid, {"recovered": True}); done.append(sid)
        return done

# ---------------------------------------------------------------- the export formats
def _utc(t): return datetime.fromtimestamp(float(t), timezone.utc)

def to_csv(rows):
    out = ["time_utc,unix_s,lap,lap_s,distance_m,lat,lon,speed_kph,heading_deg,alt_m,g_lat,g_long"]
    lap, lap0, dist, prev = None, None, 0.0, None
    for r in rows:
        if r.get("lap") != lap: lap, lap0, dist = r.get("lap"), r["t"], 0.0
        if prev is not None and prev.get("lap") == lap: dist += _m((prev["lon"], prev["lat"]), (r["lon"], r["lat"]))
        prev = r
        v = (r.get("v") or 0) * 3.6
        out.append(",".join([_utc(r["t"]).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-4] + "Z", f"{r['t']:.2f}", str(lap if lap is not None else ""),
                             f"{r['t'] - lap0:.2f}" if lap is not None else "", f"{dist:.1f}", f"{r['lat']:.7f}", f"{r['lon']:.7f}", f"{v:.2f}",
                             f"{(r.get('hdg') or 0):.1f}", f"{(r.get('alt') or 0):.1f}", f"{(r.get('gx') or 0):.3f}", f"{-(r.get('gy') or 0):.3f}"]))
    return "\n".join(out) + "\n"

def to_vbo(rows, meta):
    """Racelogic's VBOX text format: positions in minutes (latitude + north, longitude + WEST), time HHMMSS.SS UTC."""
    t0 = _utc(rows[0]["t"]) if rows else datetime.now(timezone.utc)
    head = [f"File created on {t0.strftime('%d/%m/%Y')} at {t0.strftime('%H:%M:%S')}", "", "[header]", "satellites", "time", "latitude",
            "longitude", "velocity kmh", "heading", "height", "", "[comments]", f"Head unit track mode - {meta.get('name') or ''}".strip(),
            "", "[column names]", "sats time lat long velocity heading height", "", "[data]"]
    lines = []
    for r in rows:
        u = _utc(r["t"]); hms = u.strftime("%H%M%S") + f"{u.microsecond / 1e6:.2f}"[1:]
        lat, lon = r["lat"] * 60.0, -r["lon"] * 60.0
        lines.append(f"010 {hms} {lat:+012.6f} {lon:+013.6f} {(r.get('v') or 0) * 3.6:07.3f} {(r.get('hdg') or 0):06.2f} {(r.get('alt') or 0):+09.2f}")
    return "\r\n".join(head + lines) + "\r\n"

def _nmea(body):
    cs = 0
    for c in body.encode(): cs ^= c
    return f"${body}*{cs:02X}"

def _dm(v, lat):
    a = abs(v); d = int(a); m = (a - d) * 60
    return (f"{d:02d}{m:07.4f}" if lat else f"{d:03d}{m:07.4f}"), ("N" if v >= 0 else "S") if lat else ("E" if v >= 0 else "W")

def to_nmea(rows):
    out = []
    for r in rows:
        u = _utc(r["t"]); hms = u.strftime("%H%M%S") + f"{u.microsecond / 1e6:.2f}"[1:]
        la, ns = _dm(r["lat"], True); lo, ew = _dm(r["lon"], False)
        kn = (r.get("v") or 0) * 1.943844
        out.append(_nmea(f"GPRMC,{hms},A,{la},{ns},{lo},{ew},{kn:.2f},{(r.get('hdg') or 0):.1f},{u.strftime('%d%m%y')},,,A"))
        out.append(_nmea(f"GPGGA,{hms},{la},{ns},{lo},{ew},1,10,0.9,{(r.get('alt') or 0):.1f},M,0.0,M,,"))
    return "\r\n".join(out) + ("\r\n" if out else "")

def to_gpx(rows, meta):
    name = (meta.get("name") or "Track session").replace("&", "&amp;").replace("<", "&lt;")
    pts = [f'<trkpt lat="{r["lat"]:.7f}" lon="{r["lon"]:.7f}"><ele>{(r.get("alt") or 0):.1f}</ele>'
           f'<time>{_utc(r["t"]).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-4]}Z</time><extensions><speed>{(r.get("v") or 0):.2f}</speed>'
           f'<course>{(r.get("hdg") or 0):.1f}</course></extensions></trkpt>' for r in rows]
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Pi4B head unit" xmlns="http://www.topografix.com/GPX/1/1">\n'
            f"<trk><name>{name}</name><trkseg>\n" + "\n".join(pts) + "\n</trkseg></trk>\n</gpx>\n")

def readme(meta):
    app = APPS.get(meta.get("app") or "other", APPS["other"])
    s = meta.get("summary") or {}
    laps = s.get("laps") or []
    lines = [f"Track session {meta['id']} - {meta.get('name') or ''} ({meta.get('mode')})", "",
             f"For {app[0]}: open the .{app[1]} file" + ("." if app[2] else " (not confirmed for this app: if it won't open it, try .gpx, then .nmea)."),
             "Also here: .csv (every sample), .vbo (VBOX), .nmea, .gpx, .json (laps and splits).", ""]
    if laps:
        lines.append("Laps:" if meta.get("mode") != "autocross" else "Runs:")
        best = min((l["time"] for l in laps if l.get("time")), default=None)
        for l in laps:
            if l.get("time"): lines.append(f"  {l['n']:>3}  {fmt_time(l['time'])}{'  best' if l['time'] == best else ''}")
    return "\n".join(lines) + "\n"

def fmt_time(s):
    s = float(s); m = int(s // 60)
    return f"{m}:{s - 60 * m:06.3f}" if m else f"{s:.3f}"
