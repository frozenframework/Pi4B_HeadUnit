"""Voice commands: what was said -> a command (bin/hu_listen.py), listening (a stand-in recognizer and
microphone), the speech model download, roads to avoid and the stretch ahead to go around (bin/hu_route_avoid.py,
the real Valhalla on a test map: I-45, US 190 beside it and Back Rd further out), the bridge's /api/listen and
/api/route, and the map carrying the command out (apps/nav/nav.js in node, with stand-ins)."""
import io, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request, zipfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_listen as L, hu_route_avoid as A
T = Path(tempfile.mkdtemp())

# 1) the words -> a command
P = L.parse
assert P("There appears to be traffic ahead, avoid all major roads") == {"do": "avoid", "roads": ["major"], "ahead": True}
assert P("there is traffic ahead avoid all major roads") == {"do": "avoid", "roads": ["major"], "ahead": True}
assert P("avoid tolls and highways") == {"do": "avoid", "roads": ["highways", "tolls"], "ahead": False}
assert P("avoid the freeway and major roads")["roads"] == ["major"], "major roads include the freeways"
assert P("there's a wreck up ahead") == {"do": "avoid", "roads": [], "ahead": True}
assert P("stop avoiding highways") == {"do": "allow", "roads": ["highways"]} and P("use all roads") == {"do": "allow", "roads": []}
assert P("don't avoid tolls") == {"do": "allow", "roads": ["tolls"]}
assert P("switch to scenic") == {"do": "style", "style": "scenic"} and P("less stops")["style"] == "manual" and P("take the fastest route")["style"] == "fastest"
assert P("cancel the route") == {"do": "cancel"} and P("never mind") == {"do": "none"} and P("cancel that") == {"do": "none"}
assert P("undo") == {"do": "undo"} and P("reroute") == {"do": "reroute"}
assert P("how long until I get there")["what"] == "eta" and P("what time will I get there")["what"] == "arrive"
assert P("how far is it")["what"] == "left_dist" and P("how far to the next turn")["what"] == "next_turn" and P("what road is this")["what"] == "road"
assert P("") is None and P("[unk]") is None and P("play some music") is None and P("call mom") is None
bad = [p for p in L.PHRASES if not P(p)]
assert not bad, f"phrases the commands engine hears that mean nothing: {bad}"
g = json.loads(L.grammar()); assert g[-1] == "[unk]" and len(g) == len(set(L.PHRASES)) + 1
print(f"1) what was said -> a command: {len(L.PHRASES)} phrases, all understood; traffic ahead + major roads, allow, styles, questions")

# 2) listening: a stand-in microphone (a program printing silence then 'speech') and recognizer
class FakeEngine(L.Engine):
    name = "commands"
    def __init__(self, say="there is traffic ahead avoid all major roads", after=6, ready=True):
        self.say, self.after, self._ready = say, after, ready
    def ready(self): return self._ready
    def session(self):
        eng = self
        class S:
            n = 0
            def feed(s, pcm): s.n += 1; return bool(eng.say) and s.n >= eng.after
            def partial(s): return eng.say if eng.say and s.n >= 2 else ""
            def final(s): return eng.say if eng.say and s.n >= 2 else "[unk]"
        return S()
mic = [sys.executable, "-c", "import sys,time\nfor _ in range(400): sys.stdout.buffer.write(bytes(3200)); sys.stdout.flush(); time.sleep(0.01)"]
li = L.Listener(T / "listen", record_cmd=mic, quiet_s=1.0, max_s=3.0); li.engine = FakeEngine()
r = li.listen()
assert r["cmd"] == {"do": "avoid", "roads": ["major"], "ahead": True} and r["ended"] and r["text"].startswith("there is"), r
li.engine = FakeEngine(say=""); r = li.listen(); assert r["error"] == "nothing" and r["ms"] < 2500, r
li.engine = FakeEngine(ready=False); assert li.listen() == {"error": "no_model"} and li.state() == "missing"
li.downloading = True; assert li.listen() == {"error": "downloading"}; li.downloading = False
li.engine = FakeEngine(); li.busy = True; assert li.listen() == {"error": "busy"}; li.busy = False
li.engine = FakeEngine(say="what road is this", after=10 ** 6)                 # (still talking: stopped by the button)
threading.Timer(0.3, li.stop).start(); t0 = time.monotonic(); r = li.listen(); assert time.monotonic() - t0 < 1.5 and r["text"] == "what road is this", r
li2 = L.Listener(T / "l2", record_cmd=["/nonexistent/pw-cat", "--record"]); li2.engine = FakeEngine(); assert li2.listen() == {"error": "mic"}
class Boom(FakeEngine):
    def session(self): raise RuntimeError("model broken")
