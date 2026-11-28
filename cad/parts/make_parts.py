"""
Reference STEP models of the bought parts in the head unit (docs/Pi_HeadUnit_Parts_List.xlsx), for laying
out brackets, the Pi tray and wiring room in Inventor / Fusion / FreeCAD.

!! These are ENVELOPE models built from published outside dimensions (see PARTS_NOTES.txt for every
!! number's source and what was assumed). Good for clearances and placement; NOT for exact hole
!! positions. Measure your part with calipers and edit the numbers below if something has to fit tight.

Units: mm. Every part sits on Z = 0 (its base on the XY plane), centered on X and Y unless noted.
The CarPiHAT also has the maker's own STEP (vendor/CarPiHAT.step, not in git: see PARTS_NOTES.txt).

Run:  pip install cadquery  &&  python cad/parts/make_parts.py        -> cad/parts/step/*.step
"""
import math, sys
from pathlib import Path
import cadquery as cq

OUT = Path(__file__).resolve().parent / "step"

# ------------------------------------------------------------------ small helpers
def box(x, y, z, at=(0, 0, 0), r=0.0):
    """A box x by y by z with its base center at `at` (vertical edges rounded r)."""
    b = cq.Workplane("XY").box(x, y, z, centered=(True, True, False))
    if r > 0: b = b.edges("|Z").fillet(min(r, x / 2 - 0.01, y / 2 - 0.01))
    return b.translate(at)

def cyl(d, h, at=(0, 0, 0), axis="Z"):
    """A cylinder of diameter d, length h, starting at `at` and running along +axis."""
    plane = {"Z": "XY", "X": "YZ", "Y": "XZ"}[axis]
    c = cq.Workplane(plane).circle(d / 2).extrude(h)
    if axis == "Y": c = c.mirror("XZ")                  # (XZ extrudes toward -Y)
    return c.translate(at)

def hexprism(af, h, at=(0, 0, 0), axis="X"):
    """A hex nut shape, af across flats, length h along +axis."""
    plane = {"Z": "XY", "X": "YZ", "Y": "XZ"}[axis]
    return cq.Workplane(plane).polygon(6, af / math.cos(math.radians(30))).extrude(h).translate(at)

def usb_a_plug(at, toward="+X", body=(10.0, 16.0, 8.0)):
    """USB-A male plug: overmold `body` (length, width, height) then the 12 x 4.5 x 12 mm metal shell,
    pointing `toward`; `at` = where the overmold starts (center of its back face, at its mid-height)."""
    bl, bw, bh = body
    p = box(bl, bw, bh, at=(bl / 2, 0, -bh / 2), r=1.5).union(box(12.0, 12.0, 4.5, at=(bl + 6.0, 0, -2.25)))
    if toward == "-X": p = p.mirror("YZ")
    return p.translate(at)

def rca_jack(at, axis="Y", sign=1):
    """RCA (phono) socket sticking out of a panel: 8.3 mm shell, 9 mm long."""
    j = cyl(8.3, 9.0, axis=axis).cut(cyl(3.6, 9.0, axis=axis))
    if sign < 0: j = j.mirror({"Y": "XZ", "X": "YZ", "Z": "XY"}[axis])
    return j.translate(at)

def save(name, shape):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.step"
    cq.exporters.export(shape, str(path))
    bb = shape.val().BoundingBox()
    print(f"{path.name:44s} {bb.xlen:7.1f} x {bb.ylen:6.1f} x {bb.zlen:5.1f} mm")
    return path

PARTS = {}
def part(fn): PARTS[fn.__name__] = fn; return fn

# ------------------------------------------------------------------ 1. Carlinkit CPC200-CCPA
CCPA_ENVELOPE = (185.0, 42.0, 13.0)     # published "product size" (dongle + its USB lead + plug)
CCPA_BODY_L = 78.0                      # ASSUMED split of the 185 mm: body / lead / plug
@part
def carlinkit_cpc200_ccpa():
    L, W, H = CCPA_ENVELOPE
    plug_l = 10.0 + 12.0
    lead_l = L - CCPA_BODY_L - plug_l
    x0 = -L / 2
    body = box(CCPA_BODY_L, W, H, at=(x0 + CCPA_BODY_L / 2, 0, 0), r=6.0).edges(">Z").fillet(2.0)
    lead = cyl(4.0, lead_l + 1.0, at=(x0 + CCPA_BODY_L - 0.5, 0, H / 2), axis="X")
    strain = cyl(7.0, 8.0, at=(x0 + CCPA_BODY_L - 0.5, 0, H / 2), axis="X")
    plug = usb_a_plug((x0 + CCPA_BODY_L + lead_l, 0, H / 2), body=(10.0, 16.0, 8.0))
    led = cyl(2.0, 0.4, at=(x0 + 12.0, 0, H - 0.4))
    return body.union(lead).union(strain).union(plug).cut(led)

