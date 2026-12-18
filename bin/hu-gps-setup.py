#!/usr/bin/env python3
"""
Turn on every satellite system a USB GPS receiver can use - GPS, GLONASS and Galileo - so it has more
satellites to work with: a faster first fix, and a steadier one under trees, between buildings or with
the receiver tucked under the dash. Runs (as root) each time a receiver is plugged in and at every start
(systemd/headunit-gps-setup@.service, wanted by udev/61-headunit-gps.rules), because these receivers
keep their settings only while powered (the Adafruit only longer with its coin cell).

    hu-gps-setup.py /dev/ttyUSB0

Talks to the receiver through gpsd, which owns the port: gpsd says what the receiver is (DEVICE), and
the command goes through gpsd's control socket (or straight to the port when gpsd won't pass it on).
If the receiver doesn't confirm, what it tracks (gpsd's sky report) decides whether it worked. Which systems: GPS_SYSTEMS in headunit.conf
(default gps,glonass,galileo; GPS is always on).

  - Adafruit Ultimate GPS (MediaTek, PA1616D): $PMTK353; if the receiver can't do all of them at once,
    the most it can (GPS + GLONASS, then GPS alone). Older 66-channel boards are GPS-only.
  - u-blox M8 and newer: UBX-CFG-GNSS (GPS, SBAS, QZSS + the asked ones), then a GNSS restart.
  - u-blox 7 (VK-162): listens to one system at a time, so it stays on GPS (the most satellites).
The result goes to /run/headunit-gps.json for Settings > Developer > GPS.

The Adafruit keeps its settings, satellite data and clock on its backup battery (CR1220), and changing its
satellite systems restarts its receiver. So it's first asked what it's set to ($PMTK355), and $PMTK353 is
only sent when that differs from what's wanted - and from what it was left at last time (a receiver
that can't do Galileo answers without it every time: asking again at every start would only restart it).
Then its antenna report is turned on ($PGCMD,33,1 -> $PGTOP,11,n: 2 its own, 3 an external antenna plugged
into its u.FL socket, 1 that antenna's wire shorted) and saved as "antenna" for the diagnostics - and for the
map, which believes a precise fix sooner with an external antenna (apps/nav/nav.js gpsPrecise).
And SBAS is turned on ($PMTK313,1: look for the correction satellites; $PMTK301,2: use them - WAAS over
North America): corrections for the satellites' clock and orbit errors and the ionosphere, ~2-3 m instead of
~3-5 m with a clear view of the sky (the external antenna). Saved with its battery; no restart. SBAS_OFF=1 in
headunit.conf leaves it as it is.

    hu-gps-setup.py --rate 10       track mode (apps/nav/track.js through the bridge): as many fixes a second as
    hu-gps-setup.py --rate 1        the receiver can give, and back to one when track mode ends
  - Adafruit (MTK3339, at most 10 a second): 115200 baud first ($PMTK251 - at 9600 baud ten fixes a second
    don't fit), then gpsd is told the new speed, then only RMC + GGA every fix (GSA / GSV once a second:
    $PMTK314) and a fix every 100 ms ($PMTK220,100; $PMTK300,100). Back: $PMTK220,1000, $PMTK314,-1 (its
    usual sentences); the baud rate stays (gpsd follows it).
  - u-blox (VK-162 and M8+, at most 10 a second on GPS): UBX-CFG-RATE 100 ms (back: 1000 ms); USB, no baud.
  The rate it was left at goes into /run/headunit-gps.json ("rate"); the map measures the fixes it gets.
"""
import json, os, socket, struct, sys, time
from pathlib import Path

GPSD = os.environ.get("HU_GPSD", "127.0.0.1:2947")
CONTROL = os.environ.get("GPSD_SOCKET", "/run/gpsd.sock")
OUT = Path(os.environ.get("HU_GPS_SETUP_FILE", "/run/headunit-gps.json"))
SYS_TTY = Path(os.environ.get("HU_SYS_CLASS_TTY", "/sys/class/tty"))
HU_CONF = Path(os.environ.get("HU_CONF", "/etc/headunit/headunit.conf"))
LAST = Path(os.environ.get("HU_GPS_MODE_FILE", "/var/lib/headunit/gps-mode.json"))     # what the receiver was left at
ANTENNA = {"1": "external (shorted?)", "2": "internal", "3": "external"}
NAMES = {"gps": "GPS", "glonass": "GLONASS", "galileo": "Galileo"}
IDENTIFY_S = float(os.environ.get("HU_GPS_IDENTIFY_S", "45"))
ACK_S = float(os.environ.get("HU_GPS_ACK_S", "4"))
SKY_S = float(os.environ.get("HU_GPS_SKY_S", "20"))          # watching what it tracks, when it didn't confirm

