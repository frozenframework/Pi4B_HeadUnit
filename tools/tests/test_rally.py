"""RallyCross, stage rally and TSD rally (track mode's new modes): pace notes from a road's shape (bin/hu_pacenotes.py),
following the car along a stage and calling the notes in time, the TSD timing (apps/nav/track-core.js in node), TSD
route files (bin/hu_track.py parse_tsd, tools/push-tsd.py), the voice commands, and the bridge: stages from a line,
grades changed, voice notes recorded on a recce and moved with the stage's line, sessions in each mode."""
import re, json, math, os, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request, wave
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_pacenotes as P, hu_track as HT, hu_listen as L
T = Path(tempfile.mkdtemp())
NODE = shutil.which("node")
R = 6371008.8

def build(segs, lon0=-95.4, lat0=30.3, step=2.0):
    """A road from pieces: ("s", metres) straight, ("r"/"l", radius, degrees) a bend -> [lon, lat] every `step` m."""
    x = y = h = 0.0; pts = [(x, y)]
    for s in segs:
        if s[0] == "s":
            for _ in range(int(s[1] / step)): x += step * math.sin(h); y += step * math.cos(h); pts.append((x, y))
        else:
            r, deg = s[1], s[2]; sign = 1 if s[0] == "r" else -1
            n = max(2, int(r * math.radians(deg) / step)); dh = sign * math.radians(deg) / n; st = r * math.radians(deg) / n
            for _ in range(n): h += dh / 2; x += st * math.sin(h); y += st * math.cos(h); h += dh / 2; pts.append((x, y))
    k = math.cos(math.radians(lat0))
    return [[lon0 + px / (k * math.pi / 180 * R), lat0 + py / (math.pi / 180 * R)] for px, py in pts]

# 1) pace notes from the road's shape: grades by radius (1 slowest .. 6 fastest), hairpins, tightens / opens, distances
road = build([("s", 200), ("r", 40, 90), ("s", 100), ("l", 100, 60), ("s", 15), ("r", 70, 50), ("s", 300), ("r", 14, 180), ("s", 80),
              ("l", 60, 40), ("l", 25, 40), ("s", 200), ("l", 30, 30), ("l", 90, 40), ("s", 100), ("r", 18, 90), ("s", 60)])
ns = P.notes(road)
texts = [n["text"] for n in ns]
assert texts[0] == "right 3, 100", texts            # r 40 m: grade 3; 100 m to the next
assert texts[1].startswith("left 5") and texts[1].endswith(" into"), texts      # r 100: 5; 15 m to the next: "into"
assert texts[2].startswith("right 4"), texts        # r 70: 4
assert texts[3].startswith("hairpin right"), texts
assert texts[4].startswith("left 2 tightens"), texts  # 60 m then 25 m the same way: one corner that tightens
assert any("opens" in x for x in texts), texts       # 30 m then 90 m: opens
assert ns[-1]["dir"] == "right" and ns[-1]["grade"] <= 2 and "right 4, 300" in texts
assert all(abs(n["at"] - P.along(road, [n["lon"], n["lat"]])) < 3 for n in ns), "each note's spot is on the line where it says"
assert P.regrade(ns[0], 5)["text"] == "right 5, 100" and P.regrade(ns[0], 9)["grade"] == 6
assert P.notes([]) == [] and P.notes(build([("s", 500)])) == [], "a straight road: no notes"
# a recce's GPS line (slow drift, like a real receiver): the same corners, within a grade
import random
random.seed(2); ex = ey = 0.0; drift = []
for p in road:
    ex = 0.98 * ex + random.gauss(0, 0.15); ey = 0.98 * ey + random.gauss(0, 0.15)
    drift.append([p[0] + ex / (111195 * math.cos(math.radians(30.3))), p[1] + ey / 111195])
rn = P.notes(drift, smooth_m=15)
assert len(rn) == len(ns) and all(a["dir"] == b["dir"] and abs(a["grade"] - b["grade"]) <= 1 for a, b in zip(rn, ns)), [x["text"] for x in rn]
print("1) pace notes: right 3 / left 5 into / right 4 / hairpin / tightens / opens, distances rounded; a recce's GPS line gives the same corners")

