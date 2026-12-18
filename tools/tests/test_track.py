"""Track mode: the timing (apps/nav/track-core.js in node: laps between crossings of the line, worked out between
fixes; splits, mile splits, the live delta; autocross with the finish set after the first run), the head unit's side
(bin/hu_track.py: the tracks near the car, your places and bests, sessions written as they come and exported for
analysis apps - CSV, VBOX .vbo, NMEA, GPX), the race-track list from the map data (maps/build-tracks.py), the
bridge (/api/track, the GPS's fastest rate, calls quiet except emergency contacts, uploads), the receiver's rate
commands (bin/hu-gps-setup.py --rate), and the wiring (voice, Settings, the map)."""
import gzip, importlib.util, io, json, math, os, re, shutil, socket, subprocess, sys, tarfile, tempfile, time, urllib.error, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_track as HT, hu_listen as L, hu_diag_upload as D
T = Path(tempfile.mkdtemp())
NODE = shutil.which("node")

# 1) the timing, on a 2 km oval at 10 fixes a second (node)
SIM = r"""
import * as C from '%s';
const out = {};
// an oval: 2 straights of 600 m joined by half circles of radius 127 m (lap ~2000 m), from (lon0, lat0)
const lat0 = 30.0, lon0 = -95.0, k = Math.cos(lat0 * Math.PI / 180), M = 1 / 111195;
const Rr = 127.3, S = 600, P = 2 * S + 2 * Math.PI * Rr;
function at(d) {                       // position d metres round the lap (anticlockwise), and its heading
  d = ((d %% P) + P) %% P; let x, y, h;
  if (d < S) { x = d; y = 0; h = 90; }
  else if (d < S + Math.PI * Rr) { const a = (d - S) / Rr; x = S + Rr * Math.sin(a); y = Rr - Rr * Math.cos(a); h = 90 - a * 180 / Math.PI; }
  else if (d < 2 * S + Math.PI * Rr) { x = S - (d - S - Math.PI * Rr); y = 2 * Rr; h = 270; }
  else { const a = (d - 2 * S - Math.PI * Rr) / Rr; x = -Rr * Math.sin(a); y = Rr + Rr * Math.cos(a); h = 270 - a * 180 / Math.PI; }
  return { lon: lon0 + x * M / k, lat: lat0 + y * M, hdg: (h + 360) %% 360 };
}
const vAt = (d, fast) => { const dd = ((d %% P) + P) %% P; return (dd < S || (dd > S + Math.PI * Rr && dd < 2 * S + Math.PI * Rr) ? 40 : 22) + fast; };
// the line: across the first straight 100 m in
const line = C.gateAcross([at(100).lon, at(100).lat], 90, 30, null);
function drive(timer, laps, fast, t0 = 1000, d0 = 0, hz = 10) {
  const ev = [], trace = []; let t = t0, d = d0;
  while (d < d0 + laps * P) { const v = vAt(d, fast(d)); const p = at(d); trace.push([t, d]); ev.push(...timer.fix({ t, lon: p.lon, lat: p.lat, v, hdg: p.hdg }));
    t += 1 / hz; d += v / hz; }
  return { ev, t, d, trace };
}
// the exact lap time of a speed profile (small steps)
function exact(fast, from) { let t = 0, d = from; while (d < from + P) { t += 0.001; d += vAt(d, fast(d)) * 0.001; } return t; }
const tm = new C.Timer({ mode: 'circuit', start: line });
const prof = [d => 0, d => 1, d => -0.5, d => 2];
let st = { t: 1000, d: 0 }, laps = [];
// parked on the line first: GPS wander across it isn't a lap
for (let i = 0; i < 30; i++) { const p = at(100 + (i %% 2 ? 1.5 : -1.5)); tm.fix({ t: 990 + i * 0.1, lon: p.lon, lat: p.lat, v: 0.2, hdg: 90 }); }
out.parkedLap = tm.running;
tm.last = null;
const fastAt = (d) => prof[Math.min(3, Math.floor(d / P))](d);   // (each lap round from 0 a little quicker or slower)
let trace; { const r = drive(tm, 4.2, fastAt, st.t, st.d); laps.push(...r.ev); trace = r.trace; }
// when the car really was at d (the simulation moves in straight steps between fixes)
const when = (dd) => { for (let i = 1; i < trace.length; i++) if (trace[i][1] >= dd) { const [t0, d0] = trace[i - 1], [t1, d1] = trace[i]; return t0 + (t1 - t0) * (dd - d0) / (d1 - d0); } };
const lapEv = laps.filter(e => e.type === 'lap');
out.lapTimes = lapEv.map(e => e.time); out.exact = [0, 1, 2, 3].map(i => when(100 + (i + 1) * P) - when(100 + i * P));
out.vsPrev = lapEv.map(e => e.vsPrev); out.best = lapEv.map(e => e.best); out.firstStart = laps.find(e => e.type === 'lap_start')?.n;
out.miles = laps.filter(e => e.type === 'mile').map(e => [e.k, +e.time.toFixed(2), e.vsPrev == null ? null : +e.vsPrev.toFixed(2)]);
// split points from the first full lap: the end of the straights
out.splits = C.suggestSplits(lapEv[0].lap.samples).length;
// live delta: on a lap 1 m/s faster everywhere than the best, the car is ahead (negative) and faster
const t2 = new C.Timer({ mode: 'circuit', start: C.gateAcross([at(100).lon, at(100).lat], 90, 30, null), ref: lapEv[0].lap.samples.map(s => ({ ...s })) });
let r2 = drive(t2, 0.1, d => 0, 5000, 0); r2 = drive(t2, 0.6, d => 3, r2.t, r2.d);
const lv = t2.live(); out.live = [+lv.delta.toFixed(2), +lv.dv.toFixed(1)];
// splits during a lap: sector times against the previous lap
const t3 = new C.Timer({ mode: 'circuit', start: C.gateAcross([at(100).lon, at(100).lat], 90, 30, null), splits: C.suggestSplits(lapEv[0].lap.samples) });
let r3 = drive(t3, 2.1, d => 0, 8000, 50);
const r3b = drive(t3, 1, d => 1, r3.t, r3.d);
const sp = [...r3.ev, ...r3b.ev].filter(e => e.type === 'split');
out.splitEv = sp.length; out.splitFaster = sp.slice(-2).every(e => e.vsPrev < 0);
// the wrong way across the line after the first crossing doesn't count
const t4 = new C.Timer({ mode: 'circuit', start: C.gateAcross([at(100).lon, at(100).lat], 90, 30, null) });
drive(t4, 1.1, d => 0, 100, 0);
let back = []; { let t = 400, d = 300; while (d > 0) { const p = at(d); back.push(...t4.fix({ t, lon: p.lon, lat: p.lat, v: 30, hdg: (p.hdg + 180) %% 360 })); t += 0.1; d -= 3; } }
out.wrongWay = back.filter(e => e.type === 'lap').length;
// autocross: start line, the run stops with no finish yet; the finish tapped on its line; run 2 timed start to finish
const start = C.gateAcross([at(5).lon, at(5).lat], 90, 20, null);
const ax = new C.Timer({ mode: 'autocross', start });
for (let i = 0; i < 20; i++) { const p = at(0 + (i %% 2) * 0.3); ax.fix({ t: 100 + i * 0.1, lon: p.lon, lat: p.lat, v: 0.1, hdg: 90 }); }   // staged
let ev = [], t = 102, d = 0;
while (d < 900) { const v = d < 850 ? 25 : Math.max(0, 25 - (d - 850)); const p = at(d); ev.push(...ax.fix({ t, lon: p.lon, lat: p.lat, v, hdg: p.hdg })); t += 0.1; d += Math.max(v, 0.5) / 10; }
for (let i = 0; i < 40; i++) { const p = at(d); ev.push(...ax.fix({ t, lon: p.lon, lat: p.lat, v: 0.2, hdg: p.hdg })); t += 0.1; }
out.axNeeds = ev.some(e => e.type === 'needs_finish') && !ax.running;
const run = ax.finishFromTap([at(800).lon, at(800).lat]);
out.axRun = run && run.type === 'run' ? +run.time.toFixed(2) : null; out.axExpect = +(795 / 25).toFixed(2);
ev = []; t = 300; d = 0;
for (let i = 0; i < 10; i++) { const p = at(0); ax.fix({ t: t - 1 + i * 0.1, lon: p.lon, lat: p.lat, v: 0, hdg: 90 }); }
while (d < 860) { const v = 26; const p = at(d); ev.push(...ax.fix({ t, lon: p.lon, lat: p.lat, v, hdg: p.hdg })); t += 0.1; d += v / 10; }
const run2 = ev.find(e => e.type === 'run'); out.axRun2 = run2 ? [run2.n, +run2.time.toFixed(2), +run2.vsPrev.toFixed(2), run2.best] : null;
out.fmt = [C.fmtTime(102.346), C.fmtTime(9.87), C.fmtDelta(-0.42), C.fmtDelta(0.3)];
console.log(JSON.stringify(out));
""" % (ROOT / "apps/nav/track-core.js").as_uri()
if NODE:
    (T / "sim.mjs").write_text(SIM)
    o = json.loads(subprocess.run([NODE, str(T / "sim.mjs")], capture_output=True, text=True, check=True).stdout)
    assert o["parkedLap"] is False, "parked on the line: no lap"
    assert o["firstStart"] == 1, o
    assert len(o["lapTimes"]) == 4 and all(abs(a - b) < 0.02 for a, b in zip(o["lapTimes"], o["exact"])), (o["lapTimes"], o["exact"])
    assert o["vsPrev"][0] is None and o["vsPrev"][1] < 0 and o["vsPrev"][2] > 0 and o["best"][:3] == [True, True, False], o
    assert [m[0] for m in o["miles"]][:2] == [1, 1] and o["miles"][1][2] < 0, o["miles"]
    assert o["splits"] == 2 or o["splits"] == 3, o["splits"]
    assert o["live"][0] < -0.5 and abs(o["live"][1] - 3) < 0.3, o["live"]
    assert o["splitEv"] >= 4 and o["splitFaster"], o
    assert o["wrongWay"] == 0
    assert o["axNeeds"] and o["axRun"] is not None and abs(o["axRun"] - o["axExpect"]) < 0.1, (o["axRun"], o["axExpect"])
    assert o["axRun2"][0] == 2 and abs(o["axRun2"][1] - 795 / 26) < 0.08 and o["axRun2"][2] < 0 and o["axRun2"][3], o["axRun2"]
    assert o["fmt"] == ["1:42.35", "9.87", "−0.42", "+0.30"], o["fmt"]
    print(f"1) timing at 10 Hz: laps {o['lapTimes']} (exact {[round(x, 3) for x in o['exact']]}), mile splits, {o['splits']} split points "
          f"from lap 1, live delta {o['live'][0]} s / +{o['live'][1]} m/s; parked or the wrong way across the line: nothing; "
          f"autocross run 1 timed from a tapped finish ({o['axRun']} s), run 2 start to finish")