li2.engine = Boom(); assert li2.listen() == {"error": "engine"}
li3 = L.Listener(T / "l3", record_cmd=mic); li3.engine = FakeEngine(say=""); got = {}
real = L.subprocess.Popen
def spy(c, **k): got["cmd"] = c; return real(mic, **k)
L.subprocess.Popen = spy; li3.listen(target="alsa_input.usb-mic"); L.subprocess.Popen = real
assert got["cmd"][1:3] == ["--target", "alsa_input.usb-mic"], got
w = L.tone(); assert w[:4] == b"RIFF" and len(w) > 9000
print("2) listening: stops when the speaker stops, nothing heard in time, no model yet, busy, the button stops it, the picked microphone")

# 3) the speech model: downloaded once, unpacked into its folder; a bad zip changes nothing
def zip_of(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items(): z.writestr(n, d)
    return b.getvalue()
good = zip_of({f"{L.MODEL}/am/final.mdl": b"x", f"{L.MODEL}/conf/model.conf": b"y", f"{L.MODEL}/README": b"z"})
calls = []
assert L.download(T / "d", fetch=lambda u: calls.append(u) or good) and (L.model_dir(T / "d") / "am" / "final.mdl").exists()
assert calls == [L.MODEL_URL.format(name=L.MODEL)] and L.download(T / "d", fetch=lambda u: 1 / 0), "once"
assert not (T / "d" / "models" / ".download").exists()
for z in (zip_of({"../evil": b"x"}), zip_of({"other/am/x": b"x"})):
    try: L.download(T / "e", fetch=lambda u: z); raise AssertionError("bad zip accepted")
    except ValueError: pass
assert not L.model_dir(T / "e").exists() and not (T / "e" / "models" / ".download").exists() and not (T / "evil").exists()
v = L.VoskEngine(L.model_dir(T / "d")); assert v.ready() and not L.VoskEngine(T / "nope").ready()
print("3) speech model: fetched once into /var/lib/headunit/listen, unpacked whole or not at all")

# 4) roads to avoid -> Valhalla options; styles and cameras add theirs without undoing them
assert A.costing(["major"]) == {"use_highways": 0.0} and A.costing(["tolls", "unpaved", "ferries"]) == {"use_tolls": 0.0, "exclude_unpaved": True, "use_ferry": 0.0}
assert A.clean(["tolls", "x", "tolls", "major"]) == ["major", "tolls"] and A.clean(None) == []
ar = A.around_locations([[-95.4, 30.3, 370], [-95.4, 30.31], ["x", 1], [500, 1], None])
assert ar == [{"lon": -95.4, "lat": 30.3, "heading": 10, "heading_tolerance": 45}, {"lon": -95.4, "lat": 30.31}], ar
assert len(A.around_locations([[0, 0]] * 500)) == A.AROUND_MAX
req = {"locations": [], "costing_options": {"auto": {"use_highways": 0.0}}, "exclude_locations": [{"lon": 1, "lat": 2}]}
m = A.merge(req, {"use_highways": 0.6, "use_tolls": 0.5}, [{"lon": 3, "lat": 4}], alternates=2)
assert m["costing_options"]["auto"] == {"use_highways": 0.0, "use_tolls": 0.5} and m["alternates"] == 2
assert m["exclude_locations"] == [{"lon": 1, "lat": 2}, {"lon": 3, "lat": 4}] and A.merge({"locations": []}, None) == {"locations": [], "costing_options": {}}
import hu_cameras
class Cams:
    n = 0
    def on_route(self, shape, which, ends): self.n += 1; return ([(5.0, 6.0)] if self.n == 1 else []), []
    def status(self): return {"count": 1}
asked = []
def rf(r): asked.append(r); return {"summary": {"time": 100}}, [], None
hu_cameras.avoid(rf, {**req, "locations": [{"lon": 0, "lat": 0}, {"lon": 1, "lat": 1}]}, Cams(), "flock")
assert len(asked) == 2 and asked[1]["exclude_locations"][0] == {"lon": 1, "lat": 2} and len(asked[1]["exclude_locations"]) == 2
import hu_route_style as S, hu_route_scenic as SC
src = (ROOT / "bin/hu_route_style.py").read_text() + (ROOT / "bin/hu_route_scenic.py").read_text()
assert src.count("A.merge(") == 2 and '"costing_options": {"auto": costing' not in src
print("4) roads -> Valhalla options; Less stops, Scenic and the cameras add their own without undoing what was asked")

try:
    import osmium, valhalla, hu_valhalla_tar as V
    from valhalla import get_config, Actor
except ImportError:
    print("5-7) skipped (needs osmium + valhalla)"); print("listen: all tests passed"); sys.exit(0)

# 5) the test map: I-45 (freeway, 70 mph), US 190 (a primary road, 55 mph) and Back Rd (45 mph), A to B
M = T / "map"; M.mkdir(); pbf = M / "m.osm.pbf"
w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
ids = iter(range(1, 99999)); wid = iter(range(1, 999))
def node(lon, lat): i = next(ids); w.add_node(N(id=i, location=(lon, lat), tags={})); return i
SA, SB = node(-95.45, 30.30), node(-95.45, 30.40)
for lon, tags in ((-95.45, {"highway": "motorway", "name": "I-45", "maxspeed": "70 mph", "oneway": "no"}),
                  (-95.44, {"highway": "primary", "name": "US 190", "maxspeed": "55 mph"}),
                  (-95.432, {"highway": "tertiary", "name": "Back Rd", "maxspeed": "45 mph"})):
    mid = [node(lon, 30.30 + 0.1 * k / 20) for k in range(1, 20)]
    w.add_way(W(id=next(wid), nodes=[SA] + mid + [SB], tags=tags))
w.add_way(W(id=next(wid), nodes=[node(-95.45, 30.29), SA], tags={"highway": "residential", "name": "Start St"}))      # (the trip begins and
w.add_way(W(id=next(wid), nodes=[SB, node(-95.45, 30.41)], tags={"highway": "residential", "name": "End St"}))        #  ends off the three)
w.close()
tiles = M / "tiles"; tiles.mkdir()
cfg = get_config(tile_extract="", tile_dir=str(tiles), verbose=False); cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""
(M / "v.json").write_text(json.dumps(cfg))
subprocess.run([str(Path(valhalla.__file__).parent / "bin" / "valhalla_build_tiles"), "-c", str(M / "v.json"), str(pbf)], check=True, capture_output=True)
TAR = V.pack(tiles, M / "valhalla_tiles.tar") or M / "valhalla_tiles.tar"
actor = Actor(get_config(tile_extract=str(M / "valhalla_tiles.tar"), tile_dir="", verbose=False))
REQ = {"locations": [{"lon": -95.45, "lat": 30.292}, {"lon": -95.45, "lat": 30.408}], "costing": "auto"}
def on(shape):                                 # the roads a route drives on (the turn list merges straight-on ones)
    ta = json.loads(actor.trace_attributes(json.dumps({"shape": [{"lon": x, "lat": y} for x, y in shape], "costing": "auto", "shape_match": "walk_or_snap",
                                                       "filters": {"attributes": ["edge.names"], "action": "include"}})))
    return {n for e in ta["edges"] for n in (e.get("names") or [])} - {"Start St", "End St"}
names = lambda t: on(A.decode6(t["legs"][0]["shape"]))
fast = json.loads(actor.route(json.dumps(REQ)))["trip"]; assert names(fast) == {"I-45"}
hw = json.loads(actor.route(json.dumps({**REQ, "costing_options": {"auto": A.costing(["highways"])}})))["trip"]
assert names(hw) == {"US 190"}, names(hw)
assert A.major_share(actor, fast) > 0.8 and A.major_share(actor, hw) > 0.8   # (all but the two side streets)
t, info = A.plan_major(actor, {**REQ, "costing_options": {"auto": A.costing(["major"])}})
assert names(t) == {"Back Rd"} and info["major"] < 10 and info["candidates"] >= 2, (names(t), info)
A.MAX_EXTRA = 0.01; t2, _ = A.plan_major(actor, REQ); A.MAX_EXTRA = 0.6
assert names(t2) == {"US 190"}, "no way off the big roads within the limit: the least bad one in it"
print(f"5) test map: fastest I-45; highways avoided: US 190; major roads avoided: Back Rd (major {info['major']} %, "
      f"{info['candidates']} ways compared)")

# 6) through the bridge: roads, the stretch ahead, no way around it; say answers with directions off; /api/listen
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
data = T / "data"; (data / "routing").mkdir(parents=True); shutil.copy(M / "valhalla_tiles.tar", data / "routing" / "valhalla_tiles.tar")
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nTRAFFIC=0\n"
                          "LISTEN_MODEL_URL=http://127.0.0.1:9/none.zip\n")