# 2) TSD route files: miles or km, CAST / free / resume / checkpoint / note, errors said by line
rows, unit, errs = HT.parse_tsd((ROOT / "tools/tsd-route-example.csv").read_text())
assert unit == "mi" and not errs and len(rows) == 8 and rows[0] == {"at": 0.0, "cast": round(30 * HT.MPH, 4), "shown": 30.0, "label": "Start - out of the parking lot"}
assert rows[3]["free"] is True and rows[4]["free"] is False and rows[5]["cp"] == "CP1" and rows[6]["note"].startswith("Railroad")
rows, unit, errs = HT.parse_tsd("km,action,value,note\n0,cast,60,\n2.5,speed,80,\nabc,cast,3,\n3,warp,,\n4,cast,500,\n1,cast,40,\n")
r25 = next(x for x in rows if x["at"] == 2500.0)
assert unit == "km" and abs(r25["cast"] - 80 / 3.6) < 1e-3 and [x["at"] for x in rows] == sorted(x["at"] for x in rows), "in mileage order"
assert any("line 4" in e for e in errs) and any("unknown action 'warp'" in e for e in errs) and any("out of range" in e for e in errs) and any("backwards" in e for e in errs), errs
assert HT.parse_tsd("")[2] == ["the file is empty"]
r = subprocess.run([sys.executable, str(ROOT / "tools/push-tsd.py"), str(ROOT / "tools/tsd-route-example.csv"), "--check"], capture_output=True, text=True)
assert r.returncode == 0 and "8 instructions" in r.stdout and "The file reads fine" in r.stdout, r.stdout + r.stderr
(T / "bad.csv").write_text("miles,action\n1,cats,,\n")
r = subprocess.run([sys.executable, str(ROOT / "tools/push-tsd.py"), str(T / "bad.csv"), "--check"], capture_output=True, text=True)
assert r.returncode == 1 and "unknown action" in r.stdout
print("2) TSD route files: miles or km; CAST, free zones, checkpoints, notes; every problem said with its line; push-tsd checks first")

# 3) voice commands
for said, want in (("rallycross", {"do": "track", "on": True, "what": "rallycross"}), ("start stage rally", {"do": "track", "on": True, "what": "stage"}),
                   ("road rally", {"do": "track", "on": True, "what": "tsd"}), ("time speed distance", {"do": "track", "on": True, "what": "tsd"}),
                   ("checkpoint", {"do": "track", "what": "checkpoint"}), ("mark checkpoint", {"do": "track", "what": "checkpoint"}),
                   ("end the rally", {"do": "track", "on": False}), ("autocross", {"do": "track", "on": True, "what": "autocross"})):
    assert L.parse(said) == want, (said, L.parse(said))
assert all(L.parse(p) for p in L.PHRASES)
print("3) voice: \"rallycross\", \"stage rally\", \"road rally\", \"checkpoint\", \"end the rally\"")

