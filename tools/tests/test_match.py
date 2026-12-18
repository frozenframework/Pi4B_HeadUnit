"""Rerouting next to a highway's frontage road (bin/hu_match.py, apps/nav/nav.js rerouteCheck): a GPS fix that
jumps 50 m onto the frontage road is put back on the main lanes by map matching the last fixes (no reroute,
or a new route starting on the main lanes, not the frontage road); a real exit onto the frontage road is
matched there. Reroutes close together wait longer each time. The real Valhalla on a test stretch of I-45."""
import json, re, shutil, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_match as M
nav = (ROOT / "apps/nav/nav.js").read_text(); br = (ROOT / "bin/hu-bridge.py").read_text()
chk = nav[nav.index("async function rerouteCheck"):nav.index("function guide() {")]
assert "api('/api/match'" in chk and "dm < L.drift" in chk and "routeTo(state.dest, 'reroute', m?.ok ? { from: m.pos, heading: m.heading } : null)" in chk
assert "Date.now() - state.saidReroute > 60000" in chk and 'add_post("/api/match", match)' in br and "heading_tolerance" in br
assert "state.trail.push(" in nav and "lat" not in br[br.index("def do_match"):br.index("async def route_options")].split("usage(")[1].split(")")[0]
assert M.request([[0, 0, 1, 40]] * 5)["trace_options"]["search_radius"] <= 100, "Valhalla's limit (else: out of bounds)"
print("1) before a reroute the map asks which road the car is on; the match is logged without positions")
if shutil.which("node"):
    gap = re.search(r"(function rerouteGap\(\) \{.*?\n\})", nav, re.S).group(1)
    js = "const state = { reroutes: [] };" + gap + """
    const out = []; for (let i = 0; i < 5; i++) { out.push(rerouteGap() / 1000); state.reroutes.push(Date.now()); }
    state.reroutes = [Date.now() - 200000]; out.push(rerouteGap() / 1000); console.log(JSON.stringify(out));"""
    o = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert o == [8, 20, 40, 60, 60, 8], o
    print("2) reroutes close together: 8 s, 20 s, 40 s, then 60 s apart; back to 8 s after two quiet minutes")
try:
    import osmium, valhalla, hu_valhalla_tar as V
    from valhalla import get_config, Actor
except ImportError:
    print("3) skipped (needs osmium + valhalla)"); print("match: all tests passed"); sys.exit(0)
T = Path(tempfile.mkdtemp()); pbf = T / "m.osm.pbf"
w = osmium.SimpleWriter(str(pbf)); N = osmium.osm.mutable.Node; W = osmium.osm.mutable.Way
ids = iter(range(1, 100000)); wids = iter(range(1, 100000))
def node(lon, lat): i = next(ids); w.add_node(N(id=i, location=(lon, lat), tags={})); return i
def way(nodes, tags): w.add_way(W(id=next(wids), nodes=nodes, tags=tags))
X, y0, y1, dx, K = -95.45, 30.30, 30.40, 0.0005, 50       # 11 km of highway; lanes ~50 m apart
cols = {"nb": X, "sb": X - dx * 1.2, "nbf": X + dx, "sbf": X - dx * 2.2}
P = {c: [node(x, y0 + (y1 - y0) * k / K) for k in range(K + 1)] for c, x in cols.items()}
way(P["nb"], {"highway": "motorway", "oneway": "yes", "name": "I-45 N", "maxspeed": "70 mph"})
way(P["sb"][::-1], {"highway": "motorway", "oneway": "yes", "name": "I-45 S"})
way(P["nbf"], {"highway": "primary", "oneway": "yes", "name": "I-45 N Frontage"})
way(P["sbf"][::-1], {"highway": "primary", "oneway": "yes", "name": "I-45 S Frontage"})
for k in (5, 20, 35):
    way([P["nb"][k], P["nbf"][k + 1]], {"highway": "motorway_link", "oneway": "yes"})
    way([P["nbf"][k + 3], P["nb"][k + 4]], {"highway": "motorway_link", "oneway": "yes"})
    way([P["sbf"][k + 2], P["nbf"][k + 2]], {"highway": "secondary", "name": f"Cross {k}"})
    way([P["nbf"][k + 2], P["sbf"][k + 2]], {"highway": "secondary", "name": f"Cross {k}"})
w.close()
tiles = T / "tiles"; tiles.mkdir()
cfg = get_config(tile_extract="", tile_dir=str(tiles), verbose=False); cfg["mjolnir"]["timezone"] = ""; cfg["mjolnir"]["admin"] = ""
(T / "v.json").write_text(json.dumps(cfg))
subprocess.run([str(Path(valhalla.__file__).parent / "bin" / "valhalla_build_tiles"), "-c", str(T / "v.json"), str(pbf)], check=True, capture_output=True)
V.pack(tiles, T / "valhalla_tiles.tar")
actor = Actor(get_config(tile_extract=str(T / "valhalla_tiles.tar"), tile_dir="", verbose=False))
lat = lambda k: y0 + (y1 - y0) * k / K
drift = [[X + (dx if i >= 17 else 0) + 0.00002 * (-1) ** i, lat(10 + i * 0.13), 1000 + i, 12] for i in range(20)]
m = M.match(actor, drift)
assert m["ok"] and m["road"] == "I-45 N" and m["limit"] == 113 and abs(m["pos"][0] - X) < 0.0001 and m["off_m"] > 35 and min(m["heading"], 360 - m["heading"]) < 5, m
dest = {"lon": X, "lat": y1 - 0.001}
first = lambda loc: json.loads(actor.route(json.dumps({"locations": [loc, dest], "costing": "auto"})))["trip"]["legs"][0]["maneuvers"][0].get("street_names")
naive = first({"lon": drift[-1][0], "lat": drift[-1][1], "heading": 0, "heading_tolerance": 45})
fixed = first({"lon": m["pos"][0], "lat": m["pos"][1], "heading": m["heading"], "heading_tolerance": 30})
assert naive == ["I-45 N Frontage"] and fixed == ["I-45 N"], (naive, fixed)
print("3) a fix 50 m over on the frontage road: matched back to I-45 N (the old way started the new route on the frontage road)")
exit_ = [[X + dx * min(1, max(0, 17 + i * 0.25 - 20)), lat(17 + i * 0.25), 2000 + i, 10] for i in range(20)]
m = M.match(actor, exit_); assert m["ok"] and m["road"] == "I-45 N Frontage" and m["off_m"] < 10 and m["limit"] is None, m
assert M.match(actor, drift[:3]) == {"ok": False, "why": "few_points"} and M.match(actor, [[X, lat(10), 1, 5]] * 6)["why"] == "not_moving"
print("4) a real exit is matched to the frontage road; too few / standing-still fixes aren't matched")
field = [[X + 0.004 * i / 19, lat(10 + i * 0.13), 3000 + i, 15] for i in range(20)]        # drifting 400 m into the field at highway speed
m = M.match(actor, field); assert m["ok"] is False and m["why"] == "no_path" and m["road_m"] > 300, m
print("5) drifting across the field next to the highway: no drivable path fits (the GPS is off), and how far the nearest road is")
print("match: all tests passed")
