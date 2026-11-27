#!/usr/bin/env python3
"""
The right time with no internet: set the Pi's clock from the GPS.

The Pi has no clock of its own. At boot it starts from the time it had when it last shut down
(systemd-timesyncd's saved clock), and corrects it only when it reaches the internet. A clock chip on
the CarPiHAT (RTC=ds1307 in headunit.conf) covers that when it answers, but on the Miata it doesn't
(diagnostics 1.2.50: "rtc-ds1307 ... failed with error -5"). A wrong clock means the wrong day / night
map colours and wrong arrival times. GPS satellites send the exact time with every fix, so:

  - wait for gpsd's fixes (2D or 3D, with a time); three in a row that agree within a second;
  - if the internet has already set the clock (NTPSynchronized), leave it alone;
  - if the clock is more than MAX_OFF seconds off, set it from the GPS, and write it to the clock chip
    if there is one that works (so it's right at the next start, before any fix);
  - then stop: once a start is enough (the internet takes over when it's there).

Runs as root at every start (systemd/headunit-gps-time.service), for up to GIVE_UP seconds.
The result goes to /run/headunit-clock.json (diagnostics).
"""
import calendar, json, os, socket, subprocess, sys, time
from datetime import datetime
from pathlib import Path

GPSD = os.environ.get("HU_GPSD", "127.0.0.1:2947")
OUT = Path(os.environ.get("HU_CLOCK_FILE", "/run/headunit-clock.json"))
MAX_OFF = float(os.environ.get("HU_CLOCK_MAX_OFF", "2"))
GIVE_UP = float(os.environ.get("HU_CLOCK_GIVE_UP", "1800"))
DRY = os.environ.get("HU_CLOCK_DRY") == "1"                  # (tests: say what it would do)
RTC = Path(os.environ.get("HU_RTC", "/dev/rtc0"))

def log(*a): print(*a, flush=True)

def gps_seconds(iso):
    """'2026-11-27T17:22:05.000Z' -> Unix time (float), or None."""
    try:
        base, _, frac = iso.rstrip("Z").partition(".")
        t = calendar.timegm(datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").timetuple())
        return t + (float("0." + frac) if frac else 0.0)
    except (ValueError, AttributeError):
        return None

def ntp_synced():
    if os.environ.get("HU_CLOCK_NTP") is not None: return os.environ["HU_CLOCK_NTP"] == "yes"
    try:
        return subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                              capture_output=True, text=True, timeout=5).stdout.strip() == "yes"
    except (OSError, subprocess.SubprocessError):
        return False

def offsets(seconds):
    """GPS time minus the Pi's clock, for each fix with a time (seconds), until `seconds` run out."""
    host, port = GPSD.rsplit(":", 1)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            s = socket.create_connection((host, int(port)), timeout=10)
        except OSError:
            time.sleep(5); continue
        s.sendall(b'?WATCH={"enable":true,"json":true}\n'); buf = b""
        try:
            while time.monotonic() < end:
                s.settimeout(max(1.0, min(30.0, end - time.monotonic())))
                try: chunk = s.recv(4096)
                except socket.timeout: continue
                if not chunk: break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    now = time.time()
                    try: m = json.loads(line)
                    except ValueError: continue
                    if m.get("class") == "TPV" and (m.get("mode") or 0) >= 2 and m.get("time"):
                        t = gps_seconds(m["time"])
                        if t: yield t - now
        finally:
            s.close()

def set_clock(offset):
    if DRY: return True
    try:
        time.clock_settime(time.CLOCK_REALTIME, time.time() + offset)
    except (OSError, PermissionError) as e:
        log("couldn't set the clock:", e); return False
    if RTC.exists():                                         # a clock chip that works: keep it right too
        subprocess.run(["hwclock", "--systohc"], capture_output=True, timeout=15)
    return True

def write(res):
    log("clock:", json.dumps(res))
    try:
        tmp = OUT.with_suffix(".tmp"); tmp.write_text(json.dumps(res)); os.chmod(tmp, 0o644); os.replace(tmp, OUT)
    except OSError as e:
        log("couldn't save", OUT, e)

def main():
    started = time.time()
    res = {"at": int(started), "rtc": RTC.exists()}
    if ntp_synced():
        write({**res, "action": "none", "why": "internet time already set the clock"}); return
    last = []
    for off in offsets(GIVE_UP):
        last = (last + [off])[-3:]
        if len(last) < 3 or max(last) - min(last) > 1.0: continue       # three fixes in a row that agree
        off = sorted(last)[1]
        if ntp_synced():
            write({**res, "action": "none", "why": "internet time set the clock first"}); return
        if abs(off) <= MAX_OFF:
            write({**res, "action": "none", "why": "already right", "off_s": round(off, 2)}); return
        ok = set_clock(off)
        write({**res, "action": "set" if ok else "failed", "off_s": round(off, 1),
               "was": datetime.fromtimestamp(time.time() - (0 if DRY else off)).strftime("%Y-%m-%d %H:%M:%S"),
               "dry": DRY or None})
        return
    write({**res, "action": "none", "why": f"no GPS fix within {int(GIVE_UP)} s"})

if __name__ == "__main__":
    sys.exit(main())