def log(*a):
    print(*a, flush=True)

def wanted():
    v = "gps,glonass,galileo"
    try:
        for line in HU_CONF.read_text().splitlines():
            if line.startswith("GPS_SYSTEMS="): v = line.split("=", 1)[1].strip().strip('"').strip("'") or v
    except OSError:
        pass
    got = [s for s in (x.strip().lower() for x in v.split(",")) if s in NAMES]
    return ["gps"] + [s for s in ("glonass", "galileo") if s in got]

def nmea(body):
    cs = 0
    for c in body.encode(): cs ^= c
    return f"${body}*{cs:02X}\r\n".encode()

def ubx(cls, mid, payload):
    m = bytes([cls, mid]) + struct.pack("<H", len(payload)) + payload
    a = b = 0
    for c in m: a = (a + c) & 0xFF; b = (b + a) & 0xFF
    return b"\xb5\x62" + m + bytes([a, b])

def usb_vid(dev):
    """The USB vendor id behind a tty (/sys/class/tty/ttyUSB0/device/... up to the USB device)."""
    try: p = (SYS_TTY / Path(dev).name / "device").resolve()
    except OSError: return ""
    for d in [p, *p.parents][:6]:
        try: return (d / "idVendor").read_text().strip()
        except OSError: continue
    return ""

class Gpsd:
    """gpsd's JSON port, watching with raw packets too (to see the receiver's answers)."""
    def __init__(self):
        host, port = GPSD.rsplit(":", 1)
        self.s = socket.create_connection((host, int(port)), timeout=5)
        self.s.sendall(b'?WATCH={"enable":true,"json":true,"raw":1}\n')
        self.buf = b""
    def lines(self, seconds):
        end = time.monotonic() + seconds        # (not the clock: hu-gps-time.py sets it hours forward right about now)
        while time.monotonic() < end:
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                yield line.decode(errors="replace").strip()
            self.s.settimeout(max(0.05, end - time.monotonic()))
            try: chunk = self.s.recv(4096)
            except socket.timeout: return
            if not chunk: return
            self.buf += chunk
    def close(self):
        try: self.s.close()
        except OSError: pass

def control(dev, data):
    """Send bytes to the receiver through gpsd's control socket. True when gpsd took it."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(5)
    try:
        s.connect(CONTROL)
        s.sendall(b"&" + dev.encode() + b"=" + data.hex().encode() + b"\n")
        reply = s.recv(64)
        if not reply.startswith(b"OK"): log("gpsd control socket said:", reply.decode(errors="replace").strip() or "nothing")
        return reply.startswith(b"OK")
    except OSError as e:
        log("gpsd control socket:", e); return False
    finally:
        s.close()

def direct(dev, data):
    """Write bytes straight to the receiver's port (root; gpsd keeps reading it). For a gpsd that won't
    pass commands on (seen with the Adafruit on the Miata: 'ERROR' from the control socket)."""
    try:
        fd = os.open(dev, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try: os.write(fd, data)
        finally: os.close(fd)
        return True
    except OSError as e:
        log("writing to", dev, e); return False

def send(dev, data):
    return control(dev, data) or direct(dev, data)

GNSS_IDS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 5: "QZSS", 6: "GLONASS"}
def systems_in_sky(g, seconds):
    """The satellite systems the receiver is tracking (gpsd SKY reports), or None if it didn't say."""
    seen = None
    for line in g.lines(seconds):
        if not line.startswith("{") or '"SKY"' not in line: continue
        try: m = json.loads(line)
        except ValueError: continue
        if m.get("class") != "SKY": continue
        sats = m.get("satellites") or []
        names = {GNSS_IDS.get(x.get("gnssid")) for x in sats if "gnssid" in x} - {None, "SBAS", "QZSS"}
        if names:
            seen = (seen or set()) | names
            if len(seen) >= 3: break
    return seen

def identify(g, dev):
    """(driver, subtype) once gpsd knows what the receiver is."""
    driver = sub = ""
    for line in g.lines(IDENTIFY_S):
        if not line.startswith("{"): continue
        try: m = json.loads(line)
        except ValueError: continue
        devs = m.get("devices", []) if m.get("class") == "DEVICES" else [m] if m.get("class") == "DEVICE" else []
        for d in devs:
            if d.get("path") == dev and d.get("driver"):
                driver, sub = d["driver"], " ".join(str(d.get(k, "")) for k in ("subtype", "subtype1"))
                if driver not in ("NMEA0183", "Unknown"): return driver, sub
    return driver, sub