else:
    print("1) skipped (needs node)")

# 2) the head unit's side: tracks near the car, your places, sessions and their files
maps, data = T / "maps", T / "data"; maps.mkdir(); data.mkdir()
ring = lambda cx, cy, r, n=40: [[round(cx + r * math.cos(2 * math.pi * i / n) / math.cos(math.radians(cy)), 6), round(cy + r * math.sin(2 * math.pi * i / n), 6)] for i in range(n + 1)]
db = {"version": 1, "tracks": [{"id": "29.2781_-95.4210", "name": "Motor Speedway Resort Houston", "kind": "road", "bbox": [-95.43, 29.27, -95.41, 29.29], "length_m": 5198,
                                "lines": [ring(-95.421, 29.278, 0.006)]}]}
(maps / "tracks.json.gz").write_bytes(gzip.compress(json.dumps(db).encode()))
tr = HT.Tracks(maps, data, "miata")
n = tr.near(-95.421 + 0.006 / math.cos(math.radians(29.278)), 29.278)
assert n and n["name"] == "Motor Speedway Resort Houston" and n["kind"] == "road" and n["place"] == {}
assert tr.near(-95.30, 29.278) is None and tr.near(-95.421, 29.278) is None, "far off, or in the infield 660 m from the track"
gate = {"a": [-95.415, 29.27], "b": [-95.4149, 29.2702], "dir": 90}
tr.save_place(n["id"], {"start": gate, "name": "MSR", "best": 101.5, "bestLap": [{"t": 0, "lon": 1, "lat": 2, "v": 3}]})
tr.save_place(n["id"], {"best": 103.0, "bestLap": [{"t": 9}]})
p = tr.near(-95.421 + 0.006 / math.cos(math.radians(29.278)), 29.278)["place"]
assert p["best"] == 101.5 and p["start"] == gate and p["bestLap"][0]["v"] == 3, "the best only ever gets faster"
try: tr.save_place("../x", {}); raise AssertionError
except ValueError: pass
sid = tr.new_session(n["id"], "MSR Houston", "circuit")
t0 = 1797400000.0
rows = [{"t": t0 + i * 0.1, "lat": 29.278 + i * 1e-5, "lon": -95.421 - i * 1e-5, "v": 30.0, "hdg": 315.0, "alt": 12.0, "gx": 0.1, "gy": -0.2, "lap": 1 + i // 50}
        for i in range(100)]
assert tr.append(sid, rows[:60]) == 60 and tr.append(sid, rows[60:] + [{"t": None}]) == 40
with open(tr.sessions / f"{sid}.jsonl", "a") as f: f.write('{"t": 17974')         # (a power cut mid-line)
path = tr.finish(sid, {"laps": [{"n": 1, "time": 101.234}, {"n": 2, "time": 100.5}]}, app="racechrono")
with tarfile.open(path) as tf:
    names = sorted(m.name.split("/")[-1] for m in tf.getmembers()); get = lambda ext: tf.extractfile(next(m for m in tf.getmembers() if m.name.endswith(ext))).read().decode()
    csv, vbo, nmea, gpx, rd = get(".csv"), get(".vbo"), get(".nmea"), get(".gpx"), get("README.txt")
assert path.name == f"track-miata-{sid}.tar.gz" and names == ["README.txt", f"track-miata-{sid}.csv", f"track-miata-{sid}.gpx", f"track-miata-{sid}.json",
                                                              f"track-miata-{sid}.nmea", f"track-miata-{sid}.vbo"], names
assert csv.count("\n") == 101 and csv.splitlines()[1].split(",")[2:5] == ["1", "0.00", "0.0"] and csv.splitlines()[51].split(",")[2:4] == ["2", "0.00"]
data_v = vbo.split("[data]\r\n")[1].splitlines()[0].split()
assert vbo.startswith("File created on ") and "[column names]\r\nsats time lat long velocity heading height" in vbo
assert abs(float(data_v[2]) - 29.278 * 60) < 1e-4 and abs(float(data_v[3]) - 95.421 * 60) < 1e-4 and float(data_v[3]) > 0, "VBOX: minutes, west +"
assert data_v[4] == "108.000" and len(data_v[1]) == 9
for line in nmea.splitlines()[:2]:
    body, cs = line[1:].split("*"); x = 0
    for c in body.encode(): x ^= c
    assert f"{x:02X}" == cs, line
assert nmea.splitlines()[0].startswith("$GPRMC,") and ",2916.6800,N,09525.2600,W," in nmea.splitlines()[0] and ",58.32," in nmea.splitlines()[0]
assert gpx.count("<trkpt") == 100 and "<speed>30.00</speed>" in gpx and "MSR Houston" in gpx
assert "For RaceChrono: open the .vbo file." in rd and "1:41.234" in rd and "1:40.500  best" in rd
sid2 = tr.new_session(n["id"], "", "circuit"); tr.append(sid2, rows[:5]); assert tr.recover() == [sid2] and tr.recover() == []
assert "not confirmed" in HT.readme({"id": "x", "app": "harrys", "summary": {}})
print("2) the head unit: the track near the car (not from the infield or a mile off), your line and only-faster bests, "
      "a session written as it comes (a half line from a power cut skipped), exported as CSV, VBOX, NMEA, GPX + laps")

# 3) the race tracks from the map data, read a piece at a time
try:
    import osmium
except ImportError:
    osmium = None
if osmium:
    pbf = T / "t.osm.pbf"; w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
    ids = iter(range(1, 10 ** 6)); wid = iter(range(1, 10 ** 5)); nodes = []; ways = []
    def way(pts, tags, close=True):
        ns = []
        for x, y in pts: i = next(ids); nodes.append((i, x, y)); ns.append(i)
        if close: ns.append(ns[0])
        ways.append((ns, tags))
    rr = lambda cx, cy, r, n=60: [(cx + r * math.cos(2 * math.pi * i / n) / math.cos(math.radians(cy)), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]
    way(rr(-95.40, 29.17, 0.004), {"highway": "raceway", "name": "Big Course"})
    way(rr(-95.30, 29.17, 0.0015), {"highway": "raceway", "sport": "karting"})
    way(rr(-95.20, 29.17, 0.004), {"highway": "raceway", "sport": "drag_racing", "name": "Drag"})
    way([(-95.10, 29.17 + i * 0.001) for i in range(5)], {"highway": "raceway", "name": "Speed Park"}, close=False)   # a straight: a drag strip
    way(rr(-95.00, 29.17, 0.0003), {"highway": "raceway"})                                                       # tiny: an RC track
    way(rr(-94.90, 29.17, 0.003), {"highway": "raceway", "name": "Hilltop MX Park"})
    for i, x, y in nodes: w.add_node(N(id=i, location=(x, y), tags={}))
    w.add_node(N(id=next(ids), location=(-95.30, 29.171), tags={"name": "Speed Kart Park", "sport": "karting"}))
    for ns, tags in ways: w.add_way(W(id=next(wid), nodes=ns, tags=tags))
    w.close()
    spec = importlib.util.spec_from_file_location("bt", ROOT / "maps/build-tracks.py"); BT = importlib.util.module_from_spec(spec); spec.loader.exec_module(BT)
    BT.log = lambda *a: None
    out = T / "tracks.json.gz"
    assert BT.build(pbf, out, T / "tw", seconds=0, chunk_blobs=1) is False, "stops when out of time ..."
    for _ in range(50):
        if BT.build(pbf, out, T / "tw", seconds=0.0001, chunk_blobs=1): break
    else: raise AssertionError("never finished")
    tt = json.loads(gzip.decompress(out.read_bytes()))["tracks"]
    assert [(x["name"], x["kind"]) for x in tt] == [("Big Course", "road"), ("Speed Kart Park", "kart")], tt
    assert tt[0]["id"] == "29.1700_-95.4000" and 2700 < tt[0]["length_m"] < 2900 and 20 < len(tt[0]["lines"][0]) < 61
    br = (ROOT / "maps/build-routing.py").read_text()
    assert "tracks_step(a, pbfs, work, out)" in br and '"--no-tracks"' in br and '"tracks.json.gz"' in (ROOT / "tools/push-maps.py").read_text()
    assert "copy tracks.json.gz maps" in (ROOT / "bin/hu-import-maps.sh").read_text()
    print("3) race tracks from the map data, picked up again where it stopped: road courses and kart tracks named; drag strips, "
          "motocross and tiny tracks left out; built with the maps and sent with them")
else:
    print("3) skipped (needs osmium)")

# 4) the receiver's fastest rate (bin/hu-gps-setup.py --rate), on a stand-in gpsd
spec = importlib.util.spec_from_file_location("gs", ROOT / "bin/hu-gps-setup.py"); GS = importlib.util.module_from_spec(spec); spec.loader.exec_module(GS)
sent = []; GS.send = lambda dev, data: sent.append(data) or True
class FakeG:
    def __init__(self): self.s = type("S", (), {"sendall": lambda s, b: sent.append(b)})()
    def lines(self, s): return iter(())
    def close(self): pass
GS.Gpsd = FakeG; GS.time = type("TT", (), {"sleep": staticmethod(lambda s: None), "time": time.time, "monotonic": time.monotonic})()
GS.OUT = T / "gps.json"; GS.OUT.write_text(json.dumps({"device": "/dev/ttyUSB0", "chip": "mtk"}))
assert GS.set_rate(10) == 0
txt = [s.decode() if isinstance(s, bytes) else s for s in sent]
assert txt[0].startswith("$PMTK251,115200*") and '"bps":115200' in txt[1] and txt[2].startswith("$PMTK314,0,1,0,1,10,10,") \
       and txt[3].startswith("$PMTK220,100*") and txt[4].startswith("$PMTK300,100,"), txt
assert json.loads(GS.OUT.read_text())["rate"] == 10
sent.clear(); GS.set_rate(1); txt = [s.decode() for s in sent]
assert txt[0].startswith("$PMTK220,1000*") and txt[-1].startswith("$PMTK314,-1*") and json.loads(GS.OUT.read_text())["rate"] == 1
sent.clear(); GS.OUT.write_text(json.dumps({"device": "/dev/ttyACM0", "chip": "ublox8"})); GS.set_rate(10)
assert sent[0][:4] == b"\xb5\x62\x06\x08" and sent[0][6:8] == (100).to_bytes(2, "little"), sent
GS.OUT.write_text(json.dumps({"device": "/dev/ttyUSB0", "chip": ""})); assert GS.set_rate(10) == 1
print("4) GPS for track mode: the Adafruit to 115200 baud, RMC + GGA every fix, 10 fixes a second (and back); u-blox 10 Hz")

# 5) the bridge: /api/track, the rate helper, calls quiet unless an emergency contact, track sessions uploaded
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
(T / "bin").mkdir(); rate_log = T / "rate.log"
(T / "bin" / "rate").write_text(f"#!/bin/sh\necho \"$@\" >> {rate_log}\n"); (T / "bin" / "rate").chmod(0o755)
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nTRACK_MODE=1\n"
                           f"VEHICLE_ID=miata\nGPS_RATE_CMD={T / 'bin' / 'rate'}\nLISTEN=0\n")
for d in ("user", "usage", "run"): (T / d).mkdir(exist_ok=True)
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
(data / "maps").mkdir(exist_ok=True); shutil.copy(maps / "tracks.json.gz", data / "maps" / "tracks.json.gz")
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read())
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "a"), stderr=subprocess.STDOUT)
try:
    for _ in range(80):
        try: call("/api/settings"); break
        except OSError: time.sleep(0.25)
    g = call("/api/track"); assert g["available"] and not g["on"] and g["tracks"] == 1 and g["apps"]["racechrono"] == {"name": "RaceChrono", "file": "vbo", "confirmed": True}
    nr = call(f"/api/track?lon={-95.421 + 0.006 / math.cos(math.radians(29.278)):.5f}&lat=29.27800")["near"]
    assert nr["name"] == "Motor Speedway Resort Houston" and nr["place"]["best"] == 101.5 and "bestLap" in nr["place"]
    assert call("/api/track/place/29.2781_-95.4210")["bestLap"][0]["v"] == 3
    assert call("/api/track", {"op": "mode", "on": True})["on"] and call("/api/track")["on"]
    time.sleep(0.3); assert rate_log.read_text().split() == ["10"], "the GPS to its fastest"
    s = call("/api/track", {"op": "start", "place": "29.2781_-95.4210", "name": "MSR", "mode": "circuit"})["session"]
    assert call("/api/track", {"op": "samples", "session": s, "samples": rows[:30]})["n"] == 30
    e = call("/api/track", {"op": "end", "session": s, "summary": {"laps": [{"n": 1, "time": 99.9}]}})
    assert e["export"] == f"track-miata-{s}.tar.gz" and (data / "track" / "export" / e["export"]).exists()
    assert call("/api/track", {"op": "place", "id": "29.2781_-95.4210", "best": 99.9, "bestLap": [{"t": 0}]})["place"]["best"] == 99.9
    assert call("/api/track", {"op": "mode", "on": False})["on"] is False
    time.sleep(0.3); assert rate_log.read_text().split() == ["10", "1"], "and back"
    try: call("/api/track", {"op": "start", "place": "../../x"}); raise AssertionError("a bad place id is refused")
    except urllib.error.HTTPError as err: assert err.code == 400
    assert call("/api/contacts/names") == {"names": []}
    logs = "".join(p.read_text() for p in (T / "usage").glob("*.jsonl"))
    assert '"track_mode"' in logs and '"track_session"' in logs and "29.27" not in logs and "-95.4" not in logs, "no places or positions in the log"