# 4) the timing in node: along a stage, the notes in time, the TSD clock
if NODE:
    js = """
import { PathTrack, stageGates, paceList, Pacer, Tsd, MILE, Timer, dist } from '%s';
const road = %s, out = {};
const P = new PathTrack(road); out.len = P.length;
out.mid = P.at(road[200][0], road[200][1]); out.far = P.at(road[200][0] + 0.001, road[200][1]);
const g = stageGates(road, 3); out.gates = { splits: g.splits.length, len: g.length };
// a timed stage run at 20 m/s, 10 fixes a second, along the road: the run, its splits, the notes each called once ahead of its corner
const tm = new Timer({ mode: 'autocross', start: g.start, finish: g.finish, splits: g.splits });
const notes = %s, voice = [{ at: notes[1].at + 5, cid: 'c1', replace: true }];
const list = paceList(notes, voice, 'both'); out.listN = list.length; out.listVoice = list.filter(x => x.voice).length;
out.mine = paceList(notes, voice, 'mine').length; out.autoOnly = paceList(notes, voice, 'auto').length; out.off = paceList(notes, voice, 'off').length;
const pace = new Pacer(list, 4); const called = []; const ev = []; let t = 1000;
const pts = [[road[0][0] - (road[1][0] - road[0][0]) * 10, road[0][1] - (road[1][1] - road[0][1]) * 10], ...road];
for (let i = 0; i < pts.length; i++) {
  if (i) t += dist(pts[i - 1], pts[i]) / 20;                       // (20 m/s along the road)
  const p = { t, lon: pts[i][0], lat: pts[i][1], v: 20, hdg: null };
  for (const e of tm.fix(p)) ev.push(e.type);
  const a = P.at(p.lon, p.lat);
  if (tm.running && a) for (const n of pace.due(a.s, 20)) called.push({ at: n.at, s: a.s, voice: !!n.voice });
}
out.ev = ev; out.run = tm.laps[0] && tm.laps[0].time; out.called = called;
// TSD: CAST 36 mph; driving at exactly 36 mph keeps the delta near 0; slower: late; a free zone holds it
const z = new Tsd({ rows: [{ at: 0, cast: 36 * 0.44704 }, { at: 2000, free: true }, { at: 2500, free: false }, { at: 3000, cast: 45 * 0.44704 }, { at: 3200, cp: 'CP1' }] });
const evs = []; let tt = 0, lat = 30.0, lon = -95.0;
const fixAt = (v) => { lat += v * 1 / 111195; tt += 1; for (const e of z.fix({ t: tt, lon, lat, v })) evs.push(e.type + (e.name ? ':' + e.name : '')); };
z.fix({ t: 0, lon, lat, v: 16.0934 }); z.go(0);
for (let i = 0; i < 100; i++) fixAt(36 * 0.44704);
out.onTime = z.delta();
for (let i = 0; i < 20; i++) fixAt(30 * 0.44704);
out.late = z.delta(); out.advise = z.advise(60) / 0.44704;
while (!z.free) fixAt(15);
const dFree = z.delta(); while (z.odo() < 2400) fixAt(8);              // (in the zone: slow, a stop - the delta stays)
out.inFree = z.free; out.freeHeld = z.delta() - dFree;
while (z.odo() < 3300) fixAt(20);
out.evs = evs; out.cast45 = Math.round(z.cast / 0.44704); out.marks = z.marks.map(m => m.name);
// standing still: the odometer doesn't creep
const o0 = z.odo(); for (let i = 0; i < 30; i++) { tt += 1; z.fix({ t: tt, lon: lon + 0.000002 * (i %% 2), lat, v: 0.2 }); } out.creep = z.odo() - o0;
// an odometer check: official 2.00 mi where it reads less -> the factor
const y = new Tsd({}); y.fix({ t: 0, lon, lat, v: 20 }); y.go(0); let yl = lat;
for (let i = 1; i <= 160; i++) { yl += 20 / 111195; y.fix({ t: i, lon, lat: yl, v: 20 }); }
out.raw = y.odo(); out.factor = y.calibrate(2 * MILE); out.after = y.odo();
const nc = new Tsd({ noCast: true }); nc.fix({ t: 0, lon, lat, v: 10 }); nc.go(0); nc.fix({ t: 5, lon, lat: lat + 0.0005, v: 10 }); out.nocast = [nc.delta(), nc.elapsed()];
console.log(JSON.stringify(out));
""" % ((ROOT / "apps/nav/track-core.js").as_uri(), json.dumps(road), json.dumps(ns))
    (T / "t.mjs").write_text(js)
    o = json.loads(subprocess.run([NODE, str(T / "t.mjs")], capture_output=True, text=True, check=True).stdout)
    assert abs(o["len"] - P.length_m(road)) < 1 and abs(o["mid"]["s"] - 400) < 3 and o["mid"]["d"] < 0.5 and o["far"]["d"] > 50
    assert o["gates"]["splits"] == 3
    assert o["listN"] == len(ns) and o["listVoice"] == 1, "the voice note replaces the auto note at its spot"
    assert o["mine"] == 1 and o["autoOnly"] == len(ns) and o["off"] == 0
    assert o["ev"][0] == "run_start" and o["ev"].count("split") == 3 and o["ev"][-1] == "run", o["ev"]
    assert abs(o["run"] - (o["gates"]["len"] - 2 * 5) / 20) < 0.3, o["run"]
    c = o["called"]
    assert len(c) == len(ns) and all(80 - 2.5 <= x["at"] - x["s"] <= 80 for x in c), c     # (4 s ahead at 20 m/s = 80 m, to within a fix)
    assert len({x["at"] for x in c}) == len(c), "each once"
    assert abs(o["onTime"]) < 0.5, o["onTime"]
    assert o["late"] > 2 and o["advise"] > 36, (o["late"], o["advise"])
    assert o["inFree"] and abs(o["freeHeld"]) < 0.01, "a free zone holds the delta"
    assert o["evs"] == ["free", "free", "cast", "cp_due:CP1"] and o["cast45"] == 45, o["evs"]     # (the first CAST is set at the start)
    assert o["creep"] < 0.5, "standing still: no creep"
    assert abs(o["after"] - 2 * 1609.344) < 0.5 and abs(o["factor"] - 2 * 1609.344 / o["raw"]) < 1e-6
    assert o["nocast"][0] is None and o["nocast"][1] == 5
    print("4) along a stage: the run timed gate to gate with 3 splits; every note called once, 4 s ahead; TSD on time / late / free zone / CAST from the route; odometer check")