# ------------------------------------------------------------------ 2. CarPiHAT (envelope)
@part
def carpihat_envelope():
    """Simplified: the official STEP (vendor/CarPiHAT.step) has the real parts. HAT 65 x 56, holes on the
    Pi's 58 x 49 grid, 2 x 20 header underneath down to the Pi's header (Z = 0), 19.4 mm overall (as in
    the official STEP). Connector positions approximate."""
    pcb = box(65.0, 56.0, 1.6, at=(0, 0, 11.0), r=3.0)
    for sx in (-29.0, 29.0):
        for sy in (-24.5, 24.5):
            pcb = pcb.cut(cyl(2.75, 1.6, at=(sx, sy, 11.0)))
    header = box(51.0, 5.0, 11.0, at=(0, 24.5 - 0.0, 0))                 # female header down to the Pi (to Z=0)
    parts = box(56.0, 40.0, 5.0, at=(2.0, 0.0, 12.6))                    # buck converter, opto, CAN parts
    conns = [box(10.0, 12.6, 6.8, at=(-27.0 + i * 13.0, -21.7, 12.6)) for i in range(3)]   # Molex Nano-Fit headers on the edge
    out = pcb.union(header).union(parts)
    for c in conns: out = out.union(c)
    return out

# ------------------------------------------------------------------ 3. Behringer UCA202
@part
def behringer_uca202():
    """88 W x 60 D x 22 H (Behringer spec). Back face (-Y): 2 x RCA in, 2 x RCA out, optical out;
    front (+Y): 3.5 mm phones jack + level knob + monitor switch; USB lead out of the left side."""
    W, D, H = 88.0, 60.0, 22.0
    body = box(W, D, H, r=5.0).edges(">Z").fillet(3.0)
    out = body
    for i, x in enumerate((-30.0, -19.0, -6.0, 5.0)):                     # IN L/R, OUT L/R
        out = out.union(rca_jack((x, -D / 2, H / 2), axis="Y", sign=-1))
    out = out.union(box(10.0, 4.0, 9.0, at=(24.0, -D / 2 - 2.0 + 0.01, H / 2 - 4.5)))   # Toslink
    out = out.cut(cyl(3.5, 6.0, at=(-20.0, D / 2 - 6.0, H / 2), axis="Y"))             # phones jack hole
    out = out.union(cyl(12.0, 6.0, at=(0.0, D / 2 - 0.01, H / 2), axis="Y"))          # level knob
    out = out.union(box(6.0, 2.5, 4.0, at=(22.0, D / 2 + 1.25, H / 2 - 2.0)))          # monitor switch
    out = out.union(cyl(4.0, 30.0, at=(-W / 2 - 29.5, -15.0, H / 2), axis="X"))      # USB lead (stub)
    return out

# ------------------------------------------------------------------ 4. BOSS Audio R1002
@part
def boss_r1002():
    """9 x 5.25 x 2 in (228.6 x 133.4 x 50.8 mm, retailer spec). Long axis = X. Power + speaker terminals
    on the +X end, RCA inputs / gain / bass on the -X end (the usual Riot layout); finned top."""
    L, W, H = 228.6, 133.4, 50.8
    cap = 12.0
    core = box(L - 2 * cap, W - 6.0, H - 4.0, r=4.0)
    for i in range(9):                                                   # heatsink grooves on top
        y = -W / 2 + 18.0 + i * (W - 36.0) / 8
        core = core.cut(box(L - 2 * cap, 3.0, 4.0, at=(0, y, H - 8.0)))
    caps = [box(cap, W, H, at=(s * (L / 2 - cap / 2), 0, 0), r=6.0) for s in (-1, 1)]
    out = core
    for c in caps: out = out.union(c)
    for s in (-1, 1):                                                    # mounting tabs with slots
        for sy in (-1, 1):
            tab = box(cap, 14.0, 4.0, at=(s * (L / 2 - cap / 2), sy * (W / 2 + 7.0 - 0.01), 0))
            out = out.union(tab.cut(cyl(5.0, 4.0, at=(s * (L / 2 - cap / 2), sy * (W / 2 + 7.0), 0))))
    for i in range(7):                                                   # +X: B+ REM GND, L+ L- R+ R-
        y = -W / 2 + 22.0 + i * 15.0
        out = out.union(box(8.0, 11.0, 14.0, at=(L / 2 + 4.0 - 0.01, y, 14.0)))
    for y in (-30.0, -15.0):                                             # -X: RCA in L/R
        out = out.union(rca_jack((-L / 2, y, H / 2), axis="X", sign=-1))
    for y in (10.0, 30.0):                                               # gain, bass knobs
        out = out.union(cyl(8.0, 5.0, at=(-L / 2 - 4.99, y, H / 2), axis="X"))
    return out

