"""Settings > Sound > Bluetooth headphones & speakers: find them (not phones), pair + trust + connect (and
wait for its sound output), several at once, disconnect / forget, reconnect the saved ones by itself (also
one saved by 1.2.52 as btSpeaker), errors in words. Where the sound goes is test_audio_route.py. BlueZ, bluetoothctl and PipeWire are stand-ins (tools/tests/fake_bt.py)."""
import json, os, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_btspeaker as B
T = Path(tempfile.mkdtemp())
FAKE = T / "fakebin"; FAKE.mkdir()
for n in ("busctl", "bluetoothctl", "pw-dump", "wpctl"):
    (FAKE / n).symlink_to(ROOT / "tools/tests/fake_bt.py")
os.chmod(ROOT / "tools/tests/fake_bt.py", 0o755)
SPK, PHONE, OLD = "AA:BB:CC:00:11:22", "11:22:33:44:55:66", "DE:AD:BE:EF:00:01"
def fresh(**over):
    st = {"devices": [
        {"address": SPK, "name": "JBL Flip 6", "uuids": [B.A2DP_SINK], "icon": "audio-card", "rssi": -60, "hidden": True, "temp": True},   # (BlueZ drops it after the scan)
        {"address": "12:34:56:78:9A:BC", "name": "Galaxy Buds", "appearance": 0x0941, "rssi": -70, "hidden": True, "temp": True},   # (BLE earbuds: by appearance)
        {"address": "33:33:33:33:33:33", "name": "Living room TV", "icon": "video-display", "rssi": -75, "hidden": True},
        {"address": PHONE, "name": "Phone", "paired": True, "connected": True, "icon": "phone", "uuids": ["0000111f-0000-1000-8000-00805f9b34fb"]},
        {"address": OLD, "name": "Old speaker", "paired": True, "trusted": True, "icon": "audio-speakers"},
        {"address": "77:66:55:44:33:21", "name": "Someone's earbuds case", "mfr": True, "rssi": -85, "hidden": True}],   # (breaks busctl after a scan)
        "sinks": [{"id": 50, "name": "alsa_output.usb-BEHRINGER_UCA202", "priority": 1009}, {"id": 51, "name": "alsa_output.hdmi", "priority": 600}],
        "default": 50, **over}
    (T / "st.json").write_text(json.dumps(st)); return st
def state(): return json.loads((T / "st.json").read_text())
def bt_sink(mac): return next((x["id"] for x in state()["sinks"] if x.get("bt") == mac), None)
os.environ["FAKE_BT_SCAN_MAX"] = "3"; os.environ["FAKE_BT_STATE"] = str(T / "st.json"); os.environ["PATH"] = f"{FAKE}:{os.environ['PATH']}"

# 1) the module
fresh()
sp = B.Speakers(sleep=lambda s: time.sleep(min(s, 0.3)))
assert [d["name"] for d in sp.speakers()] == ["Old speaker"], "before a scan: only the paired speaker; never the phone"
found = [d["name"] for d in sp.find(3)]
assert found == ["Old speaker", "JBL Flip 6", "Galaxy Buds"], ("after a scan: the new ones too (strongest first), not the TV", found, sp.seen)
assert not any(d["rssi"] for d in sp.devices(fresh=True) if d["name"] == "JBL Flip 6"); time.sleep(0.7)
assert "JBL Flip 6" not in [d["name"] for d in sp.devices(fresh=True)], \
    "like BlueZ: the signal is gone when the scan ends, and the unpaired one soon after"