for d in ("user", "usage", "run"): (T / d).mkdir(exist_ok=True)
(T / "user" / "settings.json").write_text(json.dumps({"voice": False, "traffic": False}))
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(data), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T),
       "XDG_RUNTIME_DIR": str(T / "run"), "PATH": f"{T / 'fakebin'}:{os.environ['PATH']}"}
(T / "fakebin").mkdir(); (T / "fakebin" / "pw-play").write_text("#!/bin/sh\ncat > /dev/null\n"); (T / "fakebin" / "pw-play").chmod(0o755)
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None,
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=120).read())
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "a"), stderr=subprocess.STDOUT)
st = lambda r: on(r["shape"])
try:
    for _ in range(80):
        try: call("/api/settings"); break
        except OSError: time.sleep(0.25)
    body = {"from": [-95.45, 30.292], "to": [-95.45, 30.408]}
    r = call("/api/route", body); assert "I-45" in st(r) and "avoidRoads" not in r
    r = call("/api/route", {**body, "roads": ["major"]}); assert st(r) & {"Back Rd"} and not st(r) & {"I-45", "US 190"}, st(r)
    assert r["avoidRoads"]["roads"] == ["major"] and r["avoidRoads"]["major"] < 10
    r = call("/api/route", {**body, "roads": ["highways", "bogus"]}); assert "US 190" in st(r) and r["avoidRoads"]["roads"] == ["highways"]
    ahead = [[-95.45, 30.33 + 0.005 * k, 0] for k in range(6)]
    r = call("/api/route", {**body, "around": ahead}); assert "I-45" not in st(r) and r["avoidRoads"]["around"] == 6 and not r["avoidRoads"]["around_failed"], st(r)
    r = call("/api/route", {**body, "roads": ["major"], "style": "manual"}); assert "I-45" not in st(r) and r["style"] == "manual", st(r)
    blocked = ahead + [[x, 30.35, 0] for x in (-95.44, -95.432)]
    r = call("/api/route", {**body, "around": blocked}); assert r["avoidRoads"]["around_failed"] and "I-45" in st(r), r.get("avoidRoads")
    assert call("/api/say", {"text": "hi", "key": "answer"}) == {"ok": False}, "directions off: prompts stay quiet"
    assert call("/api/say", {"text": "12 min to go", "key": "answer", "answer": True})["ok"], "an answer is said anyway"
    g = call("/api/listen"); assert g["on"] and g["state"] in ("missing", "downloading") and g["engine"] == "commands", g
    r = call("/api/listen", {}); assert r["error"] in ("no_model", "downloading"), r
    assert call("/api/listen/stop", {}) == {"ok": True}
    time.sleep(0.5)
    logs = "".join(p.read_text() for p in (T / "usage").glob("*.jsonl"))
    assert '"roads": ["major"]' in logs and '"around_failed": true' in logs, logs[-1500:]