# ------------------------------------------------------------------ 5. 12 V -> 5 V 3 A step-down (generic)
@part
def buck_12v_5v_3a():
    """Generic potted car converter (the kind sold as "12V to 5V 3A 15W"): 46 x 27 x 14 mm body, a flange
    with two 3.5 mm screw slots (60 mm overall), 4 wires out of one end."""
    L, W, H = 46.0, 27.0, 14.0
    body = box(L, W, H, r=2.0).edges(">Z").fillet(1.5)
    flange = box(L + 14.0, W, 2.5, r=3.0)
    for s in (-1, 1):
        flange = flange.cut(box(5.0, 3.5, 2.5, at=(s * (L / 2 + 4.0), 0, 0), r=1.7))
    out = body.union(flange)
    for i, y in enumerate((-7.5, -2.5, 2.5, 7.5)):                       # IN+ IN- OUT+ OUT- leads (stubs)
        out = out.union(cyl(2.6, 25.0, at=(L / 2 - 0.5, y, 5.0), axis="X"))
    return out

# ------------------------------------------------------------------ 6. Adafruit Mini USB Microphone (3367)
@part
def adafruit_3367_mini_usb_mic():
    """22.2 x 18.3 x 7.0 mm overall (Adafruit). Body + USB-A plug along X; mic hole on top."""
    L, W, H = 22.2, 18.3, 7.0
    shell = 12.0
    bl = L - shell
    body = box(bl, W, H, at=(-L / 2 + bl / 2, 0, 0), r=2.0).edges(">Z or <Z").fillet(1.0)
    plug = box(shell, 12.0, 4.5, at=(-L / 2 + bl + shell / 2 - 0.01, 0, H / 2 - 2.25))
    hole = cyl(1.5, 1.0, at=(-L / 2 + bl / 2, 0, H - 1.0))
    return body.union(plug).cut(hole)

# ------------------------------------------------------------------ 7. Anker 4-port USB hub
@part
def anker_4port_hub():
    """Anker Ultra Slim 4-Port (A7516, 0.75 ft): 103 x 30 x 10 mm. Four USB-A sockets along the +Y long
    edge, the upstream lead out of the -X end, the 5 V DC input on the +X end (ASSUMED: see notes)."""
    L, W, H = 103.0, 30.0, 10.0
    body = box(L, W, H, r=4.0).edges(">Z or <Z").fillet(1.5)
    for i in range(4):
        x = -L / 2 + 17.0 + i * 23.0
        body = body.cut(box(13.1, 8.0, 5.1, at=(x, W / 2 - 4.0 + 0.01, H / 2 - 2.55)))
    body = body.cut(box(4.0, 9.0, 3.4, at=(L / 2 - 2.0 + 0.01, 0, H / 2 - 1.7)))    # 5 V input
    lead = cyl(4.2, 40.0, at=(-L / 2 - 39.5, 0, H / 2), axis="X")
    return body.union(lead)

