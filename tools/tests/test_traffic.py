"""Traffic in routing and arrival times (bin/hu_traffic.py): Valhalla's own live-traffic file (traffic.tar, one
speed per road direction) written with what's known now - TomTom's live speeds along the route ahead when
online, DriveTexas closures, otherwise this hour of the week's prediction from every speed seen before (TomTom's
answers and the car's own GPS). Live wins while fresh; a closure is avoided; off clears it all. The real Valhalla
on a test map: I-45 and a slower road beside it, both 11 km."""
import json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_traffic as H

# 1) Valhalla's TrafficSpeed bits
v = H.pack(64, congestion=20, incident=True); u = H.unpack(v)
assert u == {"overall": 64, "speed1": 64, "breakpoint1": 255, "congestion1": 20, "incident": True, "valid": True}, u
assert H.unpack(H.pack(0, 63))["overall"] == 0 and H.unpack(H.pack(0))["valid"] and not H.unpack(0)["valid"]
assert H.unpack(H.pack(400))["overall"] == 252 and H.unpack(H.pack(1))["overall"] == 2, "clamped; a crawl isn't a closure"
assert H.congestion(110, 110) == 1 and H.congestion(0, 110) == 63 and H.congestion(55, 110) == 32 and H.congestion(50, None) == 0
assert H.split_edge(67130632) == (67130632 & 0x1FFFFFF, 2) and H.bucket(time.mktime((2026, 12, 7, 7, 30, 0, 0, 0, -1))) == 7   # Monday 7:30
print("1) speeds in Valhalla's live-traffic format: 2 km/h steps, whole-edge, congestion, closure = 0")

# 2) the profile: an average per road and hour of the week; borrowed hours; one jam doesn't decide it
T = Path(tempfile.mkdtemp())
P = H.Profile(T / "p.sqlite")
mon7 = time.mktime((2026, 12, 7, 7, 10, 0, 0, 0, -1)); tue7 = mon7 + 86400; sat7 = mon7 + 5 * 86400
P.road(1, base_kph=110); P.add([(1, 30, 1.0)], t=mon7, src="tomtom")
p = P.predict(H.bucket(mon7)); assert p[1] == 70.0, p                     # (30 + 110 x PRIOR 1) / 2
for _ in range(9): P.add([(1, 30, 1.0)], t=mon7)
assert P.predict(H.bucket(mon7))[1] < 40, "seen again and again: it's that slow at that hour"
assert 40 < P.predict(H.bucket(tue7))[1] < 75, "Tuesday 7:00 borrows Monday 7:00, counting for less"
assert 1 not in P.predict(H.bucket(sat7)), "not a Saturday"
assert 1 not in P.predict(H.bucket(mon7) + 3), "nor 10:00"
P.add([(2, 50, 1.0)], t=mon7)                                             # (no map speed known: as seen)
assert P.predict(H.bucket(mon7))[2] == 50.0 and P.counts()["roads"] == 2
for _ in range(200): P.add([(2, 100, 1.0)], t=mon7)
assert P.predict(H.bucket(mon7))[2] > 98, "old patterns fade (at most MAX_N samples count)"
print("2) the profile: per road and hour of the week, borrowed from the same hour of other weekdays, pulled toward the map's speed")

try:
    import osmium, valhalla, hu_valhalla_tar as V
    from valhalla import get_config, Actor
except ImportError:
    print("3-8) skipped (needs osmium + valhalla)"); print("traffic: all tests passed"); sys.exit(0)

def build(folder, extra=False):
    folder.mkdir(parents=True, exist_ok=True); pbf = folder / "m.osm.pbf"
    w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
    ids = iter(range(1, 100000))
    def node(lon, lat): i = next(ids); w.add_node(N(id=i, location=(lon, lat), tags={})); return i
    A = node(-95.45, 30.30); B = node(-95.45, 30.40)
    hw = [A] + [node(-95.45, 30.30 + 0.1 * k / 20) for k in range(1, 20)] + [B]
    alt = [A] + [node(-95.44, 30.30 + 0.1 * k / 20) for k in range(1, 20)] + [B]
    x = [node(-95.46, 30.30 + 0.01 * k) for k in range(5)] if extra else []     # (a new road elsewhere: the map's ids move)
    w.add_way(W(id=1, nodes=hw, tags={"highway": "motorway", "name": "I-45", "maxspeed": "70 mph"}))
    w.add_way(W(id=2, nodes=alt, tags={"highway": "primary", "name": "Frontage", "maxspeed": "45 mph"}))
    if x: w.add_way(W(id=9, nodes=x, tags={"highway": "residential", "name": "New St"}))
    w.close()
    tiles = folder / "tiles"; tiles.mkdir(exist_ok=True)
    cfg = get_config(tile_extract="", tile_dir=str(tiles), verbose=False); cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""
    (folder / "v.json").write_text(json.dumps(cfg))
    subprocess.run([str(Path(valhalla.__file__).parent / "bin" / "valhalla_build_tiles"), "-c", str(folder / "v.json"), str(pbf)],
                   check=True, capture_output=True)
    V.pack(tiles, folder / "valhalla_tiles.tar")
    return folder / "valhalla_tiles.tar"