def kind(driver, sub, vid):
    d = driver.lower()
    if "u-blox" in d or "ublox" in d or (vid == "1546" and not d.startswith("mtk")):
        hw = sub.split("HW ", 1)[1][:8] if "HW " in sub else ""
        pv = sub.split("PROTVER", 1)[1].lstrip(" =")[:2] if "PROTVER" in sub else ""
        newer = (hw[:4] == "0008" or hw[:4] > "0008") if len(hw) == 8 and hw.isdigit() else (pv.isdigit() and int(pv) >= 15)
        return "ublox8" if newer else "ublox7"
    if d.startswith("mtk") or vid == "10c4":
        return "mtk"
    return ""

def mtk_mode(g, dev):
    """What the receiver is set to ($PMTK355 -> $PMTK001,355,3,gps,glonass,galileo,...): e.g. "1,1,0", or None."""
    if not send(dev, nmea("PMTK355")): return None
    for line in g.lines(ACK_S):
        if line.startswith("$PMTK001,355,"):
            f = line.split("*")[0].split(",")[2:]
            if f and f[0] == "3" and len(f) >= 3 and all(x.isdigit() for x in f[1:]): return ",".join(f[1:4])
            return None
    return None

def mtk_antenna(g, dev):
    if not send(dev, nmea("PGCMD,33,1")): return None
    for line in g.lines(ACK_S):
        if line.startswith("$PGTOP,11,"):
            return ANTENNA.get(line.split("*")[0].split(",")[2])
    return None

def mtk_sbas(g, dev):
    """SBAS (WAAS) corrections on: "on", "sent" (no confirmation) or None (couldn't send)."""
    ok = []
    for body in ("PMTK313,1", "PMTK301,2"):
        if not send(dev, nmea(body)): return None
        cmd = body.split(",")[0][4:]
        for line in g.lines(ACK_S):
            if line.startswith(f"$PMTK001,{cmd},"):
                ok.append(line.split("*")[0].split(",")[2] == "3"); break
        else:
            ok.append(None)
    return "on" if all(ok) else "sent"

def sbas_wanted():
    try:
        return not any(l.strip() in ("SBAS_OFF=1", 'SBAS_OFF="1"') for l in HU_CONF.read_text().splitlines())
    except OSError:
        return True

def read_last():
    try: return json.loads(LAST.read_text())
    except (OSError, ValueError): return {}

def save_last(d):
    try:
        LAST.parent.mkdir(parents=True, exist_ok=True)
        tmp = LAST.with_suffix(".tmp"); tmp.write_text(json.dumps(d)); os.replace(tmp, LAST)
    except OSError as e:
        log("couldn't save", LAST, e)

def mtk_wanted_code(combo):
    return "1,{},{}".format(int("glonass" in combo), int("galileo" in combo))

def mtk(g, dev, want):
    """Satellite systems on an MTK receiver: (systems, note, how) - how: "kept" (already set: nothing sent) or "set"."""
    now = mtk_mode(g, dev); last = read_last()
    if now is not None and (now == mtk_wanted_code(want) or now == last.get("left")):
        on = ["gps"] + [n for n, b in zip(("glonass", "galileo"), now.split(",")[1:3]) if b == "1"]
        return on, ("" if now == mtk_wanted_code(want) else "as the receiver keeps it ({})".format(", ".join(NAMES[x] for x in on))), "kept", now
    got, note = mtk_set(g, dev, want)
    after = mtk_mode(g, dev)
    if after is not None: save_last({"asked": mtk_wanted_code(want), "left": after})
    return got, note, "set", now

def mtk_set(g, dev, want):
    tries = [want] + [w for w in (["gps", "glonass"], ["gps"]) if len(w) < len(want)]
    for combo in tries:
        body = "PMTK353,{},{},{},0,0".format(1, int("glonass" in combo), int("galileo" in combo))
        if not send(dev, nmea(body)): return None, "couldn't send the command"
        for line in g.lines(ACK_S):
            if line.startswith("$PMTK001,353,"):
                flag = line.split(",")[2].split("*")[0]
                if flag == "3": return combo, ""
                log(f"{body}: the receiver said {flag} (not supported)"); break
        else:
            return combo, "sent; the receiver didn't confirm"
    return ["gps"], "GPS only (an older GPS-only board)"

