"""Settings > Developer > Wi-Fi (bin/hu_wifi.py through bin/hu-system.sh, /api/wifi in the bridge): the networks
around, connecting with a password, forgetting one. A stand-in nmcli (it logs every command line) and a
stand-in NetworkManager D-Bus; the password must never be on a command line."""
import json, os, re, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_wifi as W
T = Path(tempfile.mkdtemp())
LOG = T / "argv.log"
PW = "Sup3r:Secret pass"

# a stand-in nmcli: answers from a JSON world file, logs argv
(T / "nmcli").write_text(r'''#!/usr/bin/env python3
import json, sys
from pathlib import Path
T = Path(__file__).parent; a = sys.argv[1:]
with open(T / "argv.log", "a") as f: f.write(json.dumps(a) + "\n")
w = json.loads((T / "world.json").read_text())
def out(s): print(s); sys.exit(0)
if a[:5] == ["-t", "-f", "DEVICE,TYPE,STATE", "device"][:4]: out("\n".join(w["devices"]))
if a[:2] == ["radio", "wifi"]: out("enabled")
if a[:4] == ["-t", "-f", "NAME,TYPE", "connection"]: out("\n".join(f"{n}:802-11-wireless" for n in w["saved"]) + "\nWired connection 1:802-3-ethernet")
if a[:2] == ["-g", "802-11-wireless.ssid"]: out(w["saved"].get(a[-1], ""))
if a[:3] == ["-t", "-f", "IN-USE,SSID,SIGNAL"]: out("\n".join(r.rsplit(":", 1)[0] for r in w["list"]))
if "IN-USE,SSID,SIGNAL,SECURITY" in a: out("\n".join(w["list"]))
if a[:3] == ["-t", "-f", "IP4.ADDRESS"]: out("IP4.ADDRESS[1]:192.168.1.50/24")
if a[:3] == ["connection", "up", "id"]: sys.exit(0 if w.get("up_ok", True) else 4)
if a[:3] == ["connection", "delete", "id"]:
    w["saved"].pop(a[3], None); (T / "world.json").write_text(json.dumps(w)); sys.exit(0)
sys.exit(2)
''')
(T / "nmcli").chmod(0o755)
W.NMCLI = str(T / "nmcli")
def world(**kw):
    w = {"devices": ["eth0:ethernet:unavailable", "wlan0:wifi:connected", "lo:loopback:unmanaged"],
         "saved": {"Home": "Home Net"},
         "list": [r"*:Home Net:78:WPA2", r":Cafe\:Guest:40:--", r":Cafe\:Guest:65:--", r":Phone:55:WPA2 WPA3",
                  r":Work:70:WPA2 802.1X", r"::30:WPA2", r":Neighbor:20:WPA3", r":Old:10:WEP"]}
    w.update(kw); (T / "world.json").write_text(json.dumps(w))

class Bus:
    def __init__(self, states): self.states, self.added, self.deleted, self.closed = list(states), [], [], False
    def device(self, iface): assert iface == "wlan0"; return "/dev/3"
    def add_and_activate(self, settings, dev): self.added.append((settings, dev)); return ("/conn/9", "/active/9")
    def state(self, active): return self.states.pop(0) if self.states else 1
    def delete(self, p): self.deleted.append(p)
    def close(self): self.closed = True

# 1) reading: terse fields, status, the list (one row per name, strongest, connected first), security kinds
assert W.split_terse(r"*:Cafe\:Guest:40:WPA2") == ["*", "Cafe:Guest", "40", "WPA2"]
world()
st = W.status(); assert st == {"device": "wlan0", "state": "connected", "ssid": "Home Net", "signal": 78, "ip": "192.168.1.50", "radio": True}, st
sc = W.scan(); nets = sc["networks"]
assert [n["ssid"] for n in nets] == ["Home Net", "Work", "Cafe:Guest", "Phone", "Neighbor", "Old"], nets
home, work, cafe = nets[0], nets[1], nets[2]
assert home["in_use"] and home["saved"] and home["name"] == "Home" and sc["saved"] == ["Home"]
assert work["enterprise"] and cafe["signal"] == 65 and not cafe["secure"] and cafe["name"] is None
assert [W.key_mgmt(s) for s in ("WPA2", "WPA2 WPA3", "WPA3", "WEP", "--", "")] == ["wpa-psk", "wpa-psk", "sae", "none", None, None]
print("1) status, the networks around (no blank names, one row each, connected and saved first), WPA2 / WPA3 / WEP / open")