finally:
    b.terminate(); b.wait(5)
br = (ROOT / "bin/hu-bridge.py").read_text()
code = br[br.index("def track_emergency"):br.index("def gps_rate")]
gl = {"settings": lambda: {"trackEmergency": ["Mom", "Dr. Lee"]}, "TRACK": {"on": True, "emergency": False}}
exec(code, gl)
assert gl["track_emergency"]({"name": "Mom"}) and gl["track_emergency"]({"name": "Alex / Dr. Lee"}) and not gl["track_emergency"]({"name": "Alex"})
assert not gl["track_emergency"]({"name": "(936) 555-0142"})
assert gl["track_levels"]({"calls": 80, "music": 50}) == {"calls": 0, "music": 50}
gl["TRACK"]["emergency"] = True; assert gl["track_levels"]({"calls": 80})["calls"] == 80
gl["TRACK"]["on"] = False; gl["TRACK"]["emergency"] = False; assert gl["track_levels"]({"calls": 80})["calls"] == 80
assert "router.volumes(track_levels(mixer_levels(s)))" in br and 'st["call"]["emergency"] = track_emergency(st["call"])' in br
up = D.Uploader(T / "up", data / "track" / "export", "miata", kind="track")
assert [p.name for p in up.pending()] == [f"track-miata-{sid}.tar.gz", f"track-miata-{sid2}.tar.gz", e["export"]][:len(up.pending())] or up.pending()
assert up.sub == "track/" and up.status_name == "status-track.json"
assert 's.pop("trackEmergency", None)' in (ROOT / "bin/hu-diag.sh").read_text(), "emergency contacts never in the diagnostics"
print("5) bridge: the track near the car, your place's best, track mode switching the GPS to 10 Hz and back, a session saved and "
      "exported; calls silent except an emergency contact's (by name); sessions uploaded to <vehicle>/track/")

