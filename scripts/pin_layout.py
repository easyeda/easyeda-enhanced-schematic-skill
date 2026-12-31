"""Pin-anchored schematic compiler. All circuit choices belong in the user's job file."""

import re
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path

from part_roles import is_rc
from rc_review import (
    MAX_BODY_GAP,
    MAX_DETOUR,
    MAX_WIRE,
    Page,
    distance,
    envelope_gap,
    xy,
)
from schematic import decode

INK = "#153955"
BLUE = "#105A8A"
ACC = "#076D6E"
WIRE = "#087A48"
BG = "#EAF2F6"
FRAME = "#87A6B7"
LIGHT = "#B5CBD6"
GRAY = "#456177"
RED = "#A32628"
LABEL = "#164D88"
WHITE = "#FFFFFF"
OUT = {"L": (-1, 0), "R": (1, 0), "T": (0, -1), "B": (0, 1)}
OPP = {"L": "R", "R": "L", "T": "B", "B": "T"}
DIR = {0: "L", 90: "B", 180: "R", 270: "T"}
TEMPLATE = ("parts", "ports", "wires", "texts", "rects", "lines", "circles", "nc")


def check(ok, detail):
    if not ok:
        raise ValueError(str(detail))


def ceil5(n):
    return int(ceil(n / 5)) * 5


def snap(n):
    return int(round(n / 5)) * 5


def length(s, size):
    return ceil(
        size
        * sum(
            1.06
            if ord(c) >= 600
            else 0.32
            if c in " .Iilt1:|'"
            else 0.92
            if c in "W@%MΩ"
            else 0.69
            if c.isupper()
            else 0.60
            for c in str(s)
        )
    )


