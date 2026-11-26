"""Touch on a turned screen: labwc turns the picture but not touch, so the screen setup gives touch the
matching calibration (bin/hu_touch.py); Settings > Developer > Touch test finds what's still wrong from
five taps and works out the fix; the bridge keeps it and the result goes to the diagnostics."""
import json, os, random, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_touch as H
T = Path(tempfile.mkdtemp())

# 1) the matrix for each rotation puts touch where the turned picture is (wlroots: logical point (x, y)
#    of a transform-90 output is shown at panel position (y, 1 - x); 180: (1 - x, 1 - y); 270: (1 - y, x))
PANEL = {0: lambda x, y: (x, y), 90: lambda x, y: (y, 1 - x), 180: lambda x, y: (1 - x, 1 - y), 270: lambda x, y: (1 - y, x)}
for deg, at in PANEL.items():
    m = H.matrix_for_rotation(deg)
    for x, y in ((0.1, 0.2), (0.8, 0.3), (0.5, 0.9)):
        u, v = at(x, y); gx, gy = H.apply(m, u, v)
        assert abs(gx - x) < 1e-9 and abs(gy - y) < 1e-9, (deg, x, y, gx, gy)
assert H.matrix_for_rotation(90) == [0, -1, 1, 1, 0, 0], "labwc's '90 deg cw' and Waveshare's table"
print("1) the touch calibration for 0 / 90 / 180 / 270 lands a finger on the turned picture")

# 2) the touch test: taps on a screen whose touch is turned wrong -> the exact fix
TARGETS = [(0.08, 0.15), (0.92, 0.15), (0.92, 0.85), (0.08, 0.85), (0.5, 0.5)]
def taps(true_m, current, noise=0.0, rnd=random.Random(4)):
    """Where taps land when the panel needs true_m but current is set (a finger on each target)."""
    out = []
    for x, y in TARGETS:
        d = H.apply(H.inverse(true_m), x, y)                 # the panel's reading under the finger
        ox, oy = H.apply(current, *d)
        out.append({"tx": x, "ty": y, "ox": ox + rnd.uniform(-noise, noise), "oy": oy + rnd.uniform(-noise, noise)})
    return out
for need in (0, 90, 180, 270):
    for have in (0, 90, 180, 270):
        r = H.analyse(taps(H.matrix_for_rotation(need), H.matrix_for_rotation(have), 0.004), H.matrix_for_rotation(have), 1280, 400)
        if need == have:
            assert r["verdict"] == "ok" and r["matrix"] is None, r
        else:
            assert [round(x) for x in r["matrix"]] == H.matrix_for_rotation(need), (need, have, r)
            assert r["miss_after_px"] < 10 and r["verdict"].startswith("turned"), r
mir = [-1, 0, 1, 0, 1, 0]
r = H.analyse(taps(H.mul(mir, H.ROTATION[90]), H.ROTATION[90]), H.ROTATION[90], 1280, 400)
assert r["verdict"] == "mirrored_lr" and [round(x, 3) for x in r["matrix"]] == [round(x, 3) for x in H.mul(mir, H.ROTATION[90])], r
shift = [0.88, 0, 0.09, 0, 0.8, 0.12]                          # a stretched / shifted sensor
r = H.analyse(taps(H.mul(shift, H.ROTATION[90]), H.ROTATION[90]), H.ROTATION[90], 1280, 400)
assert r["verdict"] == "shifted" and r["miss_after_px"] <= 1, r
assert H.analyse(taps(H.ROTATION[90], H.ROTATION[90])[:2], H.ROTATION[90], 1280, 400)["verdict"] == "not_enough"
assert H.parse("0,-1,1,1,0,0") == [0, -1, 1, 1, 0, 0] and H.parse("1,2,3") is None and H.parse("1,2,3,4,5,nan") is None
print("2) touch test: any wrong turn found and fixed exactly; mirrored and shifted / stretched sensors too; too few taps said so")

