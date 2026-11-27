"""
Everything BlueZ knows (adapters, devices and their properties): org.freedesktop.DBus.ObjectManager
GetManagedObjects on the system bus, in busctl --json's shape ({path: {interface: {property: {"data": v}}}}).

Why not just `busctl --json=short call ... GetManagedObjects`: busctl can't write a D-Bus dictionary with
number keys as JSON, and BlueZ has those - ManufacturerData (a{qv}) - for any device that advertises it
(iPhones, watches, earbuds, most things nearby after a Bluetooth scan). busctl then fails with "Failed to
create new json object: Invalid argument" for the whole answer, so after Settings > Sound > Find devices
nothing Bluetooth worked any more (seen on the Miata, 1.2.54). So:
  1. jeepney (pure Python D-Bus, python3-jeepney), which handles every D-Bus type;
  2. busctl --json (fine while no device has such a dictionary);
  3. bluetoothctl's text (devices, info, show), the slow last resort.
"""
import json, re, subprocess

SIG = re.compile(r"[abynqiuxtdsogvh{}()]+")
def _plain(v):
    """A jeepney value as plain JSON-able Python: variants (signature, value) unwrapped, bytes as lists,
    number keys as text."""
    if isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str) and SIG.fullmatch(v[0]):
        return _plain(v[1])
    if isinstance(v, (bytes, bytearray)): return list(v)
    if isinstance(v, dict): return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)): return [_plain(x) for x in v]
    return v

def via_jeepney(bus="SYSTEM"):
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg
    conn = open_dbus_connection(bus=bus)
    try:
        addr = DBusAddress("/", bus_name="org.bluez", interface="org.freedesktop.DBus.ObjectManager")
        objs = unwrap_msg(conn.send_and_get_reply(new_method_call(addr, "GetManagedObjects"), timeout=15))[0]
    finally:
        conn.close()
    return {path: {iface: {k: {"data": _plain(v)} for k, v in props.items()} for iface, props in ifaces.items()}
            for path, ifaces in objs.items()}

def via_busctl(busctl="busctl", run=subprocess.run):
    r = run([busctl, "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
            capture_output=True, text=True, timeout=30)
    if r.returncode != 0: raise RuntimeError((r.stderr or r.stdout).strip() or f"busctl failed ({r.returncode})")
    return json.loads(r.stdout)["data"][0]

INFO = {"Name": "Name", "Alias": "Alias", "Icon": "Icon", "Paired": "Paired", "Connected": "Connected", "Trusted": "Trusted",
        "Class": "Class", "RSSI": "RSSI", "Appearance": "Appearance"}
def via_bluetoothctl(bluetoothctl="bluetoothctl", run=subprocess.run):
    def out(*a): return run([bluetoothctl, *a], capture_output=True, text=True, timeout=15).stdout
    objs = {}
    show = out("show")
    m = re.search(r"Controller ([0-9A-F:]{17})", show)
    if m:
        objs["/org/bluez/hci0"] = {"org.bluez.Adapter1": {"Address": {"data": m.group(1)},
                                                          "Powered": {"data": bool(re.search(r"Powered: yes", show))}}}
    for mac in re.findall(r"^Device ([0-9A-F:]{17})", out("devices"), re.M):
        info, props = out("info", mac), {"Address": {"data": mac}, "UUIDs": {"data": []}}
        if "Device " + mac not in info: continue                      # (gone between the two questions)
        for line in info.splitlines():
            k, _, v = line.strip().partition(": ")
            if k in INFO:
                v = v.strip()
                if v in ("yes", "no"): val = v == "yes"
                elif k in ("Class", "Appearance"):
                    m = re.match(r"0x[0-9a-fA-F]+", v); val = int(m.group(0), 16) if m else None
                elif k == "RSSI":                                      # "-60" or "0xffffffc4 (-60)"
                    m = re.search(r"\((-?\d+)\)", v) or re.fullmatch(r"(-?\d+)", v); val = int(m.group(1)) if m else None
                else: val = v
                if val is None: continue
                props[INFO[k]] = {"data": val}
            elif k == "UUID":
                u = re.search(r"\(([0-9a-f-]{36})\)", v)
                if u: props["UUIDs"]["data"].append(u.group(1))
        objs["/org/bluez/hci0/dev_" + mac.replace(":", "_")] = {"org.bluez.Device1": props}
    return objs

def managed_objects(busctl="busctl", run=subprocess.run, bluetoothctl="bluetoothctl", jeepney=True):
    errors = []
    for how in ((via_jeepney,) if jeepney else ()) + (lambda: via_busctl(busctl, run), lambda: via_bluetoothctl(bluetoothctl, run)):
        try:
            objs = how()
            if objs or how is not via_jeepney: return objs
        except Exception as e:                       # (no jeepney, no system bus here, busctl's JSON problem...)
            errors.append(str(e))
    raise RuntimeError("; ".join(errors) or "no answer from BlueZ")