M = T / "map"; TILES = build(M)
REQ = {"locations": [{"lon": -95.45, "lat": 30.301}, {"lon": -95.45, "lat": 30.399}], "costing": "auto"}
def actor_for(extract):
    cfg = get_config(tile_extract=str(TILES), tile_dir="", verbose=False)
    if extract: cfg["mjolnir"]["traffic_extract"] = str(extract)
    return Actor(cfg)
def route(a, now=True):
    r = json.loads(a.route(json.dumps({**REQ, **({"date_time": {"type": 0}} if now else {})})))["trip"]
    names = sum([m.get("street_names") or [] for m in r["legs"][0]["maneuvers"]], [])
    return round(r["summary"]["time"]), "Frontage" in names

# 3) traffic.tar: made for the tiles, sparse; a speed written changes the next route at once
X = T / "traffic.tar"; assert H.build_skeleton(TILES, X) and H.skeleton_fits(TILES, X)
assert not H.skeleton_fits(build(T / "other", extra=True), X), "made for other tiles: not used"
a = actor_for(X); tt = H.TrafficTar(X)
free, via = route(a); assert not via
hw = H.match_line(a, [[-95.45, 30.30], [-95.45, 30.40]]); back = H.match_line(a, [[-95.45, 30.40], [-95.45, 30.30]])
assert len(hw) == 1 and hw[0]["way"] == 1 and back[0]["edge"] != hw[0]["edge"] and back[0]["heading"] == 180, (hw, back)
assert H.match_line(a, [[-95.40, 30.30], [-95.40, 30.40]]) == [], "a line on no road matches nothing"
tt.set(hw[0]["edge"], 20, 110); slow, via = route(a); assert via and slow > free * 1.5, (slow, free)
assert route(a, now=False)[0] == free, "only routes that ask for now (date_time) use it"
tt.close_road(hw[0]["edge"]); assert route(a)[1], "closed: around it"
tt.clear(hw[0]["edge"]); assert route(a) == (free, False)
tt.set(back[0]["edge"], 5); assert route(a) == (free, False), "the other direction's jam doesn't slow this one"
tt.clear(back[0]["edge"]); tt.close()
print("3) traffic.tar: a speed written for a road direction changes the next route; closed = around; cleared = as before")