def turn(p, a):
    x, y = p
    for _ in range((a % 360) // 90):
        x, y = y, -x
    return x, y


def boxrotate(box, a):
    x, y, u, v = box
    x, y = turn((x, y), a)
    u, v = turn((u, v), a)
    return min(x, u), min(y, v), max(x, u), max(y, v)


def netname(s):
    if s is None or s in ("NC", "-"):
        return None
    check(
        isinstance(s, str) and s.strip() == s and 0 < len(s) <= 48 and "\n" not in s,
        "Invalid net name " + str(s),
    )
    return s


def load_json(path):
    return decode(Path(path).read_bytes())


def bounds(items):
    return (
        min(x for x, y in items),
        min(y for x, y in items),
        max(x for x, y in items),
        max(y for x, y in items),
    )


def pxy(p, dx, dy):
    return [p[0] + dx, p[1] + dy, *p[2:]] if isinstance(p, (tuple, list)) else p


def shift(k, row, x, y):
    r = list(row)
    if k == "parts":
        r[2] += x
        r[3] += y
        r[6] = pxy(r[6], x, y)
        r[7] = pxy(r[7], x, y)
    elif k == "wires":
        r[1] = [pxy(p, x, y) for p in r[1]]
        r[2] = pxy(r[2], x, y)
    elif k == "ports":
        r[1] += x
        r[2] += y
        r[5] = pxy(r[5], x, y)
    elif k in ("circles", "rects"):
        r[0] += x
        r[1] += y
        if k == "rects":
            r[2] += x
            r[3] += y
    elif k == "lines":
        r[0] = [pxy(p, x, y) for p in r[0]]
    elif k == "texts":
        r[1] += x
        r[2] += y
    return r


class Canvas:
    def __init__(self):
        self.rows = {k: [] for k in TEMPLATE}
        self.points = []
        self.spans = []

    def size(self):
        x, y, a, b = bounds(self.points)
        return ceil5(a - x), ceil5(b - y)

    def dot(self, x, y, r=1):
        self.box((x - r, y - r, x + r, y + r))

    def box(self, b):
        self.points.extend(((b[0], b[1]), (b[2], b[3])))
        self.spans.append(b)

    def incl(self, s, p):
        if not p or not s:
            return
        x, y, align, size = p[:4]
        angle = p[6] if len(p) > 6 else 0
        w = length(s, size) + 2
        if size in (8.15, 8.2) and str(s).isascii() and not any(x in str(s) for x in ("W", "M")):
            w = ceil(w * 0.817)
        elif size == 8.15 or size == 8.2:
            w = ceil(w * 0.84)
        l = {"L": 0, "R": -w, "C": -w / 2}[align]
        a, b, c, d = boxrotate((l, -size * 0.53, l + w, size * 0.53), angle)
        self.box([x + a, y + b, x + c, y + d])

    def paste(self, child, x, y):
        for k, rows in child.rows.items():
            self.rows[k].extend(shift(k, r, x, y) for r in rows)
        self.points.extend((a + x, b + y) for a, b in child.points)
        self.spans.extend((a + x, b + y, d + x, e + y) for a, b, d, e in child.spans)

    def text(self, x, y, s, size=10, align="L", color=INK, b=False):
        if s:
            p = [x, y, align, size, color, b]
            self.rows["texts"].append([str(s), *p])
            self.incl(str(s), p)

    def line(self, x, y, u, v, color=FRAME, w=0.8):
        # Narrow graphic rectangles keep the sheet fully inspectable.
        check(x == u or y == v, "Non-orthogonal border")
        self.rect(
            min(x, u),
            min(y, v),
            max(x, u) + (0.4 if x == u else 0),
            max(y, v) + (0.4 if y == v else 0),
            color,
            max(0.1, w - 0.4),
            color,
        )

    def rect(self, x, y, u, v, color=FRAME, w=0.8, fill=None):
        self.rows["rects"].append([x, y, u, v, color, w, fill])

    def wire(self, net, *points, label=False):
        seq = []
        for p in points:
            if seq and p == seq[-1]:
                continue
            if seq:
                a, b = seq[-1]
                check(a == p[0] or b == p[1], f"Diagonal wire {net}: {seq[-1]} to {p}")
                self.box([min(a, p[0]) - 1, min(b, p[1]) - 1, max(a, p[0]) + 1, max(b, p[1]) + 1])
            seq.append(p)
        check(len(seq) >= 2, "Zero-length wire " + str(net))
        self.rows["wires"].append([net if label else "", seq, label, WIRE, 1])
        self.incl(net, label)

    def marker(self, name, p, side, kind, sz=9.4):
        x, y = p
        dx, dy = OUT[side]
        if kind == "ground":
            label = False
        else:
            sep = 11 if kind == "power" else 4 if sz < 9 else 6
            label = [
                x + dx * sep,
                y + dy * sep,
                "L" if side in ("T", "R") else "R",
                sz,
                RED if kind == "power" else LABEL,
                kind == "power",
                90 if dy else 0,
            ]
        self.rows["ports"].append([name, x, y, {"T": "U", "B": "D"}.get(side, side), kind, label])
        self.incl(name, label)
        s = 2 if kind == "port" else 8 if kind == "ground" else 7
        dep = 3 if kind == "port" else 14 if kind == "ground" else 8
        self.box(
            (
                x + min(dx * dep, 0) - abs(dy) * s,
                y + min(dy * dep, 0) - abs(dx) * s,
                x + max(dx * dep, 0) + abs(dy) * s,
                y + max(dy * dep, 0) + abs(dx) * s,
            )
        )

    def tip(self, name, p, side, kind, dist=20):
        dx, dy = OUT[side]
        x, y = p
        end = x + dx * dist, y + dy * dist
        self.wire(name, p, end)
        self.marker(name, end, side, kind)
        return end

    def part(self, item, at, rot, refpos, namepos):
        ref, cid, name = item.ref, item.cid, item.name
        row = [ref, cid, *at, rot, name, refpos, namepos, item.part, "pin-sheet/1"]
        self.rows["parts"].append(row)
        x, y = at
        a, b, c, d = boxrotate(item.bbox, rot)
        self.box((x + a, y + b, x + c, y + d))
        for num, p in item.pins.items():
            u, v = turn(p[:2], rot)
            self.dot(x + u, y + v, 4)
            if not item.nets.get(num):
                self.rows["nc"].append([ref, num])
        self.incl(ref, refpos)
        self.incl(name, namepos)


class Device:
    def __init__(self, ref, cid, name, g):
        self.ref = ref
        self.cid = cid
        self.name = str(name or g.get("value") or g.get("mpn") or g.get("symbol") or cid)
        check(0 < len(self.name) <= 52 and "\n" not in self.name, "Display value " + ref)
        check(
            g.get("id") == cid and len(g["parts"]) == 1,
            ref + ": requires one single-unit part with matching ID",
        )
        part = g["parts"][0]
        self.part = part["part"]
        self.bbox = part["bbox"]
        check(self.bbox is not None and len(self.bbox) == 4, ref + ": missing symbol box")
        self.pins = {}
        self.names = {}
        for pin in g["pins"]:
            no, nm, u, v, a = pin[:5]
            no = str(no)
            check(no and no not in self.pins and a % 90 == 0, ref + ": ambiguous pin " + no)
            self.pins[no] = (u, v, a % 360)
            self.names[no] = str(nm or "")
        check(bool(self.pins), ref + ": empty symbol")
        pads = set(map(str, g.get("pads", ())))
        check(
            not (set(self.pins) - pads),
            ref + ": pins without matching pads " + str(sorted(set(self.pins) - pads)),
        )
        self.mpn = g.get("mpn") or ""
        self.footprint = g.get("footprint") or ""
        self.padset = sorted(pads)
        self.nets = {}

    def assign(self, mapping):
        if isinstance(mapping, (str, list, tuple)):
            if isinstance(mapping, str):
                mapping = mapping.split()
            nums = [str(i + 1) for i in range(len(mapping))]
            check(
                set(nums) == set(self.pins),
                self.ref + ": pin list must cover 1..N exactly. Use a dictionary for other numbers",
            )
            mapping = dict(zip(nums, mapping))
        check(isinstance(mapping, dict), self.ref + ": provide a pin map")
        self.nets = {str(k): netname(v) for k, v in mapping.items()}
        check(len(mapping) == len(self.nets), self.ref + ": duplicate pin numbers")
        check(
            set(self.nets) == set(self.pins),
            self.ref
            + ": missing "
            + str(sorted(set(self.pins) - set(self.nets)))
            + ", unknown "
            + str(sorted(set(self.nets) - set(self.pins))),
        )

    def pose(self, n, side):
        target = OUT[side]
        x, y, a = self.pins[n]
        other = next(i for i in self.pins if i != n)
        u, v, b = self.pins[other]
        for r in range(0, 360, 90):
            dx, dy = turn((u - x, v - y), r)
            if (dx, dy) == (target[0] * (abs(dx) + abs(dy)), target[1] * (abs(dx) + abs(dy))) and (
                dx or dy
            ):
                check(
                    DIR[(a + r) % 360] == OPP[side] and DIR[(b + r) % 360] == side,
                    self.ref + ": pin directions not opposed",
                )
                return r, turn((x, y), r), abs(dx) + abs(dy)
        raise ValueError(self.ref + ": use as a root, pins not collinear")


class Design:
    def __init__(self, job, parts_dir):
        self.job = job
        self.parts_dir = Path(parts_dir)
        self.library = {}
        self.devices = {}
        self.anchors = {}
        self.groups = []
        self.titles = []
        self.bind = {}
        self.links = defaultdict(list)
        self.rails = set(job.get("rails", []))
        self.returns = set(job.get("returns", ["GND"]))
        check(not self.rails.intersection(self.returns), "A rail cannot also be a return")
        check(isinstance(job["title"], str) and job["title"].strip(), "Missing sheet title")
        check(
            isinstance(job["blocks"], list) and 1 <= len(job["blocks"]) <= 16,
            "Provide 1..16 functional blocks",
        )
        for g, block in enumerate(job["blocks"]):
            names = []
            check(
                block.get("parts") and block.get("title"), "Each block needs a title and at least one root"
            )
            # The frame numbers panels in reading order. Avoid two unrelated
            # indices when a caller has already enumerated the supplied titles.
            title = block["title"]
            prefix = re.match(r"^\s*0*(\d{1,2})(?:[、)）]|[.．:]\s+|\s*[-–]\s+)\s*(.+)$", title)
            self.titles.append(prefix[2].strip() if prefix and int(prefix[1]) == g + 1 else title)
            for r in block["parts"]:
                check(
                    isinstance(r, (list, tuple)) and len(r) in (4, 5),
                    "Root row must be [ref,id,value,pinmap,rotation?]",
                )
                ref, cid, name, nets = r[:4]
                angle = r[4] if len(r) > 4 else 0
                check(type(angle) == int and angle % 90 == 0, ref + ": rotation")
                dev = self.register(ref, cid, name)
                dev.assign(nets)
                check(not (len(dev.pins) == 2 and is_rc(ref)), ref + ": unanchored two-terminal RC")
                self.anchors[ref] = angle % 360
                names.append(ref)
                self.bind[ref] = g
            self.groups.append(names)
        self.proofs = []
        for row in job.get("links", []):
            check(
                isinstance(row, (list, tuple)) and len(row) >= 2,
                "Link requires a root pin and at least one part",
            )
            owner, sep, no = str(row[0]).partition(".")
            check(
                sep and owner in self.anchors and no in self.devices[owner].pins,
                "Unknown root pin " + str(row[0]),
            )
            net = self.devices[owner].nets[no]
            check(net and net not in self.returns, "Anchor cannot be NC or return " + str(row[0]))
            chain = []
            for seg in row[1:]:
                check(
                    isinstance(seg, (list, tuple)) and len(seg) in (4, 5),
                    "Branch row must be [ref,id,value,farNet,nearPin?]",
                )
                ref, cid, label, tail = seg[:4]
                near = str(seg[4]) if len(seg) == 5 else "1"
                dev = self.register(ref, cid, label)
                check(
                    len(dev.pins) == 2 and near in dev.pins,
                    ref + ": requires a two-terminal symbol and a valid near pin",
                )
                far = next(i for i in dev.pins if i != near)
                tail = netname(tail)
                check(tail and tail != net, ref + ": open or shorted branch")
                dev.nets = {near: net, far: tail}
                self.bind[ref] = self.bind[owner]
                self.proofs.append(
                    dict(
                        ref=ref,
                        pin=near,
                        anchor=owner,
                        anchorPin=no,
                        net=net,
                        sourceRef=chain[-1][0].ref if chain else owner,
                        sourcePin=chain[-1][2] if chain else no,
                    )
                )
                chain.append((dev, near, far))
                net = tail
            self.links[owner, no].append(chain)
        self.frequency = Counter(v for d in self.devices.values() for v in d.nets.values() if v)
        self.singles = [n for n, v in self.frequency.items() if v == 1]

    def register(self, ref, cid, name):
        check(
            isinstance(ref, str)
            and re.fullmatch(r"[A-Za-z][0-9A-Za-z_-]*", ref)
            and ref not in self.devices,
            "Duplicate or invalid ref " + str(ref),
        )
        check(isinstance(cid, str) and re.fullmatch(r"C[0-9]+", cid), "Invalid library key " + str(cid))
        if cid not in self.library:
            path = self.parts_dir / (cid + ".json")
            check(path.is_file(), "No cached online geometry for " + cid)
            self.library[cid] = load_json(path)
        dev = Device(ref, cid, name, self.library[cid])
        self.devices[ref] = dev
        return dev

    def kind(self, n):
        return "ground" if n in self.returns else "power" if n in self.rails else "port"

    def intent(self):
        return dict(
            schema="sch-pin-plan/1",
            devices={
                r: dict(
                    id=d.cid,
                    mpn=d.mpn,
                    pinNames=d.names,
                    nominal=self.library[d.cid].get("value"),
                    nets=d.nets,
                    block=self.bind[r],
                    value=d.name,
                    pads=d.padset,
                    part=d.part,
                )
                for r, d in self.devices.items()
            },
            links=self.proofs,
            returns=sorted(self.returns),
            rails=sorted(self.rails),
        )


def delta(side, u, v=0):
    dx, dy = OUT[side]
    return (dx * u, v) if dx else (v, dy * u)


def along(side, x, y):
    dx, dy = OUT[side]
    return (dx * x, y) if dx else (dy * y, x)


def frame_of(c, side):
    return bounds([along(side, x, y) for x, y in c.points])


def move(p, side, u):
    x, y = p
    dx, dy = OUT[side]
    return x + dx * u, y + dy * u


def append_part(c, device, near, p, side, offset, flat=0):
    rot, (u, v), span = device.pose(near, side)
    x, y = p[0] - u, p[1] - v
    a, b, d, e = boxrotate(device.bbox, rot)
    if side in ("T", "B"):
        xx = x + (d + 6 if offset > 0 else a - 6)
        yy = y + (b + e) / 2
        align = "L" if offset > 0 else "R"
        s = [xx, yy - 6.5, align, 10.1, INK, True]
        t = [xx, yy + 6.5, align, 9.6, GRAY]
    else:
        xx = x + (a + d) / 2
        if flat:
            near_text = y + (b - 8 if flat < 0 else e + 8)
            s = [xx, near_text, "C", 10.2, INK, True]
            t = [xx, near_text + flat * 12, "C", 9.7, GRAY]
        else:
            s = [xx, y + b - 9, "C", 10.4, INK, True]
            t = [xx, y + e + 9, "C", 10, GRAY]
    c.part(device, (x, y), rot, s, t)
    return move(p, side, span)


def final_tip(g, c, name, p, side):
    kind = g.kind(name)
    # Standard terminal signs above/below the last two-terminal symbol.
    if kind == "power" and side == "T":
        end = move(p, "T", 15)
        c.wire(name, p, end)
        x, y = end
        pos = [x, y - 17, "C", 10, RED, True]
        c.rows["ports"].append([name, x, y, "U", "power", pos])
        c.incl(name, pos)
        c.dot(x, y - 7, 7)
    elif kind == "ground" and side in ("R", "L"):
        q = move(p, side, 15)
        end = move(q, "B", 15)
        c.wire(name, p, q, end)
        c.marker(name, end, "B", kind)
    elif kind == "power" and side in ("R", "L"):
        q = move(p, side, 15)
        end = move(q, "T", 15)
        c.wire(name, p, q, end)
        x, y = end
        pos = [x, y - 17, "C", 10, RED, True]
        c.rows["ports"].append([name, x, y, "U", "power", pos])
        c.incl(name, pos)
        c.dot(x, y - 7, 7)
    else:
        c.tip(name, p, side, kind, 10 if kind != "port" else 15)


def chain_draw(
    g, chain, side, orientation, inline, tight=False, under=False, flat=False, flip=False, compact=False
):
    c = Canvas()
    cursor = (0, 0)
    dev, near, far = chain[0]
    name = dev.nets[near]
    if inline:
        z = 9.3
        lead = ceil5(max(15, length(name, z) + 4))
        if side in ("L", "R"):
            if flat:
                z = 8.2 if compact else 8.9
                lead = ceil5(max(10, length(name, z) - (11 if compact else 7)))
                label = [
                    OUT[side][0] * (lead + (10 if compact else 5)),
                    8 if under != flip else -8,
                    "R" if side == "R" else "L",
                    z,
                    RED if name in g.rails else LABEL,
                ]
            else:
                label = [
                    OUT[side][0] * lead / 2,
                    8 if under else -8,
                    "C",
                    z,
                    RED if name in g.rails else LABEL,
                ]
        else:
            label = [-8, OUT[side][1] * lead / 2, "C", z, RED if name in g.rails else LABEL, False, 90]
    else:
        lead = 10
        label = False
    for i, (dev, near, far) in enumerate(chain):
        name = dev.nets[near]
        if i:
            lead = 30
            if side in ("L", "R"):
                lead = max(lead, ceil5((length(chain[i - 1][0].name, 10) + length(dev.name, 10)) / 2 - 24))
            if g.frequency[name] > 2:
                lead = max(40, lead)
                lead = ceil(lead / 10) * 10
                node = move(cursor, side, lead // 2)
                branch = "T" if side in ("L", "R") else ("L" if orientation < 0 else "R")
                # Place the branch label in the empty interval between symbols.
                if side in ("L", "R"):
                    lead = max(lead, ceil5(length(name, 10) + 12))
                    lead = ceil(lead / 10) * 10
                    node = move(cursor, side, lead // 2)
                c.tip(name, node, branch, g.kind(name), 25)
                p = move(cursor, side, lead)
                c.wire(name, cursor, node, p)
            else:
                lead = max(lead, ceil5(length(name, 9.3) + 12))
                p = move(cursor, side, lead)
                x, y = (p[0] + cursor[0]) / 2, (p[1] + cursor[1]) / 2
                tag = (
                    [x, y - 8, "C", 9.3, LABEL]
                    if side in ("L", "R")
                    else [x - 8, y, "C", 9.3, LABEL, False, 90]
                )
                c.wire(name, cursor, p, label=tag)
        else:
            p = move(cursor, side, lead)
            c.wire(name, cursor, p, label=label)
        cursor = append_part(c, dev, near, p, side, orientation, (1 if under else -1) if flat else 0)
    if tight and side in ("L", "R") and g.kind(dev.nets[far]) != "port":
        c.tip(dev.nets[far], cursor, side, g.kind(dev.nets[far]), 10)
    else:
        final_tip(g, c, dev.nets[far], cursor, side)
    return c


def parallel_taps(g, side, chains, net, outer=False):
    sign = -1 if side == "L" else 1
    c = Canvas()
    if (2 if outer else 3) <= len(chains) <= 5 and all(len(path) == 1 for path in chains):
        # A narrow shared rail with aligned outward legends leaves room at a dense bank.
        labels = []
        for i, [(device, near, far)] in enumerate(chains):
            rot, offset, span = device.pose(near, side)
            a, b, u, v = boxrotate(device.bbox, rot)
            drop = max(abs(b - offset[1]), abs(v - offset[1]))
            end = device.nets[far]
            allowance = 28 if g.kind(end) == "ground" else 34 + length(end, 9.4)
            labels.append((device, near, rot, offset, span, end, drop, allowance))
        pitch = ceil5(max(23, 2 * max(row[6] for row in labels) + 5))
        first = -snap((len(labels) - 1) * pitch / 2)
        levels = [first + i * pitch for i in range(len(labels))]
        letter = ceil5(max(10 + row[4] + row[7] for row in labels) + 6)
        align = "R" if sign == -1 else "L"
        for y, (dev, near, rot, offset, span, end, _, _) in zip(levels, labels):
            pin = (10 * sign, y)
            c.wire(net, (0, y), pin)
            c.part(
                dev,
                (pin[0] - offset[0], pin[1] - offset[1]),
                rot,
                [letter * sign, y - 5.5, align, 9.8, INK, True],
                [letter * sign, y + 5.5, align, 9.4, GRAY],
            )
            c.tip(end, move(pin, side, span), side, g.kind(end), 10)
        c.wire(net, *[(0, v) for v in sorted(set([0, *levels]))])
        p = (0, first - 10)
        c.wire(net, (0, first), p)
        kind = g.kind(net)
        pos = [12 * sign, first - 17, align, 9.4, RED if kind == "power" else LABEL, kind == "power"]
        c.rows["ports"].append([net, *p, "U", kind, pos])
        c.dot(0, first - 17, 7)
        c.incl(net, pos)
        return c, False
    if len(chains) == 2:
        for pos, chain in enumerate(chains):
            branch = chain_draw(g, chain, side, sign, False, True, under=bool(pos), flat=True)
            c.paste(branch, 0, 20 if pos else -20)
        c.wire(net, (0, -20), (0, 0), (0, 20))
        c.tip(net, (0, 0), side, g.kind(net), 10)
        return c, False
    rows = []
    height = 0
    for chain in chains:
        part = chain_draw(g, chain, side, sign, False, True)
        left, top, right, bottom = frame_of(part, side)
        pos = ceil5(height - top)
        rows.append((pos, part))
        height = pos + bottom + 3
    center = snap((rows[0][0] + rows[-1][0]) / 2)
    levels = sorted({0, *[y - center for y, _ in rows]})
    for y, part in rows:
        c.paste(part, 0, y - center)
    c.wire(net, *[(0, v) for v in levels])
    top = (0, levels[0])
    if g.kind(net) == "power":
        final_tip(g, c, net, top, "T")
    else:
        c.tip(net, top, "T", g.kind(net), 10)
    return c, False


def arm(g, side, chains, net, dense=False, under=False, flat=False, flip=False, compact=False, outer=False):
    if compact and len(chains) > 1 and side in ("L", "R"):
        return parallel_taps(g, side, chains, net, outer)
    # Horizontal taps put shunts under their own rail, series paths stay axial.
    # Lateral pin banks use horizontal branches when pitch would otherwise explode.
    end = chains[0][-1]
    last = end[0].nets[end[2]]
    kind = g.kind(last)
    sign = -1 if side in ("L", "T") else 1
    inline = len(chains) == 1 and (kind == "port" or dense or side in ("T", "B"))
    if inline:
        c = chain_draw(
            g, chains[0], side, sign, True, dense, under, flat and len(chains[0]) == 1, flip, compact
        )
        return c, True
    c = Canvas()
    p = (0, 0)
    prev = None
    prior_branch = None
    gap = 0
    for path in chains:
        tail = path[-1]
        net_end = tail[0].nets[tail[2]]
        if side in ("L", "R"):
            branch = "T" if g.kind(net_end) == "power" else "B"
        else:
            branch = "L" if g.kind(net_end) == "power" else "R"
        group = chain_draw(g, path, branch, sign, False)
        l, t, r, b = frame_of(group, side)
        same_tap = len(chains) == 2 and prev is not None and branch != prior_branch
        gap = 0 if prev is None or same_tap else ceil5(prev - l + 4)
        prior_branch = branch
        q = delta(side, gap)
        if prev is not None and not same_tap:
            c.wire(net, p, q)
        c.paste(group, *q)
        prev = gap + r
        p = q
    # The named endpoint is a native electrical marker, not a detached text object.
    c.tip(net, p, side, g.kind(net), 15)
    return c, False


def fit_rows(entries, gap=10):
    # Least-squares packing of intervals on nonuniform pin pitches.
    if not entries:
        return
    offset = 0
    blocks = []
    prev = 0
    for i, e in enumerate(entries):
        if i:
            offset += ceil5(prev - e["low"] + gap)
        e["offset"] = offset
        prev = e["high"]
        blocks.append((i, i + 1, e["v"] - offset, 1))
        while len(blocks) > 1 and blocks[-2][2] * blocks[-1][3] > blocks[-1][2] * blocks[-2][3]:
            a = blocks.pop()
            b = blocks.pop()
            blocks.append((b[0], a[1], a[2] + b[2], a[3] + b[3]))
    for i, j, total, n in blocks:
        center = snap(total / n)
        for h in range(i, j):
            e = entries[h]
            e["target"] = center + e["offset"]
            if n == 1:
                e["target"] = e["v"]


def spans(c, side):
    for x, y, r, b in c.spans:
        u, v = along(side, x, y)
        a, d = along(side, r, b)
        yield min(u, a), min(v, d), max(u, a), max(v, d)


def draw_variant(g, canvas, root, side, group, base_extra=0, style=0):
    if not group:
        return
    group.sort()
    plane = max(t[1] for t in group)
    compact = style >= 8
    blank = []
    for v, u, num in group:
        if not g.links.get((root.ref, num)):
            blank.append((v, u, num))
    stations = []
    open_pins = []
    for v, u, num in blank:
        net = root.nets[num]
        if not net:
            continue
        if (
            open_pins
            and open_pins[-1][0] == net
            and len(open_pins[-1][1])
            and 0 < v - open_pins[-1][1][-1][0] <= 12
            and g.kind(net) != "port"
            and not any((open_pins[-1][1][-1][0] < z < v and root.nets[n]) for z, _, n in group)
        ):
            open_pins[-1][1].append((v, u))
        else:
            open_pins.append((net, [(v, u)]))
    labels = {(v, u): len(no) for v, u, no in blank}
    for net, ps in open_pins:
        lane = Canvas()
        kind = g.kind(net)
        if len(ps) == 1:
            v, u = ps[0]
            wide = labels[v, u] > 2
            if compact:
                end = delta(side, plane + (15 if wide else 5 if kind == "port" else 10), v)
                lane.wire(net, delta(side, u, v), end)
                lane.marker(net, end, side, kind, 8.15)
            else:
                lane.tip(net, delta(side, u, v), side, kind, plane - u + (15 if wide else 10))
        else:
            v0 = ps[-1][0]
            rail = plane + 15
            for v, u in ps[1:]:
                lane.wire(net, delta(side, u, v), delta(side, rail, v))
            lane.wire(net, delta(side, ps[0][1], ps[0][0]), *[delta(side, rail, v) for v, u in ps])
            lane.tip(net, delta(side, rail, v0), side, kind, 20)
        canvas.paste(lane, 0, 0)
        stations.extend(spans(lane, side))
    entries = []
    linked = [v for v, _, num in group if g.links.get((root.ref, num))]
    for v, u, num in group:
        net = root.nets[num]
        paths = g.links.get((root.ref, num))
        if not paths:
            continue
        close = any(abs(v - t) < 80 and v != t for t in linked)
        crowded = (
            (style == 1 and close)
            or style == 2
            or (style == 3 and g.kind(paths[0][-1][0].nets[paths[0][-1][2]]) == "power")
        )
        prev = max([k for k in linked if k < v], default=-10000)
        nxt = min([k for k in linked if k > v], default=10000)
        tight = style >= 4 and (style in (5, 7) or close or compact)
        under = (v - prev < nxt - v) if tight else v > (group[0][0] + group[-1][0]) / 2

        def room(dirn):
            k = v + dirn * 8
            return max([plane] + [q[2] for q in stations if k - 5 < q[3] and q[1] < k + 5])

        if style in (10, 11, 13):
            under = not under
        flip = style in (6, 7, 9, 11, 13) and room(-1 if under else 1) < room(1 if under else -1)
        sub, inline = arm(g, side, paths, net, crowded or tight, under, tight, flip, compact, style >= 12)
        l, t, r, b = frame_of(sub, side)
        entries.append(
            dict(v=v, u=u, num=num, net=net, obj=sub, inline=inline, low=t, high=b, left=l, right=r)
        )
    if not entries:
        return 0
    fit_rows(entries, 0 if compact else 5)
    for e in entries:
        overlap = []
        for a, l, b, h in spans(e["obj"], side):
            lo, hi = l + e["target"], h + e["target"]
            overlap.extend(q[2] - a for q in stations if lo - 1 < q[3] and q[1] < hi + 1)
        # A bend outside the first or last occupied pin needs only a short exit.
        tracks_near = [
            q[2]
            for q in stations
            if min(e["v"], e["target"]) - 1 < q[3] and q[1] < max(e["v"], e["target"]) + 1
        ]
        e["bend"] = max([plane + 5, base_extra, *tracks_near])
        e["clear"] = max([plane - e["left"], base_extra - e["left"], *overlap])
    tracks = []
    # Bend the outermost run first. No two trajectories exchange order.
    for direction in (-1, 1):
        previous = []
        for e in entries if direction < 0 else reversed(entries):
            v, t = e["v"], e["target"]
            if (t - v) * direction <= 0:
                continue
            low, high = sorted((t, v))
            clash = [x for a, b, x in previous if not (high < a - 3 or low > b + 3)]
            x = ceil5(max([e["bend"] + 3, *[q + 10 for q in clash]]))
            previous.append((low, high, x))
            e["track"] = x
            tracks.append((low, high, x))
    for e in entries:
        v, t, u = e["v"], e["target"], e["u"]
        band = [x for a, b, x in tracks if t + e["low"] - 3 < b and a < t + e["high"] + 3]
        lane = ceil5(
            max([e["clear"], e.get("track", 0) - e["left"], *[h - e["left"] for h in band]])
            + (2 if compact else 4)
        )
        e["lane"] = lane
    # Nearby columns align when their required offsets are similar.
    largest = max(e["lane"] for e in entries)
    penalty = 0
    for e in entries:
        if not compact and e["lane"] - e["u"] < 60 and largest - e["lane"] <= 5:
            e["lane"] = largest
        v, t, u = e["v"], e["target"], e["u"]
        start = delta(side, u, v)
        path = [start]
        if t != v:
            path.extend((delta(side, e["track"], v), delta(side, e["track"], t)))
        end = delta(side, e["lane"], t)
        sub = e["obj"]
        if not e["inline"]:
            canvas.wire(e["net"], *path, end)
        mark = len(canvas.rows["wires"])
        canvas.paste(sub, *end)
        if e["inline"]:
            row = canvas.rows["wires"][mark]
            # Solder the root directly to the incoming stroke, with no fake tip.
            row[1] = path + row[1][1:]
        span = e["lane"] - u + abs(v - t)
        for chain in g.links[root.ref, e["num"]]:
            first, near, _ = chain[0]
            rr = next(r for r in sub.rows["parts"] if r[0] == first.ref)
            xx, yy = turn(first.pins[near][:2], rr[4])
            extra = abs(rr[2] + xx) + abs(rr[3] + yy)
            A, B, C, D = boxrotate(first.bbox, rr[4])
            a, b, d, e0 = boxrotate(root.bbox, g.anchors[root.ref])
            x, y = rr[2] + end[0], rr[3] + end[1]
            gap = max(0, a - x - C, A + x - d) + max(0, b - y - D, B + y - e0)
            penalty += span + extra + 4 * (t != v) + 10 * e["inline"] + 5 * (style == 2) + 20 * (style >= 4)
            penalty += max(0, span + extra - 120) * 100 + max(0, gap - 100) * 120
            if compact:
                penalty += 35 + (20 if style >= 12 else 0)
    return penalty


def draw_side(g, canvas, root, side, group, base_extra=0):
    if not group:
        return
    n = sum(bool(g.links.get((root.ref, no))) for v, u, no in group)
    options = [0, 1, 2, 3, 4, 5, 6, 7] if n > 1 else [0, 2, 5, 7] if n else [0]
    if side in ("L", "R") and n:
        options += [8, 9, 10, 11]
        if any(len(g.links.get((root.ref, no), ())) == 2 for _, _, no in group):
            options += [12, 13]
    candidates = []
    for style in options:
        obj = Canvas()
        penalty = draw_variant(g, obj, root, side, group, base_extra, style)
        candidates.append((penalty, style, obj))
    canvas.paste(min(candidates)[-1], 0, 0)


def root_canvas(g, ref):
    root = g.devices[ref]
    rot = g.anchors[ref]
    sides = defaultdict(list)
    px, py = turn(next(iter(root.pins.values()))[:2], rot)
    ox, oy = snap(px) - px, snap(py) - py
    for no, (u, v, a) in root.pins.items():
        side = DIR[(a + rot) % 360]
        x, y = turn((u, v), rot)
        dist, slot = along(side, x + ox, y + oy)
        sides[side].append((slot, dist, no))
    a, b, d, e = boxrotate(root.bbox, rot)
    a, b, d, e = a + ox, b + oy, d + ox, e + oy
    c = Canvas()
    # Two-terminal roots with loads on both ends need a corridor for the value
    # between their shunts. Center the lanes on the body, including asymmetric symbols.
    keep = 0
    if len(root.pins) == 2 and sides["L"] and sides["R"] and all(g.links.get((ref, n)) for n in root.pins):
        keep = min(70, max(length(root.name, 10), length(root.ref, 11)) / 2 + 3)
    for s in ("L", "R"):
        margin = keep + OUT[s][0] * (a + d) / 2 if keep else 0
        draw_side(g, c, root, s, sides[s], margin)
    corner = bounds(c.points) if c.points else (a, b, d, e)
    for s in ("T", "B"):
        margin = -corner[1] + 12 if s == "T" else corner[3] + 12
        draw_side(g, c, root, s, sides[s], margin)
    # Leave the fanout edges clear. Put terminal legends beyond a four-sided bank.
    x = (a + d) / 2
    heights = [v for side in ("L", "R") for v, u, n in sides[side]]
    top = min(b, 2 * oy - e, min((-u for v, u, n in sides["T"]), default=b))
    bottom = max(e, 2 * oy - b, max((u for v, u, n in sides["B"]), default=e))
    if heights:
        top = min(top, min(heights) - 9)
        bottom = max(bottom, max(heights) + 9)
    if sides["T"] or sides["B"]:
        outer = bounds(c.points) if c.points else (a, b, d, e)
        if not sides["T"]:
            ty = top - 23
        elif not sides["B"]:
            ty = bottom + 14
        else:
            ty = min(top, outer[1]) - 27
        one = [x, ty, "C", 11, INK, True]
        two = [x, ty + 13, "C", 10, GRAY, True]
    else:
        one = [x, top - 13, "C", 11, INK, True]
        two = [x, bottom + 14, "C", 10, GRAY, True]
    c.part(root, (ox, oy), rot, one, two)
    return c


def wrap_legend(text, limit):
    """Break a long footer at legible boundaries without dropping any content."""
    result = []
    while text:
        if length(text, 10) <= limit:
            result.append(text)
            break
        width = 0
        cut = good = 0
        for i, ch in enumerate(text):
            width += length(ch, 10)
            if width > limit:
                break
            cut = i + 1
            if ch in " 、，,。；;：:" or (ord(ch) > 1000 and ch not in "（《【"):
                good = cut
        if not cut:
            return []
        split = good if good >= cut * 0.55 else cut
        result.append(text[:split])
        text = text[split:]
    return result


def bands(choices, width, height):
    """Try a row of large assemblies over independently aligned smaller columns."""
    n = len(choices)
    if not 4 <= n <= 12:
        return None
    natural = sorted(range(n), key=lambda i: (-min(w * h for w, h, *_ in choices[i]), i))
    x, y = width - 70, height - 177
    if sum(min(r[0] * r[1] for r in group) for group in choices) > x * y:
        return None
    for count in (2, 3, 1):
        top = sorted(natural[:count])
        bottom = sorted(natural[count:])
        if not bottom or sum(min(r[0] for r in choices[i]) for i in top) + 16 * (count - 1) > x:
            continue
        min_height = max(min(r[1] for r in choices[i]) for i in top)
        heights = sorted({r[1] for i in top for r in choices[i] if r[1] >= min_height})[:5]
        for h in heights:
            if h + 16 + max(min(r[1] for r in choices[i]) for i in bottom) > y:
                continue
            head = place_columns([choices[i] for i in top], width, h + 177)
            if not head or len({p[2] for p in head}) != count:
                continue
            tail = place_columns([choices[i] for i in bottom], width, height - h - 16)
            if not tail:
                continue
            return [(top[i], opt, a, b, w, t) for i, opt, a, b, w, t in head] + [
                (bottom[i], opt, a, b + h + 16, w, t) for i, opt, a, b, w, t in tail
            ]
    return None


def block_options(g, i, drawings, compact=False):
    block = g.job["blocks"][i]
    roots = g.groups[i]
    cards = [drawings[k] for k in roots]
    dims = [c.size() for c in cards]
    text = length(g.titles[i], 13)
    note = length(block.get("note", ""), 10)
    widths = range(1, min(6, len(cards)) + 1)
    if block.get("columns"):
        n = block["columns"]
        check(type(n) == int and 1 <= n <= len(cards), "Invalid column count")
        widths = [n]
    options = []
    for nc in widths:
        rows = [list(range(a, min(len(cards), a + nc))) for a in range(0, len(cards), nc)]
        row_h = [max(dims[j][1] for j in row) for row in rows]
        row_w = [sum(dims[j][0] for j in row) + (len(row) - 1) * 28 for row in rows]
        w = ceil5(max([max(row_w) + 36, 200, text + 100, note + 42]))
        h = ceil5(max(145, sum(row_h) + 26 * (len(rows) - 1) + 74 + (24 if note else 0)))
        variants = [(w, h, rows, row_w, row_h)]
        if compact:
            w0 = ceil5(max(max(row_w) + 32, 200, text + 92))
            text_note = block.get("note", "")
            for minimum in (0, 320, 440):
                bound = max(minimum, w0)
                if bound > w + 4:
                    continue
                lines = wrap_legend(text_note, bound - 38)
                if len(lines) > 3 or (text_note and not lines):
                    continue
                extra = 14 * max(0, len(lines) - 1)
                trimmed = ceil5(
                    max(145, sum(row_h) + 24 * (len(rows) - 1) + 66 + (24 if note else 0) + extra)
                )
                variants.append((bound, trimmed, rows, row_w, row_h, lines))
        for opt in variants:
            if not any(t[0] <= opt[0] and t[1] <= opt[1] for t in options):
                options.append(opt)
    return options


def place_columns(choices, width, height):
    available_x = width - 70
    available_y = height - 177
    count = len(choices)
    best = None
    # Restrict the search to the best partial column partitions. Keyed by actual
    # bounding dimensions so repeated banks don't lead to redundant variants.
    order = sorted(range(count), key=lambda i: -max(k[0] * k[1] for k in choices[i]))
    for count_cols in range(1, min(count, 5) + 1):
        if count_cols * 200 + (count_cols - 1) * 16 > available_x:
            continue
        beam = [([], ())]
        for step, i in enumerate(order):
            future = {}
            remaining = count - step - 1
            for prior, dims in beam:
                for idx in range(min(len(dims) + 1, count_cols)):
                    n = len(dims) + (idx == len(dims))
                    if n + remaining < count_cols:
                        continue
                    oldw, oldh = dims[idx] if idx < len(dims) else (0, 0)
                    for j, option in enumerate(choices[i]):
                        ww, hh = option[:2]
                        h = oldh + hh + (16 if oldh else 0)
                        w = max(oldw, ww)
                        if h > available_y:
                            continue
                        this = dims[:idx] + ((w, h),) + dims[idx + 1 :]
                        tw = sum(r[0] for r in this) + 16 * (count_cols - 1)
                        if tw + (count_cols - n) * 200 > available_x:
                            continue
                        key = tuple(sorted(this))
                        if key in future:
                            continue
                        th = max(r[1] for r in this)
                        short = min(r[1] for r in this)
                        fill = sum(r[0] * r[1] for r in this) / (available_x * available_y)
                        order_cost = (
                            tw / available_x
                            + th / available_y * 0.85
                            + fill * 0.3
                            + (th - short) / available_y * 0.32
                            + (count_cols - n) * 0.22
                        )
                        future[key] = (order_cost, prior + [(idx, i, j)], this)
            if not future:
                beam = []
                break
            beam = [(t[1], t[2]) for t in sorted(future.values(), key=lambda t: t[0])[:65]]
        for prior, dims in beam:
            if len(dims) != count_cols:
                continue
            gutters = 16 * (len(dims) - 1)
            wsum = sum(t[0] for t in dims)
            factor = (available_x - gutters) / wsum
            loss = 0
            areas = 0
            for ix, i, j in prior:
                w, h = choices[i][j][:2]
                ratio_x = factor * dims[ix][0] / w
                ratio_y = available_y / dims[ix][1]
                waste = abs(ratio_x - ratio_y)
                loss += waste * 0.33 + abs(ratio_x + ratio_y - 2) * 0.13
                areas += w * h
            gap = max(available_y - h for w, h in dims)
            score = (
                loss / count
                + 0.40 * gap / available_y
                + abs(factor - 1) * 0.26
                + 0.08 * abs(count_cols - 3)
                - areas / (available_x * available_y) * 0.12
            )
            if best is None or score < best[0]:
                best = (score, prior, dims)
    if best is None:
        return None
    _, prior, dims = best
    # Preserve the chosen module order within each column.
    bycol = defaultdict(list)
    for idx, i, j in prior:
        bycol[idx].append((i, j))
    order = sorted(bycol, key=lambda x: min(q[0] for q in bycol[x]))
    if len(order) == 3:
        largest = max(order, key=lambda x: max(choices[i][j][0] * choices[i][j][1] for i, j in bycol[x]))
        order.remove(largest)
        order.insert(1, largest)
    x = 35
    data = []
    for k, col in enumerate(order):
        dw, dh = dims[col]
        w = round(dw * (available_x - 16 * (len(order) - 1)) / sum(z[0] for z in dims))
        if k + 1 == len(order):
            w = width - 35 - x
        y = 85
        members = sorted(bycol[col])
        for t, (i, j) in enumerate(members):
            opt = choices[i][j]
            h = round(opt[1] * (available_y - 16 * (len(members) - 1)) / (dh - 16 * (len(members) - 1)))
            if t + 1 == len(members):
                h = height - 92 - y
            data.append((i, opt, x, y, w, h))
            y += h + 16
        x += w + 16
    return data


def draw_frame(c, g, w, h, paper):
    j = g.job
    c.rect(7, 7, w - 7, h - 7, INK, 1.3)
    c.rect(21, 21, w - 21, h - 21, FRAME, 0.85)
    for n in range(8):
        x = 21 + (n + 0.5) * (w - 42) / 8
        for yy in (14, h - 14):
            c.text(x, yy, str(n + 1), 8.1, "C", GRAY, True)
            if n > 0:
                a = x - (w - 42) / 16
                c.line(a, yy - 7, a, yy + 7, FRAME, 0.75)
    for n in range(6):
        y = 21 + (n + 0.5) * (h - 42) / 6
        for xx in (14, w - 14):
            c.text(xx, y, chr(65 + n), 8.1, "C", GRAY, True)
            if n > 0:
                b = y - (h - 42) / 12
                c.line(xx - 7, b, xx + 7, b, FRAME, 0.75)
    c.rect(36, 34, 41, 70, ACC, 0.6, ACC)
    c.text(54, 43, j["title"], 22, "L", INK, True)
    c.text(54, 66, j.get("subtitle", ""), 11, "L", GRAY)
    check(
        length(j["title"], 22) < w - 530 and length(j.get("subtitle", ""), 11) < w - 530,
        "Shorten title or subtitle",
    )
    for k, (label, value) in enumerate(
        [("功能模块", len(g.groups)), ("器件数量", len(g.devices)), ("网络数量", len(g.frequency))]
    ):
        x = w - 372 + k * 117
        c.line(x - 18, 35, x - 18, 70, LIGHT, 0.9)
        c.text(x, 40, label, 10, "L", GRAY)
        c.text(x, 61, str(value).zfill(2), 16, "L", ACC, True)
    y = h - 77
    c.rect(35, y, w - 35, h - 32, FRAME, 0.9)
    c.text(50, y + 12, "设计说明", 9.5, "L", ACC, True)
    s = j.get("note") or "工程草稿  /  元件、连接与板级参数须在投板前复核"
    check(length(s, 10.6) < w - 525, "Shorten sheet note")
    c.text(50, y + 31, s, 10.6, "L", INK)
    for x, label, value in (
        (w - 399, "文件类型", "电路原理图"),
        (w - 254, "幅面", paper),
        (w - 150, "页码", "01 / 01"),
    ):
        c.line(x, y, x, h - 32, FRAME, 0.8)
        c.text(x + 15, y + 12, label, 9.3, "L", GRAY)
        c.text(x + 15, y + 30, value, 11.8, "L", INK, True)


def draw_panel(c, g, drawings, i, opt, x, y, w, h, order):
    block = g.job["blocks"][i]
    names = g.groups[i]
    note = block.get("note", "")
    parts = [drawings[k] for k in names]
    c.rect(x, y, x + w, y + h, FRAME, 0.85)
    c.rect(x, y, x + w, y + 30, FRAME, 0.7, BG)
    c.rect(x, y, x + 38, y + 30, ACC, 0.6, ACC)
    c.text(x + 19, y + 15, str(order).zfill(2), 13.5, "C", WHITE, True)
    c.text(x + 51, y + 15, g.titles[i], 13, "L", INK, True)
    lines = opt[5] if len(opt) > 5 else ([note] if note else [])
    footer = 14 * (len(lines) + 1) if lines else 0
    if lines:
        c.line(x + 13, y + h - footer, x + w - 13, y + h - footer, LIGHT, 0.7)
        for idx, line in enumerate(lines):
            c.text(x + 14, y + h - footer + 15 + idx * 14, line, 10, "L", GRAY)
    _, _, rows, row_w, row_h = opt[:5]
    y0 = y + 30
    inner = h - 30 - footer
    left = inner - sum(row_h)
    space = left / (len(rows) + 1)
    yy = y0 + space
    for row, height in zip(rows, row_h):
        dx = (w - sum(parts[j].size()[0] for j in row)) / (len(row) + 1)
        xx = x + dx
        for j in row:
            p = parts[j]
            l, t, r, b = bounds(p.points)
            c.paste(p, snap(xx - l), snap(yy + (height - b + t) / 2 - t))
            xx += p.size()[0] + dx
        yy += height + space


def layout(g):
    drawings = {r: root_canvas(g, r) for r in g.anchors}
    choices = [block_options(g, k, drawings) for k in range(len(g.groups))]
    options = {"A4": (1170, 825), "A3": (1655, 1170), "A2": (2340, 1655), "A1": (3310, 2340)}
    papers = [g.job["paper"]] if g.job.get("paper") else ["A3", "A2", "A1"]
    for paper in papers:
        check(paper in options, "Paper format " + str(paper))
        width, height = options[paper]
        plan = place_columns(choices, width, height)
        if not plan and paper in ("A4", "A3"):
            small = [block_options(g, k, drawings, True) for k in range(len(g.groups))]
            plan = place_columns(small, width, height) or bands(small, width, height)
        if plan:
            break
    else:
        raise ValueError(
            "Sheet too small for the measured assemblies. Split large blocks or use a larger paper"
        )
    c = Canvas()
    draw_frame(c, g, width, height, paper)
    for j, (i, opt, x, y, w, h) in enumerate(plan):
        draw_panel(c, g, drawings, i, opt, x, y, w, h, j + 1)
    group_strokes(c.rows)
    return c.rows, paper


def group_strokes(rows):
    # Exact electrical endpoints form a single native WIRE, even at T junctions.
    # Equal text elsewhere cannot merge disconnected geometry.
    parent = {}

    def root(p):
        q = parent.setdefault(p, p)
        while q != parent[q]:
            q = parent[q]
        parent[p] = q
        return q

    wires = rows["wires"]
    for name, points, *_ in wires:
        for p in points:
            check(all(x % 5 == 0 for x in p), "Electrical point off 5-unit grid " + str(p))
            parent[root(tuple(p))] = root(tuple(points[0]))
    seen = {}
    for n, x, y, *_ in rows["ports"]:
        k = root((x, y))
        check(k not in seen, "More than one marker in a connected wire group")
        seen[k] = n
    ids = {}
    for row in wires:
        k = root(tuple(row[1][0]))
        if row[0]:
            check(k not in seen, "Multiple wire names on a single run")
            seen[k] = row[0]
        else:
            check(k in seen, "Unmarked wire group")
            row.append(ids.setdefault(k, len(ids) + 1))


def draft_checks(g, doc):
    """Trace the actual drawing before export, without assuming equal names connect pins."""
    # The compact drawing is Y-down. Distance and intersection are invariant to this reflection.
    sheet = dict(components=[], wires=[])
    for ref, cid, x, y, rot, *_ in doc["parts"]:
        dev = g.devices[ref]
        pins = []
        for n, (p, q, a) in dev.pins.items():
            u, v = turn((p, q), rot)
            pins.append(dict(id=ref + "." + n, x=x + u, y=y + v, number=n, nc=dev.nets[n] is None))
        l, t, r, b = boxrotate(dev.bbox, rot)
        body = dict(minX=x + l, minY=y + t, maxX=x + r, maxY=y + b)
        sheet["components"].append(dict(id=ref, type="part", designator=ref, pins=pins, body=body))
    for i, (name, pts, *_) in enumerate(doc["wires"]):
        sheet["wires"].append(
            dict(id="w" + str(i), net=name, segments=[[*a, *b] for a, b in zip(pts, pts[1:])])
        )
    for i, (name, x, y, *_) in enumerate(doc["ports"]):
        sheet["components"].append(dict(id="p" + str(i), type="netport", net=name, x=x, y=y))
    page = Page(sheet)
    coords = {}
    for ref, dev in g.devices.items():
        for pin in page.pins(ref):
            n = pin["number"]
            p = xy(pin)
            coords[ref, n] = p
            name = dev.nets[n]
            if name is None:
                check(p not in page.links, ref + "." + n + " NC touches a wire")
            else:
                check(
                    p in page.links and page.names[page.root(p)] == {name.upper()},
                    ref + "." + n + " wrong physical net at " + str(p),
                )
    details = []
    longest = 0
    for d in g.proofs:
        ref, source = d["ref"], d["sourceRef"]
        a = coords[source, d["sourcePin"]]
        b = coords[ref, d["pin"]]
        route = page.route(a, b)
        check(route is not None, ref + " missing visible route to " + source)
        length = route[0]
        longest = max(longest, length)
        gap = envelope_gap(page.parts[source][0]["body"], page.parts[ref][0]["body"])
        detour = length - distance(a, b)
        if length > MAX_WIRE or gap > MAX_BODY_GAP or detour > MAX_DETOUR:
            details.append(
                dict(
                    ref=ref,
                    pin=source + "." + d["sourcePin"],
                    gap=round(gap, 2),
                    wire=length,
                    detour=detour,
                )
            )
    return longest, details


def regroup(job, design, far):
    """Re-anchor only simple indicator strings and button shunts in overloaded banks."""
    from copy import deepcopy

    grouped = deepcopy(job)
    affected = {design.bind[entry["ref"]] for entry in far}
    grouped["links"] = []
    paths = defaultdict(list)
    for line in job.get("links", []):
        paths[line[0]].append(line)
    added = {"SW": [], "LED": []}
    for origin, lines in paths.items():
        owner = origin.partition(".")[0]
        if design.bind[owner] not in affected:
            grouped["links"].extend(lines)
            continue
        # Move the switch and its shunts as one unit. Each shunt still has a
        # physical wire to the original signal and to the corresponding button.
        switches = [
            row
            for row in lines
            if len(row) == 2 and re.fullmatch(r"SW\d+", row[1][0], re.I) and row[1][3] in design.returns
        ]
        if (
            len(switches) == 1
            and len(lines) > 1
            and all(row == switches[0] or (len(row) == 2 and is_rc(row[1][0])) for row in lines)
        ):
            seg = switches[0][1]
            ref = seg[0]
            near = str(seg[4]) if len(seg) > 4 else "1"
            added["SW"].append([*seg[:3], dict(design.devices[ref].nets)])
            for row in lines:
                if row != switches[0]:
                    grouped["links"].append([ref + "." + near, *row[1:]])
            continue
        for row in lines:
            parts = row[1:]
            if (
                len(parts) == 2
                and any(re.fullmatch(r"LED\d+", p[0], re.I) for p in parts)
                and any(re.fullmatch(r"R\d+", p[0], re.I) for p in parts)
            ):
                lamp, res = sorted(parts, key=lambda a: a[0].upper())
                lamp_ref, resistor = lamp[0], res[0]
                net_lamp, net_res = design.devices[lamp_ref].nets, design.devices[resistor].nets
                common = set(net_lamp.values()) & set(net_res.values())
                if len(common) == 1 and not common & (design.returns | design.rails):
                    net = next(iter(common))
                    near = next(n for n, a in net_res.items() if a == net)
                    far_net = next(a for n, a in net_res.items() if n != near)
                    anchor = next(n for n, a in net_lamp.items() if a == net)
                    added["LED"].append([*lamp[:3], dict(net_lamp)])
                    grouped["links"].append([lamp_ref + "." + anchor, [*res[:3], far_net, near]])
                    continue
            grouped["links"].append(row)
    moved = []
    for kind, title in (("SW", "按键与偏置"), ("LED", "状态指示")):
        rows = added[kind]
        if rows:
            by_name = next((b for b in grouped["blocks"] if b["title"] == title), None)
            if by_name:
                by_name["parts"] = [*by_name["parts"], *rows]
            else:
                grouped["blocks"] = [*grouped["blocks"], dict(title=title, parts=rows)]
            moved.extend(r[0] for r in rows)
    if not moved or len(grouped["blocks"]) > 16:
        return None
    grouped["autoGroup"] = False
    return grouped, moved


def same_circuit(a, b):
    def signature(plan):
        return {
            r: {key: v for key, v in props.items() if key != "block"}
            for r, props in plan["devices"].items()
        }

    return (a["rails"], a["returns"], signature(a)) == (b["rails"], b["returns"], signature(b))


def relieve_banks(job, design, far):
    """Try alternate anchors already on exactly the same named node, without rewiring."""
    from copy import deepcopy

    grouped = deepcopy(job)
    grouped["autoGroup"] = False
    grouped["links"] = list(grouped["links"])
    problem = {item["ref"] for item in far}
    owners = {item["pin"].split(".", 1)[0] for item in far}
    points = defaultdict(list)
    for ref in design.anchors:
        unit = design.devices[ref]
        for n, net in unit.nets.items():
            if net and net not in design.returns:
                points[net].append((ref, n, unit.names[n].strip().upper()))
    moved = []

    def unique(pins):
        return pins[0] if len(pins) == 1 else None

    for index, old in enumerate(job.get("links", [])):
        origin = old[0]
        owner, no = origin.split(".", 1)
        if owner not in owners:
            continue
        root = design.devices[owner]
        path = old[1:]
        segment = path[0]
        ref = segment[0]
        source = root.nets[no]
        dev = design.devices[ref]
        near = str(segment[4]) if len(segment) > 4 else "1"
        other = next(n for n in dev.nets if n != near)
        end = dev.nets[other]
        row = list(old)
        if len(path) > 1 and ref in problem and re.fullmatch(r"F\d+", ref, re.I) and source in design.rails:
            # The fuse is a two-pin root; the rest of the series string stays attached.
            block = grouped["blocks"][design.bind[owner]]
            roots = list(block["parts"])
            j = next(i for i, x in enumerate(roots) if x[0] == owner)
            roots.insert(j + 1, [*segment[:3], dict(dev.nets)])
            block["parts"] = roots
            row = [ref + "." + other, *path[1:]]
        elif len(path) == 1 and is_rc(ref) and design.kind(source) == "port" and design.kind(end) != "port":
            # A real momentary switch sharing the exact same signal is a local
            # anchor for reset and key shunts. Never guess an unconnected switch.
            switches = [
                (k, n)
                for k, n, _ in points[source]
                if k != owner
                and re.fullmatch(r"SW\d+", k, re.I)
                and any(v in design.returns for v in design.devices[k].nets.values())
            ]
            target = unique(switches)
            if target and not re.fullmatch(r"SW\d+", owner, re.I):
                row[0] = ".".join(target)
        elif (
            len(path) == 1
            and ref in problem
            and re.fullmatch(r"(?:FB|R)\d+", ref, re.I)
            and source in design.rails
        ):
            # Turn a bias or filter around only when its load is unambiguous.
            # Both pin numbers and both original nets must remain unchanged.
            candidates = [
                (k, n)
                for k, n, name in points[end]
                if k != owner
                and re.fullmatch(r"(?:U|IC)\d+", k, re.I)
                and (
                    (
                        ref.upper().startswith("FB")
                        and re.fullmatch(r"(?:VDD[A-Z]*|AVDD|VCC[A-Z]*|AVCC)(?:_?\d+)?", name)
                    )
                    or (
                        ref.upper().startswith("R")
                        and design.kind(end) == "port"
                        and len(design.devices[k].pins) >= 8
                    )
                )
            ]
            target = unique(candidates)
            if target:
                row = [".".join(target), [*segment[:3], source, other]]
        elif (
            len(path) == 1
            and is_rc(ref)
            and design.kind(source) == design.kind(end) == "port"
            and len(root.pins) > 6
        ):
            # Series signals can leave a nearby protection channel. Match an
            # actual shared net, never a guessed pin pairing inside a device.
            same = [
                (k, n)
                for k, n, name in points[source]
                if k != owner and design.bind[k] == design.bind[owner] and re.fullmatch(r"I/?O\d+", name)
            ]
            if same and len({k for k, n in same}) == 1:
                k, n = max(same, key=lambda x: design.devices[x[0]].pins[x[1]][0])
                row[0] = k + "." + n
            elif re.fullmatch(r"R\d+", ref, re.I) and re.fullmatch(
                r"D[P+NM-][12]?", root.names[no].strip(), re.I
            ):
                # With no nearby protection channel, try the transceiver side
                # of a series resistor if this net has exactly one such root.
                alternate = unique(
                    [
                        (k, n)
                        for k, n, name in points[end]
                        if k != owner
                        and len(design.devices[k].pins) >= 8
                        and re.fullmatch(r"(?:U|IC)\d+", k, re.I)
                    ]
                )
                if alternate:
                    row = [".".join(alternate), [*segment[:3], source, other]]
        elif (
            len(path) == 1
            and re.fullmatch(r"C\d+", ref, re.I)
            and source in design.rails
            and end in design.returns
        ):
            if root.names[no].strip().upper() in ("VOUT", "OUT") and len(design.links[owner, no]) >= 2:
                alt = unique(
                    [
                        n
                        for k, n, name in points[source]
                        if k == owner
                        and n != no
                        and name == root.names[no].strip().upper()
                        and not design.links.get((owner, n))
                        and root.pins[n][2] != root.pins[no][2]
                    ]
                )
                if alt:
                    row[0] = owner + "." + alt
        if row[0] != origin:
            grouped["links"][index] = row
            moved.append(ref)
    return (grouped, moved) if moved else None


def relieve_channels(job, design, far):
    """Keep series pairs aligned at the protection part in a congested interface."""
    from copy import deepcopy

    urgent = {item["ref"] for item in far}
    crowded = {item["pin"].partition(".")[0] for item in far}
    channels = defaultdict(list)
    for unit in design.anchors:
        part = design.devices[unit]
        by_name = defaultdict(list)
        for number, label in part.names.items():
            name = label.strip().upper()
            if re.fullmatch(r"I/?O\d+", name):
                by_name[name].append(number)
        for pins in by_name.values():
            if len(pins) != 2:
                continue
            net = part.nets[pins[0]]
            # Never infer a connection inside an array. Both pins must already
            # carry exactly the same named signal on the supplied circuit.
            if not net or design.kind(net) != "port" or part.nets[pins[1]] != net:
                continue
            pair = sorted(pins, key=lambda n: (part.pins[n][:2], n))
            channels[net].append((unit, pair))

    candidate = deepcopy(job)
    candidate["autoGroup"] = False
    paths = candidate["links"] = [list(row) for row in candidate["links"]]
    moved = []
    for row in paths:
        owner, _, pin = row[0].partition(".")
        if len(row) != 2 or owner not in crowded:
            continue
        seg = row[1]
        ref = seg[0]
        if not re.fullmatch(r"R\d+", ref, re.I):
            continue
        dev = design.devices[ref]
        near = str(seg[4]) if len(seg) > 4 else "1"
        other = next(n for n in dev.nets if n != near)
        source, end = dev.nets[near], dev.nets[other]
        series = design.kind(source) == design.kind(end) == "port"
        if not series and ref not in urgent:
            continue
        possible = [(k, pair, n) for n in (near, other) for k, pair in channels[dev.nets[n]] if k != owner]
        if len(possible) != 1:
            continue
        root, pair, facing = possible[0]
        # Series paths leave the same side; shunts occupy the opposite side.
        new_pin = pair[1 if series else 0]
        if design.links.get((root, new_pin)):
            continue
        row[0] = root + "." + new_pin
        if facing != near:
            row[1] = [*seg[:3], source, other]
        moved.append(ref)

    for owner in sorted(crowded):
        part = design.devices[owner]
        families = defaultdict(list)
        for n, name in part.names.items():
            if name.upper() in ("VBUS", "VOUT", "VIN") and part.nets[n] in design.rails:
                families[name.upper(), part.nets[n]].append(n)
        for pins in families.values():
            if len(pins) != 2:
                continue
            busy = [n for n in pins if design.links.get((owner, n))]
            if len(busy) != 1:
                continue
            old = busy[0]
            new = next(n for n in pins if n != old)
            if part.pins[old][:2] == part.pins[new][:2]:
                continue
            for row in paths:
                if row[0] == owner + "." + old:
                    row[0] = owner + "." + new
                    moved.append(row[1][0])
    return (candidate, moved) if moved else None