# 3) the kernel's device list: the touch screen found (multitouch), the mouse left out
devs = T / "devices"; devs.write_text("""I: Bus=0003 Vendor=0eef Product=0005 Version=0111
N: Name="WaveShare WS170120"
H: Handlers=mouse1 event4
B: EV=1b
B: ABS=260800000000003

I: Bus=0003 Vendor=1532 Product=005c Version=0111
N: Name="Razer Razer DeathAdder Elite"
H: Handlers=mouse0 event2
B: EV=17
B: REL=1943
""")
d = H.input_devices(devs)
assert d == [{"name": "WaveShare WS170120", "usb": "0eef:0005", "event": "event4", "multitouch": True}], d
rc = T / "rc.xml"; rc.write_text('<?xml version="1.0"?>\n<labwc_config><touch mouseEmulation="no" mapToOutput="HDMI-A-1" /><libinput><device category="touch"><calibrationMatrix>0 -1 1 1 0 0</calibrationMatrix></device></libinput></labwc_config>')
assert H.current_matrix(rc) == [0, -1, 1, 1, 0, 0] and H.current_matrix(T / "none.xml") == [1, 0, 0, 0, 1, 0]
print("3) the touch screen found in the kernel's list; the calibration in use read back from labwc's settings")

# 4) through the bridge: the test's result saved for the diagnostics
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nPHONE_LINK=0\nCONTACTS=0\nDIAG_AUTO=0\nROUTING_WARM_DELAY=9999\nLABWC_RC={rc}\n")
for x in ("user", "usage", "data", "run"): (T / x).mkdir()
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "usage"), "MEDIA_ROOT": str(T / "media"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
b = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
def call(p, body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=20).read())
try:
    for _ in range(80):
        try: g = call("/api/touch"); break
        except OSError: time.sleep(0.25)
    assert g["matrix"] == [0, -1, 1, 1, 0, 0] and g["last"] is None
    r = call("/api/touch", {"points": taps(H.ROTATION[270], H.ROTATION[90]), "width": 1280, "height": 400})
    assert [round(x) for x in r["matrix"]] == H.ROTATION[270], r
    saved = json.loads((T / "user/touch-test.json").read_text())
    assert saved["verdict"] == r["verdict"] and len(saved["points"]) == 5 and saved["screen"] == [1280, 400]
    assert call("/api/touch")["last"]["miss_px"] == r["miss_px"]
    assert call("/api/touch", {"apply": "1,2,3"}) == {"ok": False, "error": "six numbers"}
    usage = "".join(f.read_text() for f in (T / "usage").glob("*.jsonl"))
    assert '"touch_test"' in usage
finally:
    b.terminate(); b.wait(5)
print("4) bridge: the test's verdict and fix; the result kept for the diagnostics (touch-test.json)")

# 5) the root helper only takes six numbers; diagnostics and Settings show it
r = subprocess.run(["bash", str(ROOT / "bin/hu-system.sh"), "touch", "1,2;reboot"], capture_output=True, text=True)
assert r.returncode == 2 and "six numbers" in r.stdout
diag = (ROOT / "bin/hu-diag.sh").read_text()
assert 'sec "touch"' in diag and "touch-test.json" in diag and "LIBINPUT_CALIBRATION_MATRIX" in diag and "libinput list-devices" in diag
theme = (ROOT / "apps/theme/theme.js").read_text()
assert "api('/api/touch', { json: { points: tt.points" in theme and 'id="touchTestBtn"' in (ROOT / "apps/theme/index.html").read_text()
assert "libinput-tools" in (ROOT / "config/packages.txt").read_text().split()
assert "labwc_reconfigure(env)" in (ROOT / "bin/hu-bridge.py").read_text(), "a rotation from Settings turns touch at once"
print("5) the root helper takes six numbers or reset only; the diagnostics' touch section; Settings > Developer > Touch test")
print("touch: all tests passed")