# ------------------------------------------------------------------ 8. Pi 4 aluminum armor case, dual fan
@part
def pi4_armor_case_dual_fan():
    """Armor-style case, 100 x 72 x 35 mm (PiShop spec). The Pi 4 (85 x 56) sits centered; port openings
    follow the Pi 4 mechanical drawing: USB / Ethernet out of the +X end, USB-C / 2 x micro-HDMI / audio
    out of the -Y side, microSD at the -X end. Two 25 mm fans on top."""
    L, W, H = 100.0, 72.0, 35.0
    body = box(L, W, H, r=5.0)
    for i in range(10):                                                  # fins (grooves) on top
        y = -W / 2 + 8.0 + i * (W - 16.0) / 9
        body = body.cut(box(L - 14.0, 2.5, 5.0, at=(0, y, H - 5.0)))
    for x in (-20.0, 20.0):                                              # 2510 fans
        body = body.cut(cyl(23.0, 8.0, at=(x, 0, H - 8.0)))
        body = body.union(cyl(10.0, 3.0, at=(x, 0, H - 8.0)))
    px0, py0, pz = -42.5, -28.0, 4.0                                     # Pi board corner (in case coords), board top
    def P(x, y): return (px0 + x, py0 + y)
    for y, w in ((9.0, 15.0), (27.0, 15.0), (45.75, 17.0)):              # USB 3, USB 2, Ethernet (+X end)
        body = body.cut(box(10.0, w, 15.0 if w == 15.0 else 14.0, at=(L / 2 - 5.0 + 0.01, P(0, y)[1], pz + 1.0)))
    for x, w, h in ((3.5 + 7.7, 10.0, 5.0), (3.5 + 7.7 + 14.8, 8.5, 4.5), (3.5 + 7.7 + 14.8 + 13.5, 8.5, 4.5), (3.5 + 7.7 + 14.8 + 13.5 + 7 + 7.5, 7.0, 7.0)):
        body = body.cut(box(w, 10.0, h, at=(P(x, 0)[0], -W / 2 + 5.0 - 0.01, pz + 1.0)))
    body = body.cut(box(10.0, 13.0, 3.0, at=(-L / 2 + 5.0 - 0.01, P(0, 28.0)[1], pz - 3.0)))   # microSD slot
    return body

# ------------------------------------------------------------------ 9. Adafruit Ultimate GPS GNSS with USB (4279)
@part
def adafruit_4279_ultimate_gps_usb():
    """40.8 x 25.3 x 10.8 mm overall (Adafruit). PCB 1.6 mm with 4 mounting holes; PA1616D module + patch
    antenna on top; CR1220 holder underneath; USB-C on the -X end, u.FL near the +X end. The PCB's
    underside sits at Z = 4.2 (the battery holder below it reaches Z = 0)."""
    L, W, H = 40.8, 25.3, 10.8
    zb = 4.2
    pcb = box(L, W, 1.6, at=(0, 0, zb), r=2.5)
    for sx in (-1, 1):
        for sy in (-1, 1):
            pcb = pcb.cut(cyl(2.5, 1.6, at=(sx * (L / 2 - 2.54), sy * (W / 2 - 2.54), zb)))
    top = zb + 1.6
    module = box(16.0, 16.0, H - top, at=(2.0, 0, top))                  # module + 15 x 15 patch
    usbc = box(7.4, 9.0, 3.2, at=(-L / 2 + 3.7, 0, top))
    ufl = box(3.0, 3.0, 1.25, at=(L / 2 - 4.5, W / 2 - 5.0, top))
    led = box(1.6, 0.8, 0.6, at=(-8.0, 8.0, top))
    holder = cyl(15.5, zb, at=(2.0, 0, 0))
    return pcb.union(module).union(usbc).union(ufl).union(led).union(holder)

# ------------------------------------------------------------------ 10. RTL-SDR Blog V4 (dongle only)
RTLSDR_BODY = (68.0, 25.5, 12.0)        # ASSUMED (not published): aluminium enclosure, connectors excluded
@part
def rtl_sdr_blog_v4():
    """Aluminium body (size ASSUMED, see notes); SMA female jack on the -X end, USB-A male plug on +X;
    bias-tee LED hole on top."""
    L, W, H = RTLSDR_BODY
    body = box(L, W, H, r=3.0)
    body = body.cut(cyl(2.0, 1.0, at=(-L / 2 + 10.0, 0, H - 1.0)))
    sma_hex = hexprism(8.0, 2.0, at=(-L / 2 - 2.0, 0, H / 2), axis="X")
    sma = cyl(6.35, 8.0, at=(-L / 2 - 9.5, 0, H / 2), axis="X").cut(cyl(4.6, 8.0, at=(-L / 2 - 9.5, 0, H / 2), axis="X"))
    pin = cyl(1.2, 7.0, at=(-L / 2 - 8.5, 0, H / 2), axis="X")
    plug = box(12.0, 12.0, 4.5, at=(L / 2 + 6.0 - 0.01, 0, H / 2 - 2.25))
    return body.union(sma_hex).union(sma).union(pin).union(plug)

