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

  modes          circuit, autocross, rallycross (autocross on dirt, with cone / off-course penalties), stage
                 (stage rally: point-to-point stages with pace notes) and tsd (time-speed-distance rally).
  stages         places with kind "stage": their line (from the map, or a recce), start / finish / split lines,
                 the pace notes (bin/hu_pacenotes.py; the grades can be changed), your own voice notes
                 (DATA_DIR/track/clips/<stage>/<id>.wav, recorded on a recce - on the head unit only: never
                 uploaded, never in the diagnostics) and the best run.
  TSD routes     DATA_DIR/track/tsd/*.csv (tools/push-tsd.py from the Mac) and <USB stick>/tsd/*.csv: the CAST
                 changes, free zones and checkpoints by mileage (parse_tsd; tools/tsd-route-example.csv).

Positions stay on the head unit and in your encrypted uploads: never in the usage log or the diagnostics.
"""
import gzip, io, json, math, os, re, struct, subprocess, tarfile, threading, time, wave
from datetime import datetime, timezone
from pathlib import Path

NEAR_M = 250                    # how close to a track's outline counts as "at the track"
ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,59}$")      # (never "." or "..": ids become file and folder names)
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
MODES = ("circuit", "autocross", "rallycross", "stage", "tsd")
PLACE_KEYS = ("name", "kind", "mode", "start", "finish", "splits", "user", "line", "notes", "voice", "length_m", "lastTime", "runs")
MPH, KPH = 0.44704, 1 / 3.6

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
            for k in PLACE_KEYS:
                if k in data: cur[k] = data[k]
            if data.get("best") and (not cur.get("best") or data["best"] < cur["best"]):     # (only ever faster)
                cur["best"] = round(float(data["best"]), 3); cur["bestAt"] = int(time.time())
                if data.get("bestLap"): cur["bestLap"] = data["bestLap"]
            if data.get("clear_best"): cur.pop("best", None); cur.pop("bestLap", None)
            p[pid] = cur; self._save_places(p)
            return cur

    # ---------------------------------------------------------------- stage rally: the stages
    def stages(self):
        """Your stages, newest first: [{id, name, length_m, notes (count), voice (count), recce, best}]."""
        out = []
        for pid, p in self.places().items():
            if p.get("kind") != "stage": continue
            out.append({"id": pid, "name": p.get("name") or pid, "length_m": p.get("length_m") or 0, "notes": len(p.get("notes") or []),
                        "voice": len(p.get("voice") or []), "from": p.get("from") or "map", "best": p.get("best"), "runs": p.get("runs") or 0,
                        "created": p.get("created") or 0})
        return sorted(out, key=lambda x: -x["created"])

    def new_stage(self, name, line, notes, how="map"):
        """A stage from a line ([lon, lat] - a route on the map, or a recce): -> its id."""
        if not isinstance(line, list) or len(line) < 2: raise ValueError("no line")
        line = [[round(float(p[0]), 6), round(float(p[1]), 6)] for p in line[:20000]]
        with self.lock:
            p = self.places(); n = 1 + sum(1 for x in p.values() if x.get("kind") == "stage")
            pid = f"stage-{time.strftime('%Y%m%d-%H%M%S')}"; k = 1
            while pid in p: k += 1; pid = f"stage-{time.strftime('%Y%m%d-%H%M%S')}-{k}"
            p[pid] = {"name": (name or f"Stage {n}")[:60], "kind": "stage", "mode": "stage", "user": True, "line": line, "notes": notes or [],
                      "voice": [], "from": how, "created": int(time.time()), "length_m": round(_line_m(line))}
            self._save_places(p)
        return pid

    def delete_stage(self, pid):
        if not ID_RE.match(str(pid)): raise ValueError("bad place id")
        with self.lock:
            p = self.places(); st = p.pop(pid, None)
            if not st or st.get("kind") != "stage": raise ValueError("no such stage")
            self._save_places(p)
        d = self.dir / "clips" / pid
        for f in d.glob("*.wav") if d.exists() else []: f.unlink(missing_ok=True)
        try: d.rmdir()
        except OSError: pass

    # your own voice notes (recorded on a recce): WAV files beside the places, never uploaded
    def clip_path(self, pid, cid):
        if not ID_RE.match(str(pid)) or not re.fullmatch(r"c\d{1,12}", str(cid)): raise ValueError("bad clip")
        return self.dir / "clips" / pid / f"{cid}.wav"

    # ---------------------------------------------------------------- TSD routes
    def tsd_routes(self, extra_dirs=()):
        """The TSD route files: DATA_DIR/track/tsd/*.csv and any USB stick's tsd/*.csv -> [{name, where, rows, unit, errors}]."""
        out = []
        for where, d in [("head unit", self.dir / "tsd")] + [("USB", Path(x)) for x in extra_dirs]:
            for f in sorted(d.glob("*.csv")) if d.is_dir() else []:
                try: rows, unit, errs = parse_tsd(f.read_text(errors="replace")[:200000])
                except OSError: continue
                out.append({"name": f.stem[:60], "file": f.name, "where": where, "rows": rows, "unit": unit, "errors": errs[:5]})
        return out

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
        lines.append("Laps:" if meta.get("mode") in (None, "circuit") else "Runs:")
        score = lambda l: None if l.get("dnf") else (l["time"] + (l.get("penalty") or 0) if l.get("time") else None)
        best = min((score(l) for l in laps if score(l) is not None), default=None)
        for l in laps:
            if not l.get("time"): continue
            pen = f"  +{l['penalty']:g} s ({l.get('cones', 0)} cones)" if l.get("penalty") else ""
            tot = f"  = {fmt_time(score(l))}" if l.get("penalty") else ""
            lines.append(f"  {l['n']:>3}  {fmt_time(l['time'])}{pen}{tot}{'  DNF' if l.get('dnf') else ''}{'  best' if score(l) == best and best is not None else ''}")
    for m in s.get("checkpoints") or []:                  # (TSD)
        d = m.get("delta"); lines.append(f"  {m.get('name', 'CP')}: {m.get('odo_mi', 0):.2f} mi at {fmt_time(m.get('t') or 0)}"
                                         + (f", {'+' if d >= 0 else '-'}{abs(d):.1f} s" if isinstance(d, (int, float)) else ""))
    return "\n".join(lines) + "\n"

def fmt_time(s):
    s = float(s); m = int(s // 60)
    return f"{m}:{s - 60 * m:06.3f}" if m else f"{s:.3f}"


def _line_m(line):
    return sum(_m(a, b) for a, b in zip(line, line[1:]))

# ---------------------------------------------------------------- TSD route files
# One row per instruction that matters for the timing, in mileage order (a spreadsheet saved as CSV):
#   miles,action,value,note          (or km,action,value,note: kilometres and km/h)
#   0.00,cast,36,Start
#   4.20,cast,42,
#   7.85,free,,Gas stop              (timing waits from here ...)
#   9.10,resume,,                    (... to here)
#   12.40,checkpoint,,CP1            (known checkpoints only - most are hidden)
#   13.00,note,,Watch for the RR crossing
ACTIONS = {"cast": "cast", "speed": "cast", "free": "free", "pause": "free", "freezone": "free", "resume": "resume", "end free": "resume",
           "checkpoint": "checkpoint", "cp": "checkpoint", "note": "note"}

def parse_tsd(text):
    """A TSD route file -> (rows [{at (m), cast (m/s) | free | cp | note}], unit "mi"|"km", errors [str])."""
    rows, errs, unit = [], [], "mi"
    lines = [l for l in text.replace("\r", "").split("\n") if l.strip() and not l.lstrip().startswith("#")]
    if not lines: return [], unit, ["the file is empty"]
    head = [c.strip().lower() for c in lines[0].split(",")]
    if head and head[0] in ("miles", "mile", "mi", "km", "kilometers", "kilometres"):
        unit = "km" if head[0].startswith("k") else "mi"; lines = lines[1:]
    per = 1000.0 if unit == "km" else 1609.344; speed = KPH if unit == "km" else MPH
    last = -1.0
    for n, l in enumerate(lines, 2 if head and head[0] in ("miles", "mile", "mi", "km", "kilometers", "kilometres") else 1):
        c = [x.strip() for x in l.split(",")] + ["", "", ""]
        try: at = float(c[0])
        except ValueError: errs.append(f"line {n}: '{c[0]}' isn't a mileage"); continue
        act = ACTIONS.get(c[1].lower())
        if not act: errs.append(f"line {n}: unknown action '{c[1]}' (cast, free, resume, checkpoint, note)"); continue
        if at < 0 or at > 2000: errs.append(f"line {n}: mileage {at} out of range"); continue
        if at < last: errs.append(f"line {n}: mileage goes backwards ({at} after {last})")
        last = max(last, at)
        r = {"at": round(at * per, 1)}
        if act == "cast":
            try: v = float(c[2])
            except ValueError: errs.append(f"line {n}: CAST '{c[2]}' isn't a speed"); continue
            if not 1 <= v <= 120: errs.append(f"line {n}: CAST {v} out of range"); continue
            r["cast"] = round(v * speed, 4); r["shown"] = v
        elif act == "free": r["free"] = True
        elif act == "resume": r["free"] = False
        elif act == "checkpoint": r["cp"] = (c[3] or c[2] or "CP")[:30]
        else: r["note"] = (c[3] or c[2])[:80]
        if c[3] and "note" not in r and "cp" not in r: r["label"] = c[3][:60]
        rows.append(r)
    rows.sort(key=lambda r: r["at"])
    return rows, unit, errs

# ---------------------------------------------------------------- voice notes: recording one clip
class ClipRecorder:
    """Hold the button: record from the microphone (pw-cat, raw 16 kHz mono) into a WAV; let go: stop."""
    RATE = 16000
    def __init__(self, record_cmd=None, max_s=12.0):
        self.cmd = record_cmd or ["pw-cat", "--record", "--rate", str(self.RATE), "--channels", "1", "--format", "s16", "-"]
        self.max_s = max_s; self.proc = None; self.buf = None; self.thread = None; self.path = None; self.t0 = 0.0

    def start(self, path, target=None):
        if self.proc: self.stop(keep=False)
        cmd = list(self.cmd)
        if target and "--target" not in cmd: cmd[1:1] = ["--target", target]
        self.path = Path(path); self.buf = bytearray(); self.t0 = time.monotonic()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        def pump(p=self.proc, b=self.buf):
            while True:
                chunk = p.stdout.read(3200)
                if not chunk: break
                b.extend(chunk)
                if len(b) > self.RATE * 2 * self.max_s: break
        self.thread = threading.Thread(target=pump, daemon=True); self.thread.start()

    def stop(self, keep=True):
        """-> {"ms"} with the file written, or None (nothing, or too short to be a note)."""
        p, self.proc = self.proc, None
        if not p: return None
        try: p.terminate(); p.wait(2)
        except Exception:
            try: p.kill()
            except Exception: pass
        if self.thread: self.thread.join(2)
        data = bytes(self.buf or b""); ms = int(len(data) / 2 / self.RATE * 1000)
        if not keep or ms < 300: return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(self.RATE); w.writeframes(data)
        os.replace(tmp, self.path)
        return {"ms": ms}

    @property
    def busy(self): return self.proc is not None
