"""Bluetooth sound that doesn't stutter: no looking for a saved speaker / headphones that are off while one is
connected (each look keeps the radio busy for ~5 s and the playing one stutters), and not past BT_RETRY_FOR
after start; PipeWire at real-time priority (user-session limits + rtkit, setup.d/40-audio.sh); the
diagnostics show the priority it got."""
import re, subprocess, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
T = Path(tempfile.mkdtemp())
br = (ROOT / "bin/hu-bridge.py").read_text()
w = br[br.index("async def bt_speaker_watch"):br.index("async def contacts_api")]
assert 'time.monotonic() - started < float(C("BT_RETRY_FOR", "900"))' in w
assert w.index('if any(devs.get(a, {}).get("connected") for a in saved): continue') < w.index("speakers.connect(a)")
assert "and not in_call():" in w
ic = br[br.index("def in_call():"):br.index("async def bt_speaker_watch")]
class Ph: call = {"state": None}
g = {"phone": Ph(), "phone_link_up": lambda: True}; exec(ic, g)
assert g["in_call"]() is False
Ph.call = {"state": "ringing"}; assert g["in_call"]() is True
g["phone_link_up"] = lambda: False; assert g["in_call"]() is False
g["phone"] = None; assert g["in_call"]() is False
print("1) no reconnect attempts while a saved one is connected, during a phone call, or after 15 minutes")

lib = T / "lib"; lib.mkdir(); home = T / "home"; home.mkdir(); sysroot = T / "sys"; sysroot.mkdir()
common = (ROOT / "lib/common.sh").read_text().replace("HU_LOG=/var/log/headunit-setup.log", f"HU_LOG={T}/setup.log").replace("HU_ROOT=/opt/headunit", f"HU_ROOT={ROOT}")
(lib / "common.sh").write_text(common + f'\nexport HU_SYSROOT={sysroot}\nhu_user() {{ id -un; }}\nhu_home() {{ echo "{home}"; }}\nudir() {{ mkdir -p "$@"; }}\nchown() {{ :; }}\nsystemctl() {{ :; }}\n')
st = T / "setup.d"; st.mkdir(); (st / "40-audio.sh").write_text((ROOT / "setup.d/40-audio.sh").read_text())
r = subprocess.run(["bash", str(st / "40-audio.sh")], capture_output=True, text=True); assert r.returncode == 0, r.stderr
dropin = (sysroot / "etc/systemd/system/user@.service.d/60-headunit-audio-rt.conf").read_text()
assert "[Service]" in dropin and "LimitRTPRIO=95" in dropin and "LimitNICE=40" in dropin
assert "rtkit" in (ROOT / "config/packages.txt").read_text().split()
assert (home / ".config/wireplumber/wireplumber.conf.d/51-headunit.conf").exists()
print("2) PipeWire may take real-time priority: user-session limits, rtkit installed")
d = (ROOT / "bin/hu-diag.sh").read_text()
assert "max realtime priority" in d and "rtkit-daemon" in d
subprocess.run(["bash", "-n", str(ROOT / "bin/hu-diag.sh")], check=True)
print("3) diagnostics: the priority PipeWire got, rtkit, Bluetooth xruns")
print("audio stutter: all tests passed")