# 2) connecting
LOG.write_text("")
b = Bus([1, 1, 2]); r = W.connect({"ssid": "Phone", "password": PW}, bus=b, sleep=lambda s: None)
s, dev = b.added[0]
assert r == {"ok": True, "ssid": "Phone"} and dev == "/dev/3" and b.closed and not b.deleted, r
assert s["802-11-wireless"]["ssid"] == ("ay", b"Phone") and s["802-11-wireless-security"] == {"key-mgmt": ("s", "wpa-psk"), "psk": ("s", PW)}
b = Bus([1, 4]); r = W.connect({"ssid": "Neighbor", "password": "wrongpassword"}, bus=b, sleep=lambda s: None)
assert r["error"] == "failed" and b.deleted == ["/conn/9"], "a wrong password isn't kept (it would keep retrying)"
assert b.added[0][0]["802-11-wireless-security"]["key-mgmt"] == ("s", "sae")
b = Bus([]); r = W.connect({"ssid": "Cafe:Guest"}, bus=b, sleep=lambda s: None)
assert "802-11-wireless-security" not in b.added[0][0], "open network: no security"
b = Bus([2]); r = W.connect({"ssid": "Old", "password": "abcde"}, bus=b, sleep=lambda s: None)
assert r["ok"] and b.added[0][0]["802-11-wireless-security"]["wep-key0"] == ("s", "abcde")
b = Bus([2]); r = W.connect({"ssid": "Secret Spot", "password": PW, "hidden": True}, bus=b, sleep=lambda s: None)
assert r["ok"] and b.added[0][0]["802-11-wireless"]["hidden"] == ("b", True), "a hidden network isn't looked for in the list"
for req, err in [({"ssid": "Work", "password": PW}, "enterprise"), ({"ssid": "Phone"}, "need_password"),
                 ({"ssid": "Far Away", "password": PW}, "not_found"), ({"ssid": ""}, "bad_ssid"), ({"ssid": "x" * 33}, "bad_ssid"),
                 ({"ssid": "a\nb"}, "bad_ssid"), ({"ssid": "Phone", "password": "short"[:4]}, "bad_password"),
                 ({"ssid": "Phone", "password": "x" * 64}, "bad_password")]:
    b = Bus([]); r = W.connect(req, bus=b, sleep=lambda s: None)
    assert r == {"ok": False, "error": err} and not b.added, (req, r)
# saved before, no password: nmcli brings it up; a new password: the old one goes first
b = Bus([]); r = W.connect({"ssid": "Home Net"}, bus=b); assert r["ok"] and r.get("saved") and not b.added
assert json.loads(LOG.read_text().splitlines()[-1]) == ["connection", "up", "id", "Home"]
b = Bus([2]); r = W.connect({"ssid": "Home Net", "password": PW}, bus=b, sleep=lambda s: None)
assert r["ok"] and ["connection", "delete", "id", "Home"] in [json.loads(l) for l in LOG.read_text().splitlines()]
# gives up after `wait` seconds
b = Bus([]); r = W.connect({"ssid": "Phone", "password": PW}, bus=b, wait=3, sleep=lambda s: None); assert r["error"] == "failed" and b.deleted
assert PW not in LOG.read_text() and "wrongpassword" not in LOG.read_text(), "a password on nmcli's command line"
print("2) connects with WPA2 / WPA3 / WEP / open / hidden, refuses work logins and bad names / passwords, wrong password not kept, never on a command line")

# 3) forget; the command line: JSON out, password in on stdin
world()
assert W.forget("Nope") == {"ok": False, "error": "not_saved"} and W.forget("Home") == {"ok": True}
env = {**os.environ, "PATH": f"{T}:{os.environ['PATH']}"}
cli = lambda *a, inp="": json.loads(subprocess.run([sys.executable, str(ROOT / "bin/hu_wifi.py"), *a], input=inp, env=env,
                                                    capture_output=True, text=True, timeout=20).stdout)
world()
assert cli("status")["ssid"] == "Home Net" and len(cli("scan")["networks"]) == 6 and cli("bogus") == {"ok": False, "error": "usage"}
assert cli("connect", inp=json.dumps({"ssid": "Phone"})) == {"ok": False, "error": "need_password"}
print("3) forget only what's saved; the command line answers JSON, connect reads its request on stdin")

# 4) the root helper and the bridge
sh = (ROOT / "bin/hu-system.sh").read_text()
block = re.search(r"\n\s*wifi\)\n(.*?);;\n\s*esac;;", sh, re.S).group(1)
assert "connect) exec python3 /opt/headunit/bin/hu_wifi.py connect;;" in block and '"$3"' not in block.split("connect)")[1].split(";;")[0]
assert 'forget "$n"' in block and "-le 64" in block
br = (ROOT / "bin/hu-bridge.py").read_text()
api = re.search(r"async def wifi_api\(request\):(.*?)\ndef countries", br, re.S).group(1)
assert 'run_helper("wifi", "connect", timeout=120, input=req)' in api and 'add_route("*", "/api/wifi", wifi_api)' in br
assert "password" not in api.split("usage(")[1].split(")")[0] and "log(" not in api, "the password is never logged"
assert "input=input" in br[br.index("def run_helper"):br.index("def run_helper") + 600]
diag = (ROOT / "bin/hu-diag.sh").read_text()
assert "psk" not in diag.lower() or "redact" in diag.lower()
js = (ROOT / "apps/theme/theme.js").read_text(); html = (ROOT / "apps/theme/index.html").read_text()
assert 'id="wifiPw"' in html and 'id="wifiList"' in html and 'id="wifiScan"' in html and "wifiInfo()" in js
print("4) the root helper passes no password argument, the bridge sends it on stdin and never logs it, the page has its keyboard")
print("wifi: all tests passed")
