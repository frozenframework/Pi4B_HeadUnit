"""Contacts on the offline map without house numbers (most of the US search data has none): a contact's
address goes on their street, in their town / ZIP (not a same-named street elsewhere); when house numbers
are added later (maps/add-addresses.py on the Mac, then push-maps.py), the saved contacts are placed again
at their houses without waiting for the phone to share them again. Nothing leaves the head unit."""
import importlib.util, json, os, shutil, sqlite3, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_contacts, hu_addr
import osmium
T = Path(tempfile.mkdtemp())
spec = importlib.util.spec_from_file_location("br", ROOT / "maps/build-routing.py"); br = importlib.util.module_from_spec(spec); spec.loader.exec_module(br)

def build(name, addresses):
    pbf = T / f"{name}.osm.pbf"; w = osmium.SimpleWriter(str(pbf)); Nd = osmium.osm.mutable.Node; Wy = osmium.osm.mutable.Way
    nid = [1]
    def node(lon, lat, **tags): w.add_node(Nd(id=nid[0], location=(lon, lat), tags=tags)); nid[0] += 1; return nid[0] - 1
    node(-95.4560, 30.3119, place="city", name="Conroe")
    node(-97.7431, 30.2672, place="city", name="Austin")
    road = lambda wid, name, pts: w.add_way(Wy(id=wid, nodes=[node(*p) for p in pts], tags={"highway": "residential", "name": name}))
    road(1, "Brandon Road", [(-95.470, 30.330), (-95.468, 30.334)])                 # in Conroe
    road(2, "Brandon Road", [(-97.740, 30.270), (-97.738, 30.274)])                 # same name, Austin
    road(3, "Lonely Lane", [(-97.700, 30.300), (-97.698, 30.302)])                  # only in Austin
    if addresses:
        node(-95.4695, 30.3315, **{"addr:housenumber": "1200", "addr:street": "Brandon Road", "addr:city": "Conroe", "addr:postcode": "77301"})
    w.close()
    out = T / name; out.mkdir(); work = T / f"w{name}"; work.mkdir()
    br.build_search([pbf], out, addresses=addresses, work=work)
    return out / "search.sqlite"

plain, numbered = build("plain", False), build("numbered", True)
con = sqlite3.connect(plain)
assert not hu_addr.has_addresses(con) or not con.execute("SELECT count(*) FROM addr").fetchone()[0], "like the US data: no house numbers"; con.close()
db = T / "data/search.sqlite"; db.parent.mkdir(); shutil.copy(plain, db)
con = sqlite3.connect(db); con.executescript("DROP TABLE IF EXISTS addr; DROP TABLE IF EXISTS street_pts;"); con.commit(); con.close()   # (the US data: no address tables at all)

ct = hu_contacts.Contacts(T / "contacts", db, lookup=hu_addr.lookup)
book = [{"name": "Pat Example", "addresses": [{"label": "home", "street": "1200 Brandon Rd", "city": "Conroe", "state": "TX", "zip": "77301", "country": ""}]},
        {"name": "Sam Ortiz", "addresses": [{"label": "home", "street": "55 Lonely Ln", "city": "Conroe", "state": "TX", "zip": "", "country": ""}]}]
for c in book:
    for a in c["addresses"]: a["text"] = hu_contacts.address_text(a)
ct._save({"address": "AA:BB:CC:00:11:22", "phone": "Phone", "updated": time.time(), "count": 2, "contacts": book, "search_db": 0, "places": {}})
assert ct.relocate() == 1
d = ct.saved()[0]; pat, sam = d["contacts"][0]["addresses"][0], d["contacts"][1]["addresses"][0]
assert pat["found"] == "street_only" and hu_addr._dist((pat["lon"], pat["lat"]), (-95.469, 30.332)) < 1500, pat
assert "lon" not in sam, ("a Lonely Lane in Austin isn't Sam's in Conroe", sam)
assert ct.relocate() == 0, "the same search data: nothing to do"
st = ct.status()[0]; assert st["on_map"] == 1 and st["addresses"] == 2, st
print("1) no house numbers: Pat goes on Brandon Rd in Conroe (not Austin's); Sam's street isn't in their town: not placed")

time.sleep(1.1); shutil.copy(numbered, db); os.utime(db)                         # (house numbers pushed from the Mac)
assert ct.relocate() == 1
pat = ct.saved()[0]["contacts"][0]["addresses"][0]
assert pat["found"] == "address" and abs(pat["lat"] - 30.3315) < 1e-6, pat
assert ct.search("pat")[0]["lat"] == pat["lat"]
print("2) house numbers added: placed again at the house, by itself (no new phone sync), and found in search")

bridge = (ROOT / "bin/hu-bridge.py").read_text()
assert "contacts.relocate" in bridge and "zips=lambda: ZIPS.zips" in bridge and 'd.get("placed")' in bridge
print("3) the bridge places them again when the search data changes, and starred contacts in Places follow")
print("contact streets: all tests passed")