assert [d["name"] for d in sp.speakers()] == ["Old speaker", "JBL Flip 6", "Galaxy Buds"], "still listed from the scan"
assert "Living room TV" in [d["name"] for d in sp.speakers(everything=True)], "Show every device found"
steps = []
assert sp.connect(SPK, progress=steps.append) == "JBL Flip 6" and steps == ["looking", "pairing", "connecting", "sound"], steps
s = state(); d = next(x for x in s["devices"] if x["address"] == SPK)
assert d["paired"] and d["trusted"] and d["connected"] and bt_sink(SPK), s
assert any(c[0] == "busctl" and "ConnectProfile" in c and B.A2DP_SINK in c for c in s["calls"]), "connects its audio profile"
sp.disconnect(SPK); s = state()
assert not next(x for x in s["devices"] if x["address"] == SPK)["connected"] and not bt_sink(SPK)
sp.forget(OLD); assert OLD not in [x["address"] for x in state()["devices"]]
st = fresh(); next(x for x in st["devices"] if x["address"] == OLD)["fail"] = "ConnectProfile"; (T / "st.json").write_text(json.dumps(st))
try: sp.connect(OLD); raise AssertionError("should fail")
except RuntimeError as e: assert B.friendly(e) == "answer", e
assert B.friendly("org.bluez.Error.AuthenticationFailed") == "pair" and B.friendly("Access denied: AccessDenied") == "permission"
assert B.is_audio({"Class": 0x240414}) and not B.is_audio({"Class": 0x5a020c})       # a speaker's class yes, a phone's no
# a device nearby that advertises manufacturer data: busctl --json can't answer (the Miata, 1.2.54) -> still works
st = fresh(); st["devices"].append({"address": "77:66:55:44:33:22", "name": "Someone's watch", "icon": "", "mfr": True, "rssi": -80, "hidden": True})
(T / "st.json").write_text(json.dumps(st))
sp2 = B.Speakers(sleep=lambda s: time.sleep(min(s, 0.3)), jeepney=False)
found = [d["name"] for d in sp2.find(3)]
assert found == ["Old speaker", "JBL Flip 6", "Galaxy Buds"], ("after the scan busctl fails: bluetoothctl's answer is used", found, sp2.seen)
assert sp2.adapter() == ("/org/bluez/hci0", True)
assert any(c[:2] == ["busctl", "--json=short"] for c in state()["calls"]) and any(c[:2] == ["bluetoothctl", "info"] for c in state()["calls"])
d = next(x for x in sp2.speakers() if x["name"] == "JBL Flip 6"); assert d["audio"] and d["rssi"] == -60 and not d["paired"], d
print("1) finds speakers (not phones), pairs + trusts + connects the audio profile and waits for its sound output; disconnect / forget")

# 2) through the bridge: Settings' calls, the saved speaker, reconnecting by itself
fresh()
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nDIAG_AUTO=0\nROUTING_WARM_DELAY=9999\nBT_SCAN_S=3\nBT_START_WAIT=0\nBT_RETRY_S=1\nAUDIO_ROUTE=0\nAUDIO_EVERY=0.5\n")
for x in ("user", "usage", "run", "data"): (T / x).mkdir(exist_ok=True)
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "pst.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=20).read())
def until(cond, what, n=80):
    for _ in range(n):
        r = call("/api/bt-speaker")
        if cond(r): return r
        time.sleep(0.25)
    raise AssertionError(f"{what}: {r}\n" + (T / "b.log").read_text()[-1500:])
