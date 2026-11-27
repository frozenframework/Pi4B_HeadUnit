"""The clock from the GPS when there's no internet time (bin/hu-gps-time.py): three fixes that agree,
set only when it's off by more than 2 s, never over internet time; a fake gpsd sends the fixes."""
import json, os, socket, subprocess, sys, tempfile, threading, time
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
T = Path(tempfile.mkdtemp())

def fake_gpsd(offsets):
    """Sends a TPV per offset (seconds ahead of this computer's clock), 0.1 s apart."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    def run():
        try: send()
        except OSError: pass                    # (the script stops listening once it has decided)
    def send():
        c, _ = srv.accept(); c.recv(200)
        c.sendall(b'{"class":"VERSION"}\n{"class":"TPV","mode":1}\n')
        for off in offsets:
            t = datetime.fromtimestamp(time.time() + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            c.sendall((json.dumps({"class": "TPV", "mode": 3, "time": t}) + "\n").encode()); time.sleep(0.1)
        time.sleep(3); c.close()
    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]

def run(offsets, ntp="no"):
    out = T / f"c{len(list(T.iterdir()))}.json"
    env = {**os.environ, "HU_GPSD": f"127.0.0.1:{fake_gpsd(offsets)}", "HU_CLOCK_FILE": str(out), "HU_CLOCK_DRY": "1",
           "HU_CLOCK_NTP": ntp, "HU_CLOCK_GIVE_UP": "4", "HU_RTC": str(T / "no-rtc")}
    subprocess.run([sys.executable, str(ROOT / "bin/hu-gps-time.py")], env=env, check=True, capture_output=True, timeout=20)
    return json.loads(out.read_text())

r = run([3600] * 5)
assert r["action"] == "set" and abs(r["off_s"] - 3600) < 1 and r["rtc"] is False, r
r = run([0.2] * 5); assert r["action"] == "none" and r["why"] == "already right", r
r = run([3600] * 5, ntp="yes"); assert r["action"] == "none" and "internet" in r["why"], r
r = run([500, 3600, -20, 3600, 3600, 3600]); assert r["action"] == "set" and abs(r["off_s"] - 3600) < 1, r   # odd fixes ignored
r = run([]); assert r["action"] == "none" and r["why"].startswith("no GPS fix"), r
print("1) sets the clock from three agreeing fixes when it's off, leaves internet time and a right clock alone")

setup = (ROOT / "setup.d/50-gps.sh").read_text(); unit = (ROOT / "systemd/headunit-gps-time.service").read_text()
assert "systemctl enable headunit-gps-time.service" in setup and "hu-gps-time.py" in unit and "WantedBy=multi-user.target" in unit
diag = (ROOT / "bin/hu-diag.sh").read_text()
assert "i2cdetect -y 1" in diag and "/run/headunit-clock.json" in diag and "i2c-tools" in (ROOT / "config/packages.txt").read_text()
print("2) started at every boot; diagnostics show the clock, the clock chip on I2C and what the GPS did")
print("gps time: all tests passed")
