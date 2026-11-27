"""Settings > Sound > Bluetooth speaker: find speakers (not phones), pair + trust + connect + make it the
sound output, disconnect / forget back to the car's output, reconnect the saved one by itself, errors in
words. BlueZ, bluetoothctl and PipeWire are stand-ins (tools/tests/fake_bt.py)."""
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
        {"address": SPK, "name": "JBL Flip 6", "uuids": [B.A2DP_SINK], "icon": "audio-card", "rssi": -60, "hidden": True},
        {"address": PHONE, "name": "Phone", "paired": True, "connected": True, "icon": "phone", "uuids": ["0000111f-0000-1000-8000-00805f9b34fb"]},
        {"address": OLD, "name": "Old speaker", "paired": True, "trusted": True, "icon": "audio-speakers"}],
        "sinks": [{"id": 50, "name": "alsa_output.usb-BEHRINGER_UCA202", "priority": 1009}, {"id": 51, "name": "alsa_output.hdmi", "priority": 600}],
        "default": 50, **over}
    (T / "st.json").write_text(json.dumps(st)); return st
def state(): return json.loads((T / "st.json").read_text())
def bt_sink(mac): return next((x["id"] for x in state()["sinks"] if x.get("bt") == mac), None)
os.environ["FAKE_BT_STATE"] = str(T / "st.json"); os.environ["PATH"] = f"{FAKE}:{os.environ['PATH']}"

# 1) the module
fresh()
sp = B.Speakers(sleep=lambda s: None)
assert [d["name"] for d in sp.speakers()] == ["Old speaker"], "before a scan: only the paired speaker; never the phone"
assert [d["name"] for d in sp.find(1)] == ["Old speaker", "JBL Flip 6"], "after a scan: the new one too"
steps = []
assert sp.connect(SPK, progress=steps.append) == "JBL Flip 6" and steps == ["pairing", "connecting", "sound"], steps
s = state(); d = next(x for x in s["devices"] if x["address"] == SPK)
assert d["paired"] and d["trusted"] and d["connected"] and s["default"] == bt_sink(SPK), s
assert any(c[0] == "busctl" and "ConnectProfile" in c and B.A2DP_SINK in c for c in s["calls"]), "connects its audio profile"
assert sp.default_is(SPK)
sp.disconnect(SPK); s = state()
assert s["default"] == 50 and not next(x for x in s["devices"] if x["address"] == SPK)["connected"], "back to the car's output (the UCA202)"
sp.forget(OLD); assert OLD not in [x["address"] for x in state()["devices"]]
fresh(); st = fresh(); st["devices"][2]["fail"] = "ConnectProfile"; (T / "st.json").write_text(json.dumps(st))
try: sp.connect(OLD); raise AssertionError("should fail")
except RuntimeError as e: assert B.friendly(e) == "answer", e
assert B.friendly("org.bluez.Error.AuthenticationFailed") == "pair" and B.friendly("Access denied: AccessDenied") == "permission"
assert B.is_audio({"Class": 0x240414}) and not B.is_audio({"Class": 0x5a020c})       # a speaker's class yes, a phone's no
print("1) finds speakers (not phones), pairs + trusts + connects the audio profile, sound follows; disconnect / forget: back to the car")

# 2) through the bridge: Settings' calls, the saved speaker, reconnecting by itself
fresh()
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nDIAG_AUTO=0\nROUTING_WARM_DELAY=9999\nBT_SCAN_S=1\nBT_START_WAIT=0\nBT_RETRY_S=1\n")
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
    assert r["available"] and r["saved"] is None and [d["name"] for d in r["devices"]] == ["Old speaker"] and not r["playing"], r
    try: call("/api/bt-speaker", {"op": "connect", "address": "nonsense"}); raise AssertionError("bad address accepted")
    except urllib.error.HTTPError as e: assert e.code == 400
    call("/api/bt-speaker", {"op": "find"})
    r = until(lambda r: not r["busy"] and r["searched"], "find")
    assert [d["name"] for d in r["devices"]] == ["Old speaker", "JBL Flip 6"] and r["devices"][1]["new"], r
    call("/api/bt-speaker", {"op": "connect", "address": SPK})
    r = until(lambda r: not r["busy"] and r["playing"], "connect")
    assert r["playing"] == "JBL Flip 6" and r["saved"] == {"address": SPK, "name": "JBL Flip 6"} and state()["default"] == bt_sink(SPK), r
    assert call("/api/settings")["btSpeaker"]["address"] == SPK
    call("/api/bt-speaker", {"op": "disconnect", "address": SPK})
    r = until(lambda r: not r["busy"] and not r["playing"], "disconnect"); time.sleep(2.5)
    assert state()["default"] == 50 and not call("/api/bt-speaker")["playing"], "after Disconnect it stays off (no reconnect)"
    # the head unit restarts with the speaker saved: it reconnects by itself, and the sound goes to it
    b.terminate(); b.wait(5)
    b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b2.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(80):
        try: call("/api/bt-speaker"); break
        except OSError: time.sleep(0.25)
    r = until(lambda r: r["playing"] == "JBL Flip 6", "reconnect by itself")
    assert state()["default"] == bt_sink(SPK), state()
    # it fails: said in words
    st = state(); st["devices"][2]["fail"] = "Pair"; st["devices"][2]["paired"] = False; st["devices"][2]["error"] = "org.bluez.Error.AuthenticationFailed"; (T / "st.json").write_text(json.dumps(st))
    call("/api/bt-speaker", {"op": "connect", "address": OLD})
    r = until(lambda r: not r["busy"] and r["error"], "pair failure")
    assert r["error"] == "pair" and r["name"] == "Old speaker", r
    call("/api/bt-speaker", {"op": "forget", "address": SPK})
    r = until(lambda r: not r["busy"] and r["saved"] is None, "forget")
finally:
    b.terminate(); b.wait(5)
print("2) bridge: find, connect (saved, sound follows), Disconnect stays off, reconnects by itself after a restart, errors, forget")

html = (ROOT / "apps/theme/index.html").read_text(); js = (ROOT / "apps/theme/theme.js").read_text()
assert 'data-page="sound"' in html and 'id="btFind"' in html and 'id="btSpeakerAuto"' in html and "'btSpeakerAuto'" in js and "/api/bt-speaker" in js
print("3) Settings > Sound: Bluetooth speaker, Find speakers, the list with Connect / Disconnect / Forget, Reconnect by itself")
print("bt speaker: all tests passed")