finally:
    b.terminate(); b.wait(5)
print("6) bridge: roads and the stretch ahead in /api/route (no way around: the route as it is, said so); answers spoken "
      "with directions off; /api/listen says the model is still to come")

# 7) the map: the command carried out (nav.js voice commands, in node with stand-ins)
nav = (ROOT / "apps/nav/nav.js").read_text(); html = (ROOT / "apps/nav/index.html").read_text()
assert "const KEEP_CHOICE = ['reroute', 'resume', 'first_fix', 'voice', 'undo'];" in nav and "around: keep ? aroundNow(keep) : null" in nav
assert "roads: keep ? keep.roads || [] : []" in nav and "roads: keep?.roads || []" in nav, "routeTo and the traffic check keep them"
assert 'id="micBtn"' in html and 'id="undoBar"' in html and "$('micBtn').onclick = micTap" in nav
if shutil.which("node"):
    sec = nav[nav.index("// ------------------------------------------------------------------ voice commands"):nav.index("// --------------------------------------------------------------- end of voice commands")]
    js = sec + r"""
const STYLES = ['fastest', 'manual', 'scenic'], STYLE_NAME = { fastest: 'S.f', manual: 'S.m', scenic: 'S.s' }, TRAIL_S = 20;
let now = 1e9; Date.now = () => now;
const els = {}; const $ = (id) => (els[id] = els[id] || { classList: { add() {}, remove() {}, toggle() {} }, textContent: '' });
const t = (k, v) => k + (v ? JSON.stringify(v) : ''); const toasts = [], said = [], logs = [], routed = [];
const toast = (m) => toasts.push(m); const logEvent = (e, f) => logs.push([e, f]); const langTag = () => 'en-US';
const fmtTime = (s) => Math.round(s / 60) + ' min', sayDist = (m) => Math.round(m) + ' meters', spoken = (m) => m.verbal;
const savedStyle = () => 'fastest', camsOn = () => false, paintStyle = () => {}, saveSettings = async (s) => null;
let next = null;   // the route routeTo makes
const shape = Array.from({ length: 101 }, (_, i) => [-95.45, 30.30 + i * 0.001]);
const cum = shape.map((_, i) => i * 111.195);
function routePointAt(a) { const i = Math.min(99, Math.floor(a / 111.195)); return { p: shape[i], bearing: 0 }; }
const api = async (u, o) => { if (u === '/api/say') said.push(o.json); if (u === '/api/match') return { ok: true, road: 'I-45' }; return {}; };
const routeTo = async (dest, why) => { routed.push([why, JSON.parse(JSON.stringify(state.routeChoice))]); if (!next) return false; state.route = { ...next, cum, shape }; return true; };
const endRoute = () => { state.route = null; };
const route0 = { style: 'fastest', summary: { time: 600 }, maneuvers: [{ begin: 0, streets: ['I-45'], verbal: 'Head north' }, { begin: 50, streets: ['Elm'], verbal: 'Turn right onto Elm' }], cum, shape };
const state = { route: route0, dest: { lnglat: [-95.45, 30.4] }, routeChoice: null, settings: { language: 'en' }, along: 1000, speed: 20, etaBase: 540, etaAdj: null, trail: [[0, 0, now / 1000], [0, 0, now / 1000], [0, 0, now / 1000], [0, 0, now / 1000]] };
(async () => {
  const out = {};
  next = { ...route0, summary: { time: 780 }, avoidRoads: { roads: ['major'], around: 15 } };
  await voiceDo({ do: 'avoid', roads: ['major'], ahead: true });
  out.avoid = { routed: routed[0], said: said[0].text, answerFlag: said[0].answer, undo: els.undoText.textContent };
  next = { ...route0, summary: { time: 700 } }; now += 5000;
  await voiceDo({ do: 'allow', roads: [] }); out.allow = routed[1][1];
  next = null; await voiceDo({ do: 'avoid', roads: ['tolls'], ahead: false }); out.failed = { said: said[said.length - 1].text, kept: state.routeChoice };
  next = { ...route0 }; await voiceDo({ do: 'undo' }); out.undo = { routed: routed[routed.length - 1], said: said[said.length - 1].text };
  await voiceDo({ do: 'undo' }); out.undo2 = said[said.length - 1].text;
  out.eta = await voiceAnswer('eta'); out.left = await voiceAnswer('left_dist'); out.road = await voiceAnswer('road');
  out.next = await voiceAnswer('next_turn');
  await voiceDo(null); out.sorry = said[said.length - 1].text;
  await voiceDo({ do: 'cancel' }); out.cancel = [state.route, said[said.length - 1].text];
  await voiceDo({ do: 'avoid', roads: ['major'], ahead: true }); out.noroute = said[said.length - 1].text;
  out.logs = logs.map(l => l[0]);
  console.log(JSON.stringify(out));
})();
"""
    o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    a = o["avoid"]
    assert a["routed"][0] == "voice" and a["routed"][1]["roads"] == ["major"] and len(a["routed"][1]["around"]["pts"]) == 16, a          # (1.3 km to 4.3 km ahead, every 200 m)
    assert a["routed"][1]["around"]["pts"][0][1] > 30.30 + 0.001 * 9, "starts a little ahead of the car"
    assert a["said"] == 'nav.vc_avoid_major, nav.vc_around, nav.vc_longer{"min":4}' and a["answerFlag"] and a["undo"] == a["said"], a
    assert o["allow"]["roads"] == [] and o["allow"]["around"] is None
    assert o["failed"]["said"] == "nav.vc_failed" and o["failed"]["kept"]["roads"] == [], o["failed"]
    assert o["undo"]["routed"][0] == "undo" and o["undo"]["said"] == "nav.vc_undone" and o["undo2"] == "nav.vc_nothing_undo", o
    assert o["eta"].startswith('nav.vc_eta{"time":"9 min"') and o["left"].startswith("nav.vc_left") and o["road"] == 'nav.vc_road{"road":"I-45"}', o
    assert o["next"].startswith('nav.in_dist{') and "Turn right onto Elm" in o["next"] and o["sorry"] == "nav.vc_sorry"
    assert o["cancel"] == [None, "nav.vc_ended"] and o["noroute"] == "nav.vc_no_route"
    assert "voice_route" in o["logs"] and "voice_do" in o["logs"]
print("7) the map: traffic ahead + major roads rerouted with the cost said and Undo; allow, a route that can't be made, undo, the questions")
print("listen: all tests passed")
