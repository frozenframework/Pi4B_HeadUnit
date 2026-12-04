"""The clock from the GPS when there's no internet time (bin/hu-gps-time.py): three fixes that agree,
set only when it's off by more than 2 s, never over internet time; a fake gpsd sends the fixes."""
import json, os, socket, subprocess, sys, tempfile, threading, time
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
T = Path(tempfile.mkdtemp())

def rmc(t):
    """The receiver's $GPRMC at Unix time t, with no fix yet (V): its own clock."""
    d = datetime.fromtimestamp(t, timezone.utc)
    body = f"GPRMC,{d:%H%M%S}.{d.microsecond // 1000:03d},V,,,,,0.00,0.00,{d:%d%m%y},,,N"
    cs = 0
    for ch in body.encode(): cs ^= ch
    return f"${body}*{cs:02X}"

def fake_gpsd(offsets, rx=None):
    """Each connection: the receiver's own clock first (rx: seconds ahead of this computer's clock, or a
    fixed Unix time as ("at", t)), 0.25 s apart, then a TPV per offset, 0.1 s apart."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4)
    def run():
        while True:
            try: c, _ = srv.accept()
            except OSError: return
            threading.Thread(target=send, args=(c,), daemon=True).start()
    def send(c):
        try:
            c.recv(200)
            c.sendall(b'{"class":"VERSION"}\n{"class":"TPV","mode":1}\n')
            for r in rx or []:
                t = r[1] if isinstance(r, tuple) else time.time() + r
                c.sendall((rmc(t) + "\r\n").encode()); time.sleep(0.25)
            for off in offsets:
                t = datetime.fromtimestamp(time.time() + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
                c.sendall((json.dumps({"class": "TPV", "mode": 3, "time": t}) + "\n").encode()); time.sleep(0.1)
            time.sleep(3); c.close()
        except OSError: pass                    # (the script stops listening once it has decided)
    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]

def run(offsets, ntp="no", rx=None):
    out = T / f"c{len(list(T.iterdir()))}.json"
    env = {**os.environ, "HU_GPSD": f"127.0.0.1:{fake_gpsd(offsets, rx)}", "HU_CLOCK_FILE": str(out), "HU_CLOCK_DRY": "1",
           "HU_CLOCK_NTP": ntp, "HU_CLOCK_GIVE_UP": "4", "HU_RTC": str(T / "no-rtc"), "HU_CLOCK_RX_WAIT": "3"}
    subprocess.run([sys.executable, str(ROOT / "bin/hu-gps-time.py")], env=env, check=True, capture_output=True, timeout=30)
    return json.loads(out.read_text())

r = run([3600] * 5)
assert r["action"] == "set" and abs(r["off_s"] - 3600) < 1 and r["rtc"] is False, r
r = run([0.2] * 5); assert r["action"] == "none" and r["why"] == "already right", r
r = run([3600] * 5, ntp="yes"); assert r["action"] == "none" and "internet" in r["why"], r
r = run([500, 3600, -20, 3600, 3600, 3600]); assert r["action"] == "set" and abs(r["off_s"] - 3600) < 1, r   # odd fixes ignored
r = run([]); assert r["action"] == "none" and r["why"].startswith("no GPS fix"), r
print("1) sets the clock from three agreeing fixes when it's off, leaves internet time and a right clock alone")

# the receiver's own clock (its coin cell) before any fix: set within seconds of the start
r = run([], rx=[37500] * 6)
assert r["gps_rtc"]["action"] == "set" and abs(r["gps_rtc"]["off_s"] - 37500) < 1, r
r = run([], rx=[0.3] * 6); assert r["gps_rtc"]["action"] == "right", r
old = datetime(1980, 1, 6, tzinfo=timezone.utc).timestamp()
r = run([], rx=[("at", old + i) for i in range(6)])                              # no battery: 1980
assert r["gps_rtc"]["action"] == "none" and "1980" in r["gps_rtc"]["why"], r
r = run([], rx=[-3 * 86400] * 6); assert r["gps_rtc"]["action"] == "none", r    # earlier than the Pi's last shutdown: no
r = run([], rx=[("at", time.time() + 4000)] * 6)                                 # a stopped clock (not ticking): no
assert r["gps_rtc"]["action"] == "none", r
r = run([3600] * 5); assert r["gps_rtc"]["why"] == "a fix came first" and r["action"] == "set", r
r = run([], rx=[37500] * 6, ntp="yes"); assert "internet" in r["why"], r
from importlib.util import spec_from_file_location, module_from_spec
spec = spec_from_file_location("gt", ROOT / "bin/hu-gps-time.py"); gt = module_from_spec(spec); spec.loader.exec_module(gt)
t = datetime(2026, 12, 4, 13, 8, 39, 500000, tzinfo=timezone.utc).timestamp()
assert gt.nmea_seconds(rmc(t)) == t and gt.nmea_seconds("$GNZDA,130839.50,04,12,2026,00,00*7E") == t
assert gt.nmea_seconds("$GPRMC,,V,,,,,,,,,,N*53") is None and gt.nmea_seconds("$GPGGA,130839.50,,,,,0,0,,,M,,M,,*66") is None
print("1b) the receiver's own clock (coin cell) sets it before any fix; 1980, a stopped clock or one before the last shutdown don't")

setup = (ROOT / "setup.d/50-gps.sh").read_text(); unit = (ROOT / "systemd/headunit-gps-time.service").read_text()
assert "systemctl enable headunit-gps-time.service" in setup and "hu-gps-time.py" in unit and "WantedBy=multi-user.target" in unit
hook = ROOT / "lib/nm-timesync.sh"
assert "dispatcher.d/60-headunit-timesync" in setup and "lib/nm-timesync.sh" in setup and os.access(hook, os.X_OK)
subprocess.run(["sh", "-n", str(hook)], check=True)
bindir = T / "fakebin"; bindir.mkdir(exist_ok=True)
(bindir / "timedatectl").write_text("#!/bin/sh\necho $SYNCED\n"); (bindir / "systemctl").write_text(f"#!/bin/sh\necho \"$*\" >> {T}/restarts\n")
for f in ("timedatectl", "systemctl"): os.chmod(bindir / f, 0o755)
def hook_run(action, synced="no", conn=""):
    (T / "restarts").write_text("")
    subprocess.run(["sh", str(hook), "wlan0", action], env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "SYNCED": synced,
                   "CONNECTIVITY_STATE": conn}, check=True); time.sleep(0.2)
    return (T / "restarts").read_text().split()
assert hook_run("up") == ["restart", "systemd-timesyncd.service"] and hook_run("up", synced="yes") == [] and hook_run("down") == []
assert hook_run("connectivity-change", conn="FULL") and not hook_run("connectivity-change", conn="LIMITED")
diag = (ROOT / "bin/hu-diag.sh").read_text()
assert "i2cdetect -y 1" in diag and "/run/headunit-clock.json" in diag and "i2c-tools" in (ROOT / "config/packages.txt").read_text()
print("2) started at every boot; internet time asked as soon as Wi-Fi connects; diagnostics show the clock, the clock chip on I2C and what the GPS did")
print("gps time: all tests passed")
