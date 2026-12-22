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

Before any fix: a receiver with a backup battery (the Adafruit Ultimate GPS's CR1220) keeps its own clock
running while the car is off, and sends that time from the moment it powers up (in its $GPRMC / $GPZDA
lines, before it has a position). When those lines say a believable time - after the time the Pi
started from (the last shutdown: real time can't be earlier), less than a year later, and ticking - the
clock is set from it within seconds of the start (gps_rtc in the result), and the first fix only checks it.
Without the battery the receiver starts from a made-up date (1980, 2080 ...), which is never believed.

Runs as root at every start (systemd/headunit-gps-time.service), for up to GIVE_UP seconds.
The result goes to /run/headunit-clock.json (diagnostics).
"""
import calendar, fcntl, json, os, shutil, socket, struct, subprocess, sys, time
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

RX_WAIT = float(os.environ.get("HU_CLOCK_RX_WAIT", "20"))      # seconds to listen for the receiver's own clock
RX_AHEAD = float(os.environ.get("HU_CLOCK_RX_AHEAD", str(366 * 86400)))

def nmea_seconds(line):
    """Unix time from a $..RMC (date + time) or $..ZDA line, valid fix or not; None if it has none."""
    body = line.strip().lstrip("$").split("*", 1)[0]
    f = body.split(",")
    try:
        if f[0][2:] == "RMC" and len(f) > 9 and len(f[1]) >= 6 and len(f[9]) == 6:
            hh, mm, ss = int(f[1][:2]), int(f[1][2:4]), float(f[1][4:])
            d, mo, y = int(f[9][:2]), int(f[9][2:4]), int(f[9][4:]); y += 2000 if y < 80 else 1900   # (GPS: 1980-2079)
        elif f[0][2:] == "ZDA" and len(f) > 4 and len(f[1]) >= 6 and f[4]:
            hh, mm, ss = int(f[1][:2]), int(f[1][2:4]), float(f[1][4:])
            d, mo, y = int(f[2]), int(f[3]), int(f[4])
        else:
            return None
        return calendar.timegm((y, mo, d, hh, mm, int(ss), 0, 0, 0)) + (ss - int(ss))
    except (ValueError, IndexError, OverflowError):
        return None

def receiver_clock(seconds):
    """The receiver's own clock before a fix: (offset to the Pi's clock, why). offset None: not believed / none."""
    host, port = GPSD.rsplit(":", 1)
    end = time.monotonic() + seconds; seen = []; why = "no time from the receiver before a fix"
    try:
        s = socket.create_connection((host, int(port)), timeout=5)
    except OSError as e:
        return None, f"gpsd isn't answering: {e}"
    s.sendall(b'?WATCH={"enable":true,"json":true,"nmea":true}\n'); buf = b""
    try:
        while time.monotonic() < end:
            s.settimeout(max(0.2, min(5.0, end - time.monotonic())))
            try: chunk = s.recv(4096)
            except socket.timeout: continue
            if not chunk: break
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1); line = raw.decode(errors="replace").strip()
                now, mono = time.time(), time.monotonic()
                if line.startswith("{"):
                    try: m = json.loads(line)
                    except ValueError: continue
                    if m.get("class") == "TPV" and (m.get("mode") or 0) >= 2:
                        return None, "a fix came first"          # (the fixes decide, as before)
                    continue
                t = nmea_seconds(line) if line.startswith("$") else None
                if t is None: continue
                if t < now - 300 or t > now + RX_AHEAD or time.gmtime(t).tm_year < 2025:
                    why = "the receiver's clock isn't believable (%d): no backup battery, or a flat one" % time.gmtime(t).tm_year
                    seen = []; continue
                seen = [x for x in seen if x[0] != t] + [(t, mono, t - now)]
                seen = seen[-3:]
                if len(seen) == 3 and seen[0][0] < seen[1][0] < seen[2][0] and max(x[2] for x in seen) - min(x[2] for x in seen) <= 1.0 \
                        and abs((seen[2][0] - seen[0][0]) - (seen[2][1] - seen[0][1])) <= 1.5:   # ticking with the Pi's own time
                    return sorted(x[2] for x in seen)[1], ""
    finally:
        s.close()
    return None, why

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

RTC_SET_TIME = 0x4024700A          # _IOW('p', 0x0a, struct rtc_time): nine ints (linux/rtc.h)

def save_rtc(now=None):
    """The system time (UTC) into the clock chip, so the next start begins right before any fix -> True if saved.
    Straight through the kernel's RTC interface (no hwclock: it isn't installed - util-linux-extra - and 1.2.88
    crashed on it the first day the CarPiHAT's chip answered); hwclock only as a fallback. Never raises."""
    if not RTC.exists(): return False
    t = time.gmtime(time.time() if now is None else now)
    data = struct.pack("9i", t.tm_sec, t.tm_min, t.tm_hour, t.tm_mday, t.tm_mon - 1, t.tm_year - 1900, 0, 0, 0)
    try:
        fd = os.open(RTC, os.O_RDONLY)
        try: fcntl.ioctl(fd, RTC_SET_TIME, data)
        finally: os.close(fd)
        return True
    except OSError as e:
        why = e
    if shutil.which("hwclock"):
        try:
            if subprocess.run(["hwclock", "--systohc", "--utc"], capture_output=True, timeout=15).returncode == 0: return True
        except (OSError, subprocess.SubprocessError) as e:
            why = e
    log("couldn't save the time to the clock chip:", why)
    return False

def set_clock(offset, res=None):
    if DRY: return True
    try:
        time.clock_settime(time.CLOCK_REALTIME, time.time() + offset)
    except (OSError, PermissionError) as e:
        log("couldn't set the clock:", e); return False
    if RTC.exists() and res is not None:                     # a clock chip: keep it right too (for the next start)
        res["rtc_saved"] = save_rtc()
    elif RTC.exists():
        save_rtc()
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
    # the receiver's own clock (backup battery), before any fix
    off, why = receiver_clock(RX_WAIT)
    if off is None:
        res["gps_rtc"] = {"action": "none", "why": why}
    elif ntp_synced():
        write({**res, "action": "none", "why": "internet time set the clock first"}); return
    elif abs(off) <= MAX_OFF:
        res["gps_rtc"] = {"action": "right", "off_s": round(off, 2)}
    else:
        ok = set_clock(off, res)
        res["gps_rtc"] = {"action": "set" if ok else "failed", "off_s": round(off, 1),
                          "was": datetime.fromtimestamp(time.time() - (0 if DRY else off)).strftime("%Y-%m-%d %H:%M:%S")}
    write({**res, "action": "waiting", "why": "for a fix to check it"})
    last = []
    for off in offsets(GIVE_UP):
        last = (last + [off])[-3:]
        if len(last) < 3 or max(last) - min(last) > 1.0: continue       # three fixes in a row that agree
        off = sorted(last)[1]
        if ntp_synced():
            write({**res, "action": "none", "why": "internet time set the clock first"}); return
        if abs(off) <= MAX_OFF:
            write({**res, "action": "none", "why": "already right", "off_s": round(off, 2)}); return
        ok = set_clock(off, res)
        write({**res, "action": "set" if ok else "failed", "off_s": round(off, 1),
               "was": datetime.fromtimestamp(time.time() - (0 if DRY else off)).strftime("%Y-%m-%d %H:%M:%S"),
               "dry": DRY or None})
        return
    write({**res, "action": "none", "why": f"no GPS fix within {int(GIVE_UP)} s"})

if __name__ == "__main__":
    sys.exit(main())