# 4) the engine: live TomTom along the route when online, the prediction when not
calls, online, clock = [], {"v": True}, {"t": time.time() // 3600 * 3600 + 300}   # (5 min into an hour: the jump below stays in it)
SEG = lambda kph, closed=False: json.dumps({"flowSegmentData": {"currentSpeed": kph, "freeFlowSpeed": 110, "confidence": 0.95,
    "roadClosure": closed, "coordinates": {"coordinate": [{"latitude": 30.30 + i * 0.005, "longitude": -95.45} for i in range(21)]}}})
answer = {"tomtom": SEG(20), "dt": json.dumps({"features": []})}
def http(url, timeout=8):
    calls.append(url)
    if "fail" in answer: raise OSError(f"boom {url}")
    return answer["tomtom"] if "api.tomtom.com" in url else answer["dt"]
KEY = T / "traffic-key"; KEY.write_text("abcdefghijklmnopqrstuvwxyz123456")
on = {"v": True}; state = {"a": None, "ex": None}; logs = []
def with_actor(fn):
    ex = E.actor_extract()
    if state["a"] is None or state["ex"] != ex: state["a"], state["ex"] = actor_for(ex), ex
    return fn(state["a"])
def engine():
    return H.Engine(T / "eng", TILES, with_actor, lambda: on["v"], KEY, log=logs.append, http=http, online=lambda: online["v"],
                    status_file=T / "status.json", now=lambda: clock["t"])
E = engine()
E.cycle()
for _ in range(100):
    if E.building is None: break
    time.sleep(0.05)
assert E.ready() and E.actor_extract(), "traffic.tar made in the background"
base = json.loads(actor_for(None).route(json.dumps(REQ)))["trip"]
shape = [list(p) for p in __import__("valhalla.utils", fromlist=["x"]).decode_polyline(base["legs"][0]["shape"])]
E.set_route(shape, base["summary"]["time"])
for i in range(25): E.fix(-95.45, 30.3005 + i * 0.0002, 22, clock["t"] - 25 + i)
E.cycle(); st = E.status()
assert st["source"] == "live" and st["roads"]["live"] >= 1 and st["tomtom"]["month"] == 1 and st["key"] is True, st
assert sum("api.tomtom.com" in c for c in calls) == 1, "one TomTom answer covers the whole segment"
assert route(state["a"])[1], "jammed I-45: around it on the other road"
s = json.dumps(st) + (T / "status.json").read_text() + "".join(map(str, logs))
assert "abcdefghijklmnop" not in s and "30.3" not in json.dumps(st), "no key, no places in the status"
answer["fail"] = 1; E.cover = []; E.cycle(); del answer["fail"]
assert "abcdefghijklmnop" not in E.status()["error"] and "<key>" in E.status()["error"], E.status()["error"]
print("4) online: TomTom's speed along the route ahead (one question per road segment), the route goes around a jam; the key never shown")

# 5) offline afterwards: the live speed expires, the prediction (from it and the car's GPS) takes over
online["v"] = False; n = len(calls)
clock["t"] += H.LIVE_TTL + 60; E.cycle()
st = E.status(); assert len(calls) == n and st["source"] == "predicted" and st["roads"]["live"] == 0 and st["roads"]["predicted"] >= 1, st
pred = H.unpack(E.tar.read(hw[0]["edge"]))["overall"]; assert 40 <= pred <= 80, pred           # ~ (20 + 113) / 2
assert st["learned"]["by_source"], st["learned"]
on["v"] = False; E.cycle(); assert not H.unpack(E.tar.read(hw[0]["edge"]))["valid"] and E.status()["on"] is False
on["v"] = True; E.cycle(); assert H.unpack(E.tar.read(hw[0]["edge"]))["valid"]
print("5) offline: this hour's prediction from what was seen before; Traffic off clears traffic.tar, on writes it again")

# 6) the car's own speed: learned on the road it drove, at that hour
E.end_route(); E.learned_to = 0
with E.lock: E.fixes = []
for i in range(40): E.fix(-95.44, 30.31 + i * 0.0001, 10.0, clock["t"] - 40 + i)     # on the other road at 36 km/h
assert E.learn() >= 1
alt = H.match_line(state["a"], [[-95.44, 30.30], [-95.44, 30.40]])[0]["edge"]
got = H.Profile(T / "eng" / "profile.sqlite").predict(H.bucket(clock["t"]))
assert alt in got and 36 <= got[alt] <= 75, got                                     # (36 seen once, pulled toward 72)
with E.lock: E.fixes = []
E.learned_to = 0
for i in range(40): E.fix(-95.44, 30.35, 0.0, clock["t"] - 40 + i)                # parked: nothing learned
assert E.learn() == 0
print("6) the car's own GPS: its average speed on each road it drives, by hour of the week; parked: nothing")

# 7) DriveTexas: a closure (I-45 northbound) is routed around, kept offline until it ends; TomTom's budget holds
online["v"] = True; E._online = (0, False); E._dt_at = 0
now_ms = int(clock["t"] * 1000)
answer["dt"] = json.dumps({"features": [{"type": "Feature", "properties": {"OBJECTID": 7, "CNSTRNT_TYPE_CD": "Z", "TRVL_DRCT_CD": "NB",
    "COND_START_TS": now_ms - 3600000, "COND_END_TS": now_ms + 3 * 3600000, "CNSTRNT_DELAY_FLAG": "Y"},
    "geometry": {"type": "LineString", "coordinates": [[-95.45, 30.40], [-95.45, 30.35], [-95.45, 30.30]]}}]})
E.set_route(shape, base["summary"]["time"]); answer["tomtom"] = SEG(110)
E.cycle(); st = E.status()
assert st["roads"]["closure"] == 1 and route(state["a"])[1], st
assert not H.unpack(E.tar.read(back[0]["edge"]))["valid"] or H.unpack(E.tar.read(back[0]["edge"]))["overall"] > 0, "southbound stays open"
online["v"] = False; E._online = (0, False); E.cycle(); assert E.status()["roads"]["closure"] == 1, "kept offline"
clock["t"] += 4 * 3600; E.cycle(); assert E.status()["roads"]["closure"] == 0, "over at its end time"
E.set_route(shape, base["summary"]["time"]); E.month_cap = 0; online["v"] = True; E._online = (0, False); n = len(calls); E.cycle()
assert not any("tomtom" in c for c in calls[n:]) and "limit" in E.status()["error"], "TomTom's free tier: never past the monthly limit"
KEY.unlink(); E.month_cap = 15000; E.set_route(shape, base["summary"]["time"]); n = len(calls); E.cycle()
assert not any("tomtom" in c for c in calls[n:]) and E.status()["key"] is False, "no key: no TomTom"
print("7) DriveTexas closures avoided (its direction only), kept offline until they end; TomTom: within the monthly limit, only with a key")

# 8) a start later: what the last one wrote is cleared first; a new map: roads found again by way, point and heading
E.tar.set(hw[0]["edge"], 5); E._save_written({hw[0]["edge"]: 1})
E2 = engine(); assert E2.ready() and not H.unpack(E2.tar.read(hw[0]["edge"]))["valid"], "stale speeds from the last start cleared"
before = H.Profile(T / "eng" / "profile.sqlite").counts()["roads"]
shutil.copy(build(T / "map2", extra=True), TILES); os.utime(TILES, None)
state["a"] = None
E3 = engine(); E3.cycle()
for _ in range(200):
    if E3.building is None: break
    time.sleep(0.05)
E3.cycle(); state["a"] = None
moved = H.Profile(T / "eng" / "profile.sqlite")
assert moved.counts()["roads"] == before and E3.tar_map == E3.map_id(), (moved.counts(), before)
new_hw = H.match_line(with_actor(lambda a: a) and state["a"], [[-95.45, 30.30], [-95.45, 30.40]])[0]["edge"]
assert new_hw in moved.predict(H.bucket(clock["t"] - 4 * 3600 - H.LIVE_TTL - 60)) or new_hw in moved.free_speeds(), "I-45's history moved to its new id"
print("8) restarts clear stale speeds; a new map: the history follows each road to its new id")

# 8b) a starting profile from Google Maps Timeline (tools/timeline-traffic.py on your computer -> the head unit)
TL = T / "tl.json"
TL.write_text(json.dumps([
    {"startTime": "2026-12-01T07:00:00.000-06:00", "endTime": "2026-12-01T07:15:00.000-06:00",
     "activity": {"start": "geo:30.301,-95.450", "end": "geo:30.399,-95.450", "distanceMeters": "10900", "topCandidate": {"type": "in passenger vehicle"}}},
    {"startTime": "2026-12-01T07:00:00.000-06:00", "endTime": "2026-12-01T08:00:00.000-06:00",
     "timelinePath": [{"point": "geo:30.334,-95.450", "durationMinutesOffsetFromStartTime": "5"},
                      {"point": "geo:30.367,-95.450", "durationMinutesOffsetFromStartTime": "10"}]},
    {"startTime": "2026-12-02T07:00:00.000-06:00", "endTime": "2026-12-02T07:02:00.000-06:00",       # (too short)
     "activity": {"start": "geo:30.301,-95.450", "end": "geo:30.305,-95.450", "distanceMeters": "450", "topCandidate": {"type": "in passenger vehicle"}}},
    {"startTime": "2026-12-01T09:00:00.000-06:00", "endTime": "2026-12-01T09:30:00.000-06:00", "visit": {"topCandidate": {"placeLocation": "geo:30.4,-95.45"}}},
    {"startTime": "2026-12-01T10:00:00.000-06:00", "endTime": "2026-12-01T10:20:00.000-06:00",
     "activity": {"start": "geo:30.301,-95.450", "end": "geo:30.399,-95.450", "distanceMeters": "10900", "topCandidate": {"type": "walking"}}}]))
SEED = T / "traffic-seed.json"
subprocess.run([sys.executable, str(ROOT / "tools/timeline-traffic.py"), str(TL), str(TILES), "-o", str(SEED)], check=True, capture_output=True)
seed = json.loads(SEED.read_text())
assert seed["format"] == 1 and seed["stats"]["used"] == 1 and seed["stats"]["skipped_short"] == 1, seed["stats"]
sp = {(e, h): k for e, h, k, w in seed["speeds"]}; I45 = H.match_line(with_actor(lambda a: a), [[-95.45, 30.30], [-95.45, 30.40]])[0]["edge"]
assert list(sp) == [(I45, 31)] and 40 < sp[(I45, 31)] < 48, sp          # 11 km in 15 min, Tuesday 7:00 (Central)
assert "2026-12" not in SEED.read_text() and "visit" not in SEED.read_text(), "no dates, no places visited"
(E3.inbox).mkdir(exist_ok=True); shutil.copy(SEED, E3.inbox / "seed-1.json")
usb = T / "media" / "STICK"; usb.mkdir(parents=True); shutil.copy(SEED, usb / "traffic-seed.json"); E3.media_root = T / "media"
(E3.inbox / "junk.json").write_text("{}")
n = E3.imports()
assert n == 1 and not (E3.inbox / "seed-1.json").exists() and (usb / "traffic-seed.json").exists(), "once (same file twice), inbox emptied, the stick left alone"
assert (E3.inbox / "junk.bad").exists() and E3.imports() == 0
got = H.Profile(T / "eng" / "profile.sqlite").predict(31)
assert I45 in got and got[I45] < 105, got                      # (one coarse drive moves it a little: weight 0.3)
assert E3.status()["imported"]["roads"] == 1
print("8b) Google Maps Timeline drives -> per road and hour of the week speeds (no dates or places), merged once from Wi-Fi or a USB stick")

# 9) the bridge, Settings and diagnostics
br = (ROOT / "bin/hu-bridge.py").read_text(); nav = (ROOT / "apps/nav/nav.js").read_text()
th = (ROOT / "apps/theme/theme.js").read_text(); html = (ROOT / "apps/theme/index.html").read_text()
assert '**({"date_time": {"type": 0}} if traffic_on() else {})' in br and '"traffic": True,' in br
assert 'cfg["mjolnir"]["traffic_extract"] = mt[1]' in br and 'app["traffic"] = asyncio.create_task(traffic_watch())' in br
api = br[br.index("async def traffic_api"):br.index("def decode_polyline6")]
assert "k.isalnum() and 16 <= len(k) <= 64" in api and "mode=0o600" in api and "TRAFFIC.status" in api and "settings.json" not in api
assert 'if e.get("event") == "route_end": TRAFFIC.end_route()' in br and "gps.on_fix = to_traffic" in br and "TRAFFIC.fix(f.get(\"lon\")" in br
assert "async function trafficCheck(remaining)" in nav and "nav.traffic_faster" in nav and "secs = base * (state.etaAdj || 1)" in nav
assert "'traffic', 'gMeter', 'focusMode'" in th and "function wireTraffic()" in th and 'id="traffic"' in html and 'id="trafficKey"' in html
assert 'id="traffic"' in html.split('<section id="drive"')[1].split("</section>")[0], "the switch is on the Driving page"
diag = (ROOT / "bin/hu-diag.sh").read_text(); assert "headunit-traffic.json" in diag and "TomTom key: set" in diag and "cat \"$H/.config/headunit/traffic-key" not in diag
assert "/var/lib/headunit/traffic" in (ROOT / "setup.d/80-nav.sh").read_text()
if shutil.which("node"):
    js = re.search(r"(const TRAFFIC_EVERY = .*?\nasync function trafficCheck\(remaining\) \{.*?\n\}\n)", nav, re.S).group(1) + r"""
const SIM = false, PREVIEW = false, track = null;
let now = 1e9; Date.now = () => now; const logs = []; const logEvent = (e, f) => logs.push([e, f]);
const toast = () => {}, say = () => {}, t = (k, v) => k + JSON.stringify(v || {}); const camsOn = () => false, savedStyle = () => "fastest";
let answer = null, began = null; const api = async (u, o) => u === '/api/route' ? answer : {};
const beginRoute = (r, d, why) => { began = why; };
const state = { route: {}, rerouting: false, settings: { traffic: true }, pos: [0, 0], dest: { lnglat: [1, 1] }, speed: 20, heading: 0,
  units: 'metric', etaBase: 1800, etaAdj: null, trafficAt: 0 };
(async () => {
  answer = { summary: { time: 2400, length: 30 }, traffic: 'live' }; await trafficCheck(30000);       // same way, slower: arrival later
  const adj = state.etaAdj;
  now += 300001; answer = { summary: { time: 1500, length: 25 }, traffic: 'live' }; state.etaAdj = null; await trafficCheck(30000);   // another way, 5 min faster
  const switched = began;
  began = null; now += 1000; await trafficCheck(30000);                                    // (not again within 5 minutes)
  now += 300001; answer = { summary: { time: 1750, length: 25 }, traffic: 'live' }; await trafficCheck(30000);   // only 50 s faster: stays
  console.log(JSON.stringify({ adj, switched, again: began, logs }));
})();
"""
    o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert abs(o["adj"] - 2400 / 1800) < 1e-9 and o["switched"] == "traffic" and o["again"] is None, o
    assert [l[0] for l in o["logs"]] == ["traffic_eta", "traffic_faster"], o["logs"]
print("9) routes ask for traffic when it's on; every 5 min on the way: a faster way around traffic is taken, else the arrival time follows it")
print("traffic: all tests passed")