try:
    for _ in range(80):
        try: r = call("/api/bt-speaker"); break
        except OSError: time.sleep(0.25)
    assert r["available"] and r["saved"] == [] and [d["name"] for d in r["devices"]] == ["Old speaker"] and not r["playing"] and r["driver"] == "car", r
    try: call("/api/bt-speaker", {"op": "connect", "address": "nonsense"}); raise AssertionError("bad address accepted")
    except urllib.error.HTTPError as e: assert e.code == 400
    call("/api/bt-speaker", {"op": "find"})
    r = until(lambda r: not r["busy"] and r["searched"], "find")
    assert [d["name"] for d in r["devices"]] == ["Old speaker", "JBL Flip 6", "Galaxy Buds"] and r["devices"][1]["new"] and r["yours"] == [], r
    assert "Living room TV" in [d["name"] for d in call("/api/bt-speaker?all=1")["devices"]]
    time.sleep(0.7)                                                              # (BlueZ lets go of the unpaired ones; still listed)
    assert "JBL Flip 6" in [d["name"] for d in call("/api/bt-speaker")["devices"]]
    call("/api/bt-speaker", {"op": "connect", "address": SPK})
    r = until(lambda r: not r["busy"] and r["playing"], "connect")
    assert r["playing"] == ["JBL Flip 6"] and r["saved"] == [{"address": SPK, "name": "JBL Flip 6"}], r
    assert r["yours"] == [{"address": SPK, "name": "JBL Flip 6", "connected": True, "paired": True}], r
    call("/api/bt-speaker", {"op": "connect", "address": OLD})                  # a second one: both play
    r = until(lambda r: not r["busy"] and len(r["playing"]) == 2, "second")
    assert sorted(r["playing"]) == ["JBL Flip 6", "Old speaker"] and len(r["saved"]) == 2, r
    assert call("/api/settings", {"btDriver": OLD})["btDriver"] == OLD and call("/api/bt-speaker")["driver"] == OLD
    call("/api/bt-speaker", {"op": "forget", "address": OLD})
    r = until(lambda r: not r["busy"] and len(r["saved"]) == 1, "forget the driver's")
    assert r["driver"] == "car", "forgetting the driver's headphones: directions back to the car"
    assert [d["address"] for d in call("/api/settings")["btSpeakers"]] == [SPK]
    call("/api/bt-speaker", {"op": "disconnect", "address": SPK})
    r = until(lambda r: not r["busy"] and not r["playing"], "disconnect"); time.sleep(2.5)
    r = call("/api/bt-speaker")
    assert not r["playing"] and r["yours"][0]["connected"] is False, "after Disconnect it stays off (no reconnect), still in Your devices"
    # the head unit restarts with the speaker saved: it reconnects by itself, and the sound goes to it
    b.terminate(); b.wait(5)
    st = json.loads((T / "user/settings.json").read_text()); st.pop("btSpeakers"); st["btSpeaker"] = {"address": SPK, "name": "JBL Flip 6"}
    (T / "user/settings.json").write_text(json.dumps(st))                       # (saved the 1.2.52 way)
    b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b2.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(80):
        try: call("/api/bt-speaker"); break
        except OSError: time.sleep(0.25)
    r = until(lambda r: r["playing"] == ["JBL Flip 6"], "reconnect by itself")
    # it fails: said in words
    st = state(); st["devices"].append({"address": OLD, "name": "Old speaker", "icon": "audio-speakers", "rssi": -50}); st["devices"][-1]["fail"] = "Pair"; st["devices"][-1]["error"] = "org.bluez.Error.AuthenticationFailed"; (T / "st.json").write_text(json.dumps(st))
    call("/api/bt-speaker", {"op": "connect", "address": OLD})
    r = until(lambda r: not r["busy"] and r["error"], "pair failure")
    assert r["error"] == "pair" and r["name"] == "Old speaker", r
    call("/api/bt-speaker", {"op": "forget", "address": SPK})
    r = until(lambda r: not r["busy"] and r["saved"] == [], "forget")
finally:
    b.terminate(); b.wait(5)
print("2) bridge: find, connect two at once, the driver's pick, Disconnect stays off, reconnects by itself after a restart (1.2.52's saved one too), errors, forget")

html = (ROOT / "apps/theme/index.html").read_text(); js = (ROOT / "apps/theme/theme.js").read_text()
nav_html = (ROOT / "apps/nav/index.html").read_text(); nav = (ROOT / "apps/nav/nav.js").read_text()
assert 'id="btRail"' in nav_html and 'id="btQuick"' in nav_html and "openBtQuick" in nav and "btDriver: b.dataset.dir" in nav and "'&page=sound'" in nav
assert 'id="btYours"' in html and 'id="btAll"' in html
assert 'data-page="sound"' in html and 'id="btFind"' in html and 'id="btSpeakerAuto"' in html and "'btSpeakerAuto'" in js and "/api/bt-speaker" in js
print("3) Settings > Sound: Bluetooth speaker, Find speakers, the list with Connect / Disconnect / Forget, Reconnect by itself")
print("bt speaker: all tests passed")