else:
    print("4) skipped (needs node)")

# 5) the bridge: stages from a line, the notes list, voice notes on a recce, TSD routes, sessions in each mode
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
fb = T / "bin"; fb.mkdir(); played = T / "played.wav"
(fb / "pw-play").write_text(f"#!/bin/sh\ncat > {played}\n"); (fb / "pw-play").chmod(0o755)
(fb / "rec").write_text("#!/usr/bin/env python3\nimport sys, time\nwhile True:\n    sys.stdout.buffer.write(b'\\x10\\x00' * 1600); sys.stdout.flush(); time.sleep(0.1)\n"); (fb / "rec").chmod(0o755)
data = T / "data"; (data / "track" / "tsd").mkdir(parents=True); media = T / "media"; (media / "STICK" / "tsd").mkdir(parents=True)
shutil.copy(ROOT / "tools/tsd-route-example.csv", data / "track" / "tsd" / "club-rally.csv")
(media / "STICK" / "tsd" / "night.csv").write_text("miles,action,value\n0,cast,40\n3,cast,50\n")
for d in ("user", "usage", "run"): (T / d).mkdir()
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nTRACK_MODE=1\n"
                           f"VEHICLE_ID=miata\nLISTEN=0\nCLIP_RECORD_CMD={fb / 'rec'}\nDIAG_UPLOAD_START_WAIT=9999\n")