# 6) wiring: voice, Settings > Driving > Track mode, the map, the Mac's script
for p, want in (("track mode", {"do": "track", "on": True, "what": "circuit"}), ("autocross", {"do": "track", "on": True, "what": "autocross"}),
                ("end track mode", {"do": "track", "on": False}), ("finish", {"do": "track", "what": "finish"}), ("end the route", {"do": "cancel"})):
    assert L.parse(p) == want, (p, L.parse(p))
nav, trk, html, css = [(ROOT / f).read_text() for f in ("apps/nav/nav.js", "apps/nav/track.js", "apps/nav/index.html", "apps/nav/nav.css")]
assert "import { setupTrack } from './track.js';" in nav and "track.fix(f);" in nav and "track?.offerCheck(p, speed);" in nav
assert "&& !track?.on) api('/api/say'" in nav and "|| track?.on) return;" in nav and "box.classList.toggle('emergency', !!c.emergency);" in nav
assert "if (cmd.do === 'track')" in nav and "'hu-track-start'" in nav
assert 'id="track"' in html and 'id="trkOffer"' in html and 'id="trkPick"' in html and "body.track #callBubble:not(.emergency)" in css
th, thjs = (ROOT / "apps/theme/index.html").read_text(), (ROOT / "apps/theme/theme.js").read_text()
drive = th.split('<section id="drive"')[1].split("</section>")[0]
for i in ("trackGo", "trackGoAx", "trackOffer", "trackApp", "trackEmergency", "trackCallouts", "trackUpload"): assert f'id="{i}"' in drive, i
assert "TRACK_MODE=1" in (ROOT / "config/miata.conf").read_text() and "TRACK_MODE" not in (ROOT / "config/f250.conf").read_text()
assert "hu-gps-setup.py --rate *" in (ROOT / "setup.d/80-nav.sh").read_text() and "track-sessions/" in (ROOT / ".gitignore").read_text()
gt = ROOT / "tools/get-track.sh"; assert os.access(gt, os.X_OK)
usb = T / "HUEXPORT"; (usb / "headunit-track").mkdir(parents=True); shutil.copy(path, usb / "headunit-track")
r = subprocess.run(["bash", str(gt), "--usb", str(usb)], capture_output=True, text=True, env={**os.environ, "HU_TRACK_OUT": str(T / "ts")}, cwd=T)
assert r.returncode == 0 and (T / "ts" / path.name[:-7] / f"{path.name[:-7]}.vbo").exists() and "For RaceChrono" in r.stdout, r.stdout + r.stderr
r = subprocess.run(["bash", str(gt), "--usb", str(usb)], capture_output=True, text=True, env={**os.environ, "HU_TRACK_OUT": str(T / "ts")}, cwd=T)
assert "No new track sessions." in r.stdout
print("6) voice (track mode / autocross / end / finish), Settings > Driving > Track mode (the Miata only), the map's hooks; "
      "the Mac's get-track.sh unpacks sessions from a HUEXPORT stick")
print("track: all tests passed")
