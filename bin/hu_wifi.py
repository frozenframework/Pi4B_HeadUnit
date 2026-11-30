#!/usr/bin/env python3
"""
Wi-Fi for Settings > Developer > Wi-Fi: what the head unit is connected to, the networks around, connect
to one (with its password), forget a saved one. Run as root by bin/hu-system.sh (NetworkManager only lets
the desktop session change networks; the bridge is a background service).

    hu_wifi.py status           -> {"device", "ssid", "signal", "ip", "radio"}
    hu_wifi.py scan             -> {"networks": [{ssid, signal, security, secure, enterprise, in_use, saved, name}], "saved": [...]}
    hu_wifi.py connect   < {"ssid": "...", "password": "...", "hidden": false}   (JSON on stdin)
    hu_wifi.py forget NAME

The password comes in on stdin, never as an argument (arguments show in `ps` and in sudo's log), and
goes to NetworkManager over D-Bus, never on a command line; NetworkManager keeps it in its root-only
connection file. A network that doesn't connect (wrong password, out of range) isn't kept.
"""
import json, re, subprocess, sys, time

NMCLI = "nmcli"
SSID_MAX = 32

def nm(*args, timeout=30):
    r = subprocess.run([NMCLI, *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0: raise RuntimeError((r.stderr or r.stdout).strip() or f"nmcli failed ({r.returncode})")
    return r.stdout

def split_terse(line):
    """nmcli -t fields: ':' separates, '\\:' is a colon inside a value."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc: cur += ch; esc = False
        elif ch == "\\": esc = True
        elif ch == ":": out.append(cur); cur = ""
        else: cur += ch
    out.append(cur); return out

def wifi_device():
    for line in nm("-t", "-f", "DEVICE,TYPE,STATE", "device").splitlines():
        f = split_terse(line)
        if len(f) >= 3 and f[1] == "wifi": return f[0], f[2]
    return None, None

def saved():
    """Saved Wi-Fi connections: [{name, ssid}]."""
    out = []
    for line in nm("-t", "-f", "NAME,TYPE", "connection", "show").splitlines():
        f = split_terse(line)
        if len(f) >= 2 and f[1] in ("802-11-wireless", "wifi"):
            try: ssid = nm("-g", "802-11-wireless.ssid", "connection", "show", f[0]).strip()
            except RuntimeError: ssid = f[0]
            out.append({"name": f[0], "ssid": ssid or f[0]})
    return out

def status():
    dev, state = wifi_device()
    res = {"device": dev, "state": state, "ssid": None, "signal": None, "ip": None,
           "radio": nm("radio", "wifi").strip() == "enabled"}
    if not dev: return res
    for line in nm("-t", "-f", "IN-USE,SSID,SIGNAL", "device", "wifi", "list", "--rescan", "no").splitlines():
        f = split_terse(line)
        if len(f) >= 3 and f[0] == "*": res.update(ssid=f[1], signal=int(f[2] or 0)); break
    for line in nm("-t", "-f", "IP4.ADDRESS", "device", "show", dev).splitlines():
        v = line.split(":", 1)[-1]
        if v: res["ip"] = v.split("/")[0]; break
    return res

def scan():
    nets = {}
    have = {s["ssid"]: s["name"] for s in saved()}
    for line in nm("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes", timeout=40).splitlines():
        f = split_terse(line)
        if len(f) < 4 or not f[1]: continue                     # (hidden networks: no name to show)
        sec = f[3].strip()
        n = {"ssid": f[1], "signal": int(f[2] or 0), "security": sec, "secure": bool(sec and sec != "--"),
             "enterprise": "802.1X" in sec, "in_use": f[0] == "*", "saved": f[1] in have, "name": have.get(f[1])}
        o = nets.get(f[1])
        if not o or n["in_use"] or (n["signal"] > o["signal"] and not o["in_use"]): nets[f[1]] = n
    return {"networks": sorted(nets.values(), key=lambda n: (not n["in_use"], not n["saved"], -n["signal"])),
            "saved": [s["name"] for s in saved()]}

def key_mgmt(security):
    s = (security or "").upper()
    if not s or s == "--": return None
    if "WPA3" in s and "WPA2" not in s and "WPA1" not in s: return "sae"     # WPA3 only
    if "WEP" in s: return "none"                                            # (WEP: key-mgmt none + a wep key)
    return "wpa-psk"

# ------------------------------------------------------------------ connecting: NetworkManager over D-Bus
class NMBus:
    """The few NetworkManager D-Bus calls needed to add a network with its password (jeepney)."""
    NM, PATH = "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"
    def __init__(self):
        from jeepney.io.blocking import open_dbus_connection
        self.conn = open_dbus_connection(bus="SYSTEM")
    def call(self, path, iface, method, sig=None, body=()):
        from jeepney import DBusAddress, new_method_call
        from jeepney.wrappers import unwrap_msg
        msg = new_method_call(DBusAddress(path, bus_name=self.NM, interface=iface), method, sig, body)
        return unwrap_msg(self.conn.send_and_get_reply(msg, timeout=30))
    def device(self, iface):
        return self.call(self.PATH, self.NM, "GetDeviceByIpIface", "s", (iface,))[0]
    def add_and_activate(self, settings, device):
        return self.call(self.PATH, self.NM, "AddAndActivateConnection", "a{sa{sv}}oo", (settings, device, "/"))
    def state(self, active):
        return self.call(active, "org.freedesktop.DBus.Properties", "Get", "ss", ("org.freedesktop.NetworkManager.Connection.Active", "State"))[0][1]
    def delete(self, conn_path):
        self.call(conn_path, "org.freedesktop.NetworkManager.Settings.Connection", "Delete")
    def close(self):
        try: self.conn.close()
        except Exception: pass

def nm_settings(ssid, password, security, hidden):
    s = {"connection": {"id": ("s", ssid), "type": ("s", "802-11-wireless"), "autoconnect": ("b", True)},
         "802-11-wireless": {"ssid": ("ay", ssid.encode()), "mode": ("s", "infrastructure"), "hidden": ("b", bool(hidden))},
         "ipv4": {"method": ("s", "auto")}, "ipv6": {"method": ("s", "auto")}}
    km = key_mgmt(security) if security is not None else ("wpa-psk" if password else None)
    if km == "none":
        s["802-11-wireless-security"] = {"key-mgmt": ("s", "none"), "wep-key0": ("s", password), "wep-key-type": ("u", 1)}
    elif km:
        s["802-11-wireless-security"] = {"key-mgmt": ("s", km), "psk": ("s", password)}
    return s

def connect(req, bus=None, wait=40, sleep=time.sleep):
    ssid = str(req.get("ssid") or ""); password = str(req.get("password") or ""); hidden = bool(req.get("hidden"))
    if not ssid or len(ssid.encode()) > SSID_MAX or re.search(r"[\x00-\x1f]", ssid): return {"ok": False, "error": "bad_ssid"}
    if password and not (8 <= len(password) <= 63 or len(password) in (5, 13)): return {"ok": False, "error": "bad_password"}
    known = next((s for s in saved() if s["ssid"] == ssid), None)
    if known and not password:                                  # saved before: just connect
        try: nm("connection", "up", "id", known["name"], timeout=60); return {"ok": True, "ssid": ssid, "saved": True}
        except RuntimeError: return {"ok": False, "error": "failed"}
    if known:                                                   # a new password for it: start over
        try: nm("connection", "delete", "id", known["name"])
        except RuntimeError: pass
    sec = None
    if not hidden:
        try: sec = next((n["security"] for n in scan()["networks"] if n["ssid"] == ssid), None)
        except RuntimeError: pass
        if sec is None: return {"ok": False, "error": "not_found"}
        if "802.1X" in sec: return {"ok": False, "error": "enterprise"}
        if key_mgmt(sec) and not password: return {"ok": False, "error": "need_password"}
    dev, _ = wifi_device()
    if not dev: return {"ok": False, "error": "no_wifi"}
    bus = bus or NMBus()
    try:
        conn_path, active = bus.add_and_activate(nm_settings(ssid, password, sec, hidden), bus.device(dev))[:2]
        for _ in range(int(wait)):
            st = bus.state(active)
            if st == 2: return {"ok": True, "ssid": ssid}               # activated
            if st in (3, 4): break                                      # deactivating / deactivated: it didn't take
            sleep(1)
        try: bus.delete(conn_path)                                     # not kept: a wrong password would keep retrying
        except Exception: pass
        return {"ok": False, "error": "failed"}
    except Exception as e:
        return {"ok": False, "error": "failed", "detail": str(e)[:160]}
    finally:
        bus.close()

def forget(name):
    if not any(s["name"] == name for s in saved()): return {"ok": False, "error": "not_saved"}
    nm("connection", "delete", "id", name); return {"ok": True}

def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        if cmd == "status": out = status()
        elif cmd == "scan": out = scan()
        elif cmd == "connect": out = connect(json.loads(sys.stdin.read() or "{}"))
        elif cmd == "forget" and len(argv) == 3: out = forget(argv[2])
        else: out = {"ok": False, "error": "usage"}
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as e:
        out = {"ok": False, "error": "nmcli", "detail": str(e)[:160]}
    print(json.dumps(out))

if __name__ == "__main__":
    main(sys.argv)