env = {**os.environ, "PATH": f"{fb}:{os.environ['PATH']}", "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data),
       "APP_DIR": str(ROOT / "apps"), "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(media), "POWER_STATE_FILE": str(T / "st.json"),
       "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
def call(p, body=None):
    rq = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(rq, timeout=60).read())
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "a"), stderr=subprocess.STDOUT)
try:
    for _ in range(80):
        try: call("/api/settings"); break
        except OSError: time.sleep(0.25)
    s = call("/api/settings")
    assert s["paceNotes"] == "both" and s["paceLead"] == 4 and s["rxCone"] == 2 and s["tsdFactor"] == 1
    g = call("/api/track?stages=1&tsd=1")
    assert g["stages"] == [] and {(x["name"], x["where"]) for x in g["tsd"]} == {("club-rally", "head unit"), ("night", "USB")}
    assert next(x for x in g["tsd"] if x["name"] == "club-rally")["rows"][1]["shown"] == 42
    # a stage from the map's line: notes worked out, listed
    r = call("/api/track", {"op": "stage_new", "line": road, "name": "Sawmill Rd"})
    sid = r["id"]; assert r["ok"] and r["place"]["name"] == "Sawmill Rd" and [n["text"] for n in r["place"]["notes"]] == texts
    g = call("/api/track?stages=1")["stages"]
    assert g == [{"id": sid, "name": "Sawmill Rd", "length_m": round(P.length_m(road)), "notes": len(ns), "voice": 0, "from": "map", "best": None, "runs": 0,
                  "created": g[0]["created"]}], g
    pl = call(f"/api/track/place/{sid}"); assert len(pl["line"]) == len(road) and pl["kind"] == "stage"
    # the notes list: a grade up, a note out
    r = call("/api/track", {"op": "stage_note", "id": sid, "i": 0, "grade": 4}); assert r["notes"][0]["text"] == "right 4, 100"
    r = call("/api/track", {"op": "stage_note", "id": sid, "i": 1, "delete": True}); assert len(r["notes"]) == len(ns) - 1
    # a recce of it: a voice note held at a spot (recorded from the mic), then the recce's own line
    r = call("/api/track", {"op": "clip_start", "id": sid}); assert r["ok"] and r["cid"].startswith("c")
    time.sleep(0.9)
    spot = road[300]
    r = call("/api/track", {"op": "clip_stop", "id": sid, "at": 600, "lon": spot[0], "lat": spot[1]})
    assert r["ok"] and 500 <= r["note"]["ms"] <= 2000 and r["note"]["at"] == 600, r
    cid = r["note"]["cid"]; clip = data / "track" / "clips" / sid / f"{cid}.wav"
    with wave.open(str(clip)) as w: assert w.getframerate() == 16000 and w.getnchannels() == 1
    call("/api/track", {"op": "clip_start", "id": sid}); time.sleep(0.05)
    assert call("/api/track", {"op": "clip_stop", "id": sid, "at": 10})["error"] == "short", "a tap isn't a note"
    shifted = [[p[0], p[1] + 3 / 111195] for p in road[10:]]          # (the recce's line: 3 m off, starting 20 m in)
    r = call("/api/track", {"op": "recce_done", "id": sid, "line": shifted})
    v = r["place"]["voice"]; assert len(v) == 1 and abs(v[0]["at"] - (600 - 20)) < 4, v                 # (the note stays where it was said)
    assert r["place"]["from"] == "recce" and len(r["place"]["notes"]) == len(ns)
    r = call("/api/track", {"op": "voice_set", "id": sid, "cid": cid, "replace": True}); assert r["voice"][0]["replace"] is True
    assert call("/api/track", {"op": "clip_play", "id": sid, "cid": cid})["ok"]
    for _ in range(40):
        if played.exists() and played.stat().st_size == clip.stat().st_size: break
        time.sleep(0.05)
    assert played.read_bytes() == clip.read_bytes(), "played through the speakers"
    # a new stage by driving it: its voice notes (said before the stage existed) move with it
    call("/api/track", {"op": "clip_start", "id": ""}); time.sleep(0.6)
    r = call("/api/track", {"op": "clip_stop", "id": "", "at": 100, "lon": road[50][0], "lat": road[50][1]}); assert r["ok"] and r["stage"] == "new"
    r = call("/api/track", {"op": "recce_done", "id": "", "line": road[:400], "voice": [r["note"]]})
    new_id = r["id"]; assert r["place"]["from"] == "recce" and r["place"]["name"] == "Stage 2" and len(r["place"]["voice"]) == 1
    assert (data / "track" / "clips" / new_id / f"{r['place']['voice'][0]['cid']}.wav").is_file() and not list((data / "track" / "clips" / "new").glob("*.wav"))
    # bad input: said, not crashed
    for bad in ({"op": "stage_new", "line": [[1, 2]]}, {"op": "stage_note", "id": "nope", "i": 0}, {"op": "clip_play", "id": sid, "cid": "../../etc"},
                {"op": "stage_note", "id": sid, "i": 99, "grade": 2}):
        try: call("/api/track", bad); raise AssertionError(bad)
        except urllib.error.HTTPError as e: assert e.code == 400, bad
    # sessions in the new modes, with their summaries in the bundle's README
    for mode, summary in (("rallycross", {"mode": "rallycross", "laps": [{"n": 1, "time": 48.62, "cones": 1, "penalty": 2, "dnf": False}, {"n": 2, "time": 47.1, "cones": 0, "dnf": True}], "best": 50.62}),
                          ("stage", {"mode": "stage", "laps": [{"n": 1, "time": 187.4, "stage": "Sawmill Rd"}]}),
                          ("tsd", {"mode": "tsd", "laps": [], "checkpoints": [{"name": "CP1", "odo_mi": 12.4, "t": 1234.5, "delta": 2.3}], "factor": 1.0073})):
        r = call("/api/track", {"op": "start", "place": "stage-rally" if mode == "stage" else mode, "mode": mode})
        meta = json.loads((data / "track" / "sessions" / f"{r['session']}.meta.json").read_text()); assert meta["mode"] == mode
        call("/api/track", {"op": "samples", "session": r["session"], "samples": [{"t": 1797600000 + i, "lat": 30.3 + i * 1e-5, "lon": -95.4, "v": 10} for i in range(5)]})
        e = call("/api/track", {"op": "end", "session": r["session"], "summary": summary})
        import tarfile
        with tarfile.open(data / "track" / "export" / e["export"]) as tf:
            rd = tf.extractfile(next(m for m in tf.getmembers() if m.name.endswith("README.txt"))).read().decode()
        if mode == "rallycross": assert "+2 s (1 cones)  = 50.620  best" in rd and "DNF" in rd, rd
        if mode == "stage": assert "Runs:" in rd and "3:07.400" in rd, rd
        if mode == "tsd": assert "CP1: 12.40 mi at 20:34.500, +2.3 s" in rd, rd
    r = call("/api/track", {"op": "start", "place": "x", "mode": "warp"})
    assert json.loads((data / "track" / "sessions" / f"{r['session']}.meta.json").read_text())["mode"] == "circuit", "an unknown mode: a circuit"
    # deleting a stage takes its voice notes with it
    assert call("/api/track", {"op": "stage_delete", "id": sid})["ok"] and not clip.exists() and len(call("/api/track?stages=1")["stages"]) == 1
    logs = "".join(p.read_text() for p in (T / "usage").glob("*.jsonl"))
    logs = re.sub(r'"(t|mono)": [0-9.]+', '"\\1": 0', logs)          # (a time like 1797913030.31 holds "30.3")
    assert '"stage"' in logs and '"voice_note"' in logs and "30.3" not in logs and "-95.4" not in logs, "no positions in the log"