def ublox8(dev, want):
    on = lambda s: 0x01010001 if s in want else 0x01010000
    blocks = [(0, 8, 16, 0x01010001), (1, 1, 3, 0x01010001), (2, 4, 8, on("galileo")), (3, 8, 16, 0x01010000),
              (4, 0, 8, 0x03010000), (5, 0, 3, 0x05050001), (6, 8, 14, on("glonass"))]
    payload = struct.pack("<BBBB", 0, 0, 0xFF, len(blocks)) + b"".join(struct.pack("<BBBBI", g, r, m, 0, f) for g, r, m, f in blocks)
    if not send(dev, ubx(0x06, 0x3E, payload)): return None, "couldn't send the command"
    time.sleep(0.3)
    send(dev, ubx(0x06, 0x04, struct.pack("<HBB", 0x0000, 0x02, 0)))        # GNSS restart (hot) so it takes effect
    return want, ""

def set_rate(hz):
    """Track mode's fix rate on the receiver in use (/run/headunit-gps.json says which and what it is)."""
    try: res = json.loads(OUT.read_text())
    except (OSError, ValueError): log("rate: no receiver set up yet"); return 1
    dev, chip = res.get("device"), res.get("chip")
    if not dev: log("rate: no receiver"); return 1
    hz = 10 if hz >= 10 else 5 if hz >= 5 else 1
    if chip == "mtk":
        g = None
        if hz > 1:
            send(dev, nmea("PMTK251,115200")); time.sleep(0.3)
            try:                                              # gpsd follows the receiver to its new speed
                g = Gpsd(); g.s.sendall(('?DEVICE={"path":"%s","bps":115200}\n' % dev).encode())
                for _ in g.lines(3): pass
            except OSError as e: log("rate: gpsd:", e)
            send(dev, nmea("PMTK314,0,1,0,1,%d,%d,0,0,0,0,0,0,0,0,0,0,0,0,0" % (hz, hz)))
            send(dev, nmea("PMTK220,%d" % (1000 // hz))); send(dev, nmea("PMTK300,%d,0,0,0,0" % (1000 // hz)))
        else:
            send(dev, nmea("PMTK220,1000")); send(dev, nmea("PMTK300,1000,0,0,0,0")); send(dev, nmea("PMTK314,-1"))
        if g: g.close()
    elif chip in ("ublox7", "ublox8"):
        send(dev, ubx(0x06, 0x08, struct.pack("<HHH", 1000 // hz, 1, 1)))
    else:
        log(f"rate: {chip or 'unknown'} receiver: left as it is"); return 1
    res["rate"] = hz; write(res)
    return 0

def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--rate":
        try: sys.exit(set_rate(int(sys.argv[2])))
        except ValueError: sys.exit("rate: a number of fixes a second")
    if len(sys.argv) != 2: sys.exit(__doc__)
    dev = sys.argv[1] if sys.argv[1].startswith("/") else "/dev/" + sys.argv[1]
    want = wanted(); vid = usb_vid(dev)
    res = {"device": dev, "asked": [NAMES[s] for s in want], "at": int(time.time())}
    try:
        g = Gpsd()
    except OSError as e:
        res.update(ok=False, note=f"gpsd isn't answering: {e}"); write(res); return
    try:
        driver, sub = identify(g, dev)
        k = kind(driver, sub, vid)
        res.update(driver=driver, chip=k)
        if k == "mtk":
            got, note, how, was = mtk(g, dev, want); res.update(how=how, was=was)      # (was: its $PMTK355 answer)
            ant = mtk_antenna(g, dev)
            if ant: res["antenna"] = ant
            if sbas_wanted():
                sb = mtk_sbas(g, dev)
                if sb: res["sbas"] = sb
        elif k == "ublox8": got, note = ublox8(dev, want)
        elif k == "ublox7": got, note = ["gps"], "one system at a time"
        else: got, note = None, f"unknown receiver ({driver or 'not identified'}): left as it is"
        # what the receiver actually tracks settles it: no answer to the command (or none sent) but
        # GLONASS / Galileo satellites in its sky report means they're on
        if k in ("mtk", "ublox8") and (got is None or (note and res.get("how") != "kept")):
            sky = systems_in_sky(g, SKY_S)
            if sky:
                res["seen"] = sorted(sky)
                on = [s for s in want if NAMES[s] in sky]
                if got is None or len(on) >= len(got):
                    got, note = on, ("on (tracking " + ", ".join(sorted(sky)) + ")" if len(on) == len(want) else
                                     "tracking " + ", ".join(sorted(sky)) + " (not all asked for: the receiver didn't confirm)")
    finally:
        g.close()
    res.update(ok=got is not None, systems=[NAMES[s] for s in got or []], note=note)
    write(res)

def write(res):
    log("gps setup:", json.dumps(res))
    try:
        tmp = OUT.with_suffix(".tmp"); tmp.write_text(json.dumps(res)); os.chmod(tmp, 0o644); os.replace(tmp, OUT)
    except OSError as e:
        log("couldn't save", OUT, e)

if __name__ == "__main__":
    main()