# ------------------------------------------------------------------ 11. Motorola female -> SMA male adapter (generic)
@part
def motorola_f_to_sma_m_adapter():
    """Generic straight adapter along X: Motorola (car-radio) female jack at -X (accepts the ~8 mm sleeve of
    a Motorola antenna plug), knurled body, SMA male coupling nut (5/16 in hex) at +X. Base on Z = 0."""
    r = 6.0                                                             # axis height (the 12 mm body sits on Z = 0)
    jack = cyl(12.0, 16.0, at=(-20.0, 0, r), axis="X").cut(cyl(8.3, 14.0, at=(-20.0, 0, r), axis="X"))
    socket = cyl(3.2, 12.0, at=(-18.0, 0, r), axis="X").cut(cyl(1.6, 12.0, at=(-18.0, 0, r), axis="X"))
    grip = hexprism(11.0, 6.0, at=(-4.0, 0, r), axis="X")
    neck = cyl(7.0, 4.0, at=(2.0, 0, r), axis="X")
    nut = hexprism(7.94, 7.0, at=(6.0, 0, r), axis="X").cut(cyl(5.4, 7.0, at=(6.0, 0, r), axis="X"))
    pin = cyl(0.9, 6.0, at=(6.0, 0, r), axis="X")
    return jack.union(socket).union(grip).union(neck).union(nut).union(pin)

# ------------------------------------------------------------------ 12 / 13. chenyang 20-pin FPC HDMI plugs, 90 deg up
# The two ends of a flat (ribbon) HDMI cable: each plug sits on a small board with a 20-pin, 0.5 mm FPC
# socket; "up angled" = the ribbon leaves at 90 deg to the plug, out of the plug's top (broad) face.
# Overall sizes from the same design sold by Adafruit (DIY HDMI Cable Parts, right-angle versions):
# HDMI 19.0 x 17.0 x 15.0 mm (3550), Micro HDMI 17.5 x 15.0 x 14.5 mm (3557). Layout ASSUMED: plug toward
# +Y, the board standing up behind it (X wide, Z tall), the FPC socket in its top edge, ribbon going +Z.
FPC_W = 12.0                                 # 20-pin 0.5 mm FPC ribbon width (ASSUMED ~12 mm)
def _hdmi_up(overall, shell, plug_len, plug_z):
    W, L, H = overall
    sw, sh = shell
    body_l = L - plug_len
    body = box(W, body_l, H, at=(0, body_l / 2, 0), r=1.0)
    zif = box(FPC_W + 3.0, 4.0, 2.2, at=(0, body_l / 2, H - 0.01))             # the FPC socket's latch on top
    slot = box(FPC_W + 0.4, 0.6, 2.2, at=(0, body_l / 2, H - 0.01))
    shell_ = (cq.Workplane("XZ").rect(sw, sh).extrude(-plug_len).edges("|Y").chamfer(min(1.0, sh / 3))
              .translate((0, body_l, plug_z + sh / 2)))
    tongue = box(sw - 2.0, plug_len - 1.0, sh * 0.35, at=(0, body_l + (plug_len - 1.0) / 2 + 1.0, plug_z + sh * 0.32))
    ribbon = box(FPC_W, 0.3, 12.0, at=(0, body_l / 2, H + 2.2 - 0.01))              # a ribbon stub: which way it leaves
    return body.union(zif).cut(slot).union(shell_.cut(tongue)).union(ribbon)

@part
def chenyang_fpc20_hdmi_a_up90():
    """chenyang FPC 20-pin HDMI (Type A) male, 90 deg up angled (Amazon B0C6MFXFMQ): the screen end."""
    return _hdmi_up((19.0, 17.0, 15.0), (14.0, 4.5), 9.5, 2.0)

@part
def chenyang_fpc20_micro_hdmi_up90():
    """chenyang FPC 20-pin Micro HDMI (Type D) male, 90 deg up angled (Amazon B01LYO4IFO): the Pi 4 end."""
    return _hdmi_up((17.5, 15.0, 14.5), (6.4, 2.8), 7.5, 2.0)

if __name__ == "__main__":
    want = sys.argv[1:] or list(PARTS)
    for name in want:
        save(name, PARTS[name]())