finally:
    b.terminate(); b.wait(5)
print("5) the bridge: a stage from a line with its notes; grades changed; a voice note recorded, kept where it was said through a recce, played;")
print("   a new stage by driving; TSD routes from the head unit and a USB stick; sessions in each mode with their README; no positions logged")

# 6) wiring: the screens, Settings, the map's tap for a stage's ends
nav = (ROOT / "apps/nav/index.html").read_text(); th = (ROOT / "apps/theme/index.html").read_text()
navjs = (ROOT / "apps/nav/nav.js").read_text(); tr = (ROOT / "apps/nav/track.js").read_text(); thjs = (ROOT / "apps/theme/theme.js").read_text()
for i in ("trkStage", "trkTsd", "stgNote", "stgRec", "stgRecceDone", "tsdDelta", "tsdOdo", "tsdCast", "tsdPad", "tsdGo", "tsdCp", "trkSheetList", "trkSheetBody", "trkMapBar"):
    assert f'id="{i}"' in nav, i
for i in ("trackGoRx", "trackGoStage", "trackGoTsd", "paceNotes", "paceLead", "rxCone", "tsdFactor"): assert f'id="{i}"' in th, i
assert "mapTap: (fn)" in navjs and "state.mapTapHook" in navjs and "['circuit', 'autocross', 'rallycross', 'stage', 'tsd']" in navjs
assert "closed()" in tr and "T.closedOk = true" in tr and "if (!T.closedOk) sheet('closed')" in tr, "a timed stage run only after 'closed stages only'"
assert "go('rallycross')" in thjs and "go('stage')" in thjs and "go('tsd')" in thjs
assert '"tsd" in' not in (ROOT / "bin/hu-diag.sh").read_text() and "clips" not in (ROOT / "bin/hu-diag.sh").read_text(), "voice notes never in the diagnostics"
print("6) wiring: the stage and TSD screens, Settings' modes and rows, the map's tap, the closed-stage check; voice notes never in diagnostics")
print("rally: all tests passed")
