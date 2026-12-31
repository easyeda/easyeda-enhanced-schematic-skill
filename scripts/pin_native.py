"""Encode a new independent project from resolved parts and sheet primitives."""

import json
import math
import re
import time
import uuid
from datetime import datetime
from functools import partial

from schematic import external_output

OUT = "#880000"


def out(path, value):
    with path.open("x", encoding="utf8", newline="\n") as f:
        f.write(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":")).replace("|", r"\u007c")


def uid():
    return uuid.uuid4().hex[:16]


ms = int(time.time() * 1000)
stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
client = uid()
version = dict(version=str(ms), updateTime=ms)


def project_index(project):
    owner = uuid.uuid4().hex
    pr = {
        "boards": {},
        "schematics": {},
        "sheets": {},
        "pcbs": {},
        "panels": {},
        "blockSymbols": {},
        "owner": {"uuid": owner},
        "simSchematics": {},
        "simulations": {},
    }
    return dict(
        name=project,
        owner_uuid=owner,
        creator_uuid=owner,
        modifier_uuid=owner,
        created_at=stamp,
        updated_at=stamp,
        content="",
        archive=False,
        cbb_project=0,
        thumb="",
        ticket=1,
        g_ticket=1,
        boards=[],
        block_symbol_attrs_groups={},
        default_sheet="",
        branch_uuid="",
        pcb_count=0,
        format="folder",
        profile=pr,
        config=dict(defaultSheet="", settings={}),
    )


def L(h, b):
    return compact(h) + "||" + compact(b) + "|\n"


def style(w=1.5, c=OUT, fill=None):
    return dict(
        strokeColor=c,
        strokeStyle="SOLID",
        strokeWidth=w,
        fillColor=fill,
        fillStyle="SOLID" if fill else "NONE",
    )


def txattr(t=None, x=0, y=0):
    if t is None:
        return dict(
            x=None,
            y=None,
            rotation=0,
            color=None,
            fillColor=None,
            fontFamily=None,
            fontSize=None,
            strikeout=False,
            underline=False,
            italic=False,
            fontWeight=False,
            align=None,
        )
    return dict(
        x=round(t["x"] - x, 3),
        y=round(t["y"] - y, 3),
        rotation=t.get("rot", 0),
        color=t["color"],
        fillColor=None,
        fontFamily="Microsoft YaHei" if any(ord(s) > 9000 for s in t["s"]) else "Arial",
        fontSize=t["z"],
        strikeout=False,
        underline=False,
        italic=False,
        fontWeight=t["b"],
        align={"L": "LEFT", "R": "RIGHT", "M": "CENTER"}[t["a"]] + "_MIDDLE",
    )


class Doc:
    def __init__(self, k, i, meta, part=None, x=0, y=0, *, edit_version):
        self.rows = [
            L(
                dict(type="DOCHEAD"),
                dict(docType=k, client=client, uuid=i, editVersion=edit_version, **version),
            )
        ]
        self.add("META", meta, "META")
        self.x = x
        self.y = y
        self.part = part
        if k in ("SCH_PAGE", "SYMBOL"):
            self.add("CANVAS", dict(originX=0, originY=0), "CANVAS")

    def add(self, k, b, i=None):
        i = i or uid()
        self.rows.append(L(dict(type=k, ticket=len(self.rows), id=i), b))
        return i

    def item(self, k, b, i=None):
        return self.add(
            k,
            dict(
                groupId="",
                zIndex=len(self.rows),
                locked=False,
                **({"partId": self.part} if self.part else {}),
                **b,
            ),
            i,
        )

    def attr(self, host, key, val, t=None):
        return self.item(
            "ATTR",
            dict(
                parentId=host,
                key=key,
                value=val,
                keyVisible=False,
                valueVisible=t is not None,
                **txattr(t, self.x, self.y),
            ),
        )

    def graphic(self, t):
        k = t["kind"]
        x, y = self.x, self.y
        if k == "text":
            require(not t["key"], "Unexpected key")
            return self.item("TEXT", dict(value=t["s"], **txattr(t, x, y)))
        st = style(t["w"], t["col"], t["fill"])
        if k == "rect":
            return self.item(
                "RECT",
                dict(
                    dotX1=t["l"] - x,
                    dotY1=t["t"] - y,
                    dotX2=t["r"] - x,
                    dotY2=t["b"] - y,
                    radiusX=0,
                    radiusY=0,
                    rotation=0,
                    **st,
                ),
            )
        if k == "poly":
            return self.item(
                "POLY",
                dict(
                    points=[dict(x=round(u - x, 4), y=round(v - y, 4)) for u, v in t["pts"]],
                    closed=bool(t["fill"]),
                    startShape=None,
                    endShape=None,
                    **st,
                ),
            )
        if k == "circle":
            return self.item("CIRCLE", dict(centerX=t["x"] - x, centerY=t["y"] - y, radius=t["r"], **st))
        raise KeyError(k)

    def get(self):
        return "".join(self.rows)


DARK = "#243D54"


def color(c):
    if c and not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        raise ValueError("color " + str(c)[:40])
    return c or None


def val(a, i, alt):
    return a[i] if len(a) > i and a[i] is not None else alt


def points(a, size=2):
    if not isinstance(a, list) or len(a) < size:
        raise ValueError("points length")
    for pair in a:
        x, y = pair
        require(
            all(type(c) in (int, float) and math.isfinite(c) and abs(c) <= 15000 for c in [x, y]),
            "Coordinate out of range",
        )
    return a


def title(s, maxlen=500):
    if (
        not isinstance(s, (str, int, float))
        or len(str(s)) > maxlen
        or any(c in str(s) for c in ["\x00", "\r"])
    ):
        raise ValueError("invalid string")
    return str(s)


def position(s, a, col=DARK, size=10, b=False):
    if a is False or a is None:
        return None
    points([a[:2]], 1)
    al = {"C": "M", "M": "M", "R": "R", "L": "L"}[val(a, 2, "C")]
    return dict(
        s=title(s),
        x=a[0],
        y=a[1],
        a=al,
        z=val(a, 3, size),
        color=color(val(a, 4, col)),
        b=bool(val(a, 5, b)),
        rot=val(a, 6, 0),
    )


def xyrot(x, y, angle):
    if angle % 90:
        raise ValueError("rotation must be a multiple of 90")
    for _ in range(int(angle % 360 / 90)):
        x, y = y, -x
    return x, y


def link(k, i, t, src):
    return {k: i, k + "Name": compact(dict(uuid=i, name=t, source=src))}


class Sheet:
    def __init__(self, inv, folder, name="Schematic", *, edit_version):
        require(isinstance(edit_version, str) and edit_version, "Missing native client version")
        self.new_doc = partial(Doc, edit_version=edit_version)
        self.name = name
        require(re.fullmatch(r"[\w -]{1,64}", name) and name == name.strip(), "Invalid output name")
        self.letters = False
        self.wire_groups = {}
        self.inv = inv
        self.root = external_output(folder)
        self.board, self.sch, self.id = uid(), uid(), uid()
        self.pg = self.new_doc(
            "SCH_PAGE", self.id, dict(schematic=self.sch, title="P1", source="", zIndex=1)
        )
        self.libs = []
        self.fonts = {}
        self.cache = {}
        self.dev = {}
        self.meta = {}
        self.pins = {}
        self.flagcache = {}

    def local_records(self, cid, kind, rows):
        # A single online artifact may append a FONT document to its primary
        # stream. Preserve the complete glyph records, keyed by their native IDs.
        primary = []
        in_font = False
        for i, (header, body) in enumerate(rows):
            tag = header.get("type")
            if tag == "DOCHEAD":
                if i == 0:
                    require(body.get("docType") == kind.upper(), f"{cid}: expected {kind} stream")
                    primary.append((header, body))
                else:
                    require(
                        body.get("docType") == "FONT",
                        f"{cid}: unsupported secondary document {body.get('docType')}",
                    )
                    in_font = True
                continue
            if in_font:
                glyph = header.get("id")
                require(
                    tag == "FONT" and isinstance(glyph, str) and glyph and isinstance(body, dict),
                    f"{cid}: malformed glyph document",
                )
                require(
                    glyph not in self.fonts or self.fonts[glyph] == body,
                    f"{cid}: conflicting glyph definitions",
                )
                self.fonts[glyph] = body
            else:
                require(
                    i and tag and (header.get("id") is not None or tag == "META"),
                    f"{cid}: invalid {kind} record {tag} at row {i + 1}",
                )
                primary.append((header, body))
        require(primary and primary[0][0].get("type") == "DOCHEAD", f"{cid}: missing {kind} header")
        return primary

    def font_data(self):
        if not self.fonts:
            return ""
        font = self.new_doc("FONT", "FONT", {})
        font.rows.pop()
        for key, record in self.fonts.items():
            font.add("FONT", record, key)
        return font.get()

    def library(self, cid, kind):
        d = self.inv.db[cid]
        k = d[kind]["uuid"]
        if k not in self.cache:
            master = self.inv.doc(cid, "device")
            rows = self.local_records(cid, kind, self.inv.doc(cid, kind))
            require(rows[0][1]["uuid"] == k, "Library identity mismatch")
            name = d[kind]["displayTitle"]
            source = k + "|" + master["libraryUuid"]
            local = uid()
            m = dict(source=source, title=name, description="", tags=[])
            if kind == "symbol":
                m["docType"] = 2
            doc = self.new_doc(kind.upper(), local, m)
            if kind == "symbol":
                doc.rows.pop()
            pins = {h["id"]: b for h, b in rows if h["type"] == "PIN"}
            for h, b in rows[1:]:
                if h["type"] == "META":
                    continue
                # Some legacy footprints store optional canvas display preferences
                # with incomplete fields. Omit only those preferences. No drawing,
                # pad, layer, drill or electrical record is removed or rewritten.
                if (
                    kind == "footprint"
                    and h["type"] == "PRIMITIVE"
                    and set(b) <= {"display", "color"}
                    and (not isinstance(b.get("color"), str) or type(b.get("display")) is not bool)
                ):
                    continue
                if kind == "symbol" and self.letters:
                    b = self.legend(h, b, pins)
                doc.add(h["type"], b, h["id"])
            self.libs.append(doc.get())
            self.cache[k] = link(kind.capitalize(), local, name, source)
        return self.cache[k]

    @staticmethod
    def legend(h, b, pins):
        # Adjust visible pin-number typography only in the embedded copy.
        # Preserve pad correspondence, pin position, name, type and visibility.
        if h["type"] != "ATTR" or b.get("key") != "Pin Number" or not b.get("valueVisible"):
            return b
        p = pins.get(b.get("parentId"))
        if not p or b.get("align") not in ("LEFT_BOTTOM", "RIGHT_BOTTOM"):
            return b
        axis = p["rotation"] % 180
        if b.get("rotation") != axis:
            return b
        coord = "x" if axis else "y"
        if b.get(coord) is None or abs(p[coord] - b[coord]) > 2.6:
            return b
        result = dict(b)
        result[coord] = p[coord] - 0.8
        result["fontSize"] = min(8.1, b.get("fontSize") or 8.1)
        return result

    def device(self, cid):
        if cid not in self.dev:
            geo = self.inv.geometry(cid)
            master = self.inv.doc(cid, "device")
            d = self.inv.db[cid]
            a = d["attributes"].copy()
            require(cid == a["Supplier Part"] and master["uuid"] == d["uuid"], "Device mismatch")
            require(
                a["Symbol"] == d["symbol"]["uuid"] and a["Footprint"] == d["footprint"]["uuid"],
                "Symbol or footprint mismatch",
            )
            a.update(self.library(cid, "symbol"))
            a.update(self.library(cid, "footprint"))
            loc = uid()
            name = d["displayTitle"]
            src = d["uuid"] + "|" + master["libraryUuid"]
            self.libs.append(
                self.new_doc(
                    "DEVICE", loc, dict(title=name, tags=[], images=[], attributes=a, source=src)
                ).get()
            )
            self.dev[cid] = (link("Device", loc, name, src), a, geo)
        return self.dev[cid]

    def part(self, row):
        ref, cid, x, y = row[:4]
        ref = title(ref, 50)
        points([[x, y]], 1)
        if ref in self.meta:
            raise ValueError("duplicate ref " + ref)
        ang = val(row, 4, 0) % 360
        d, a, g = self.device(cid)
        name = title(
            val(row, 5, a.get("Value") or a.get("Manufacturer Part") or self.inv.db[cid]["displayTitle"])
        )
        part = val(row, 8, g["parts"][0]["part"])
        inf = next((m for m in g["parts"] if m["part"] == part), None)
        if not inf:
            raise ValueError("unknown part " + str(part))
        attrs = dict(
            Footprints="[]",
            Devices="[]",
            Symbols="[]",
            DeviceName=d["DeviceName"],
            FootprintName=a["FootprintName"],
            SymbolName=a["SymbolName"],
            pinClass={},
            differentialPairClass={},
        )
        ident = self.pg.item(
            "COMPONENT", dict(x=x, y=y, rotation=ang, isMirror=False, attrs=attrs, partId=part)
        )
        l, t, r, b = inf["bbox"] or [-10, -10, 10, 10]
        ya = xyrot(l, t, ang)[1] + y
        yb = xyrot(r, b, ang)[1] + y
        vals = {
            k: v for k, v in a.items() if k not in ("FootprintName", "SymbolName") and isinstance(v, str)
        }
        vals.update(
            {
                "Device": d["Device"],
                "Unique ID": "gge" + uid(),
                "Name": name,
                "Designator": ref,
                "Relevance": "[]",
            }
        )
        vis = {
            "Designator": position(ref, val(row, 6, [x, min(ya, yb) - 9]), DARK, 10, True),
            "Name": position(name, val(row, 7, [x, max(ya, yb) + 9]), DARK, 9.5),
        }
        for k, v in vals.items():
            self.pg.attr(ident, k, v, vis.get(k))
        self.meta[ref] = dict(
            ident=ident,
            cid=cid,
            x=x,
            y=y,
            rotation=ang,
            sym=a["Symbol"],
            dev=d["Device"],
            fp=a["Footprint"],
            part=part,
        )
        sy = self.inv.doc(cid, "symbol")
        ids = {
            b["parentId"]: str(b.get("value"))
            for h, b in sy
            if h["type"] == "ATTR" and b.get("key") == "Pin Number"
        }
        for h, b in sy:
            if h["type"] == "PIN" and b.get("partId") == part:
                num = ids[h["id"]]
                dx, dy = xyrot(b["x"], b["y"], ang)
                self.pins[ref, num] = (ident + "-" + h["id"], x + dx, y + dy)

    def noconn(self, row):
        ref, n = row
        if (ref, str(n)) not in self.pins:
            raise ValueError("unknown pin " + str(row))
        pin, x, y = self.pins[ref, str(n)]
        self.pg.item(
            "ATTR",
            dict(
                x=x,
                y=y,
                rotation=0,
                color=None,
                fontFamily=None,
                fontSize=None,
                fontWeight=None,
                italic=None,
                underline=None,
                strikeout=None,
                align="LEFT_BOTTOM",
                value="yes",
                keyVisible=False,
                valueVisible=True,
                key="NO_CONNECT",
                fillColor=None,
                parentId=pin,
            ),
        )

    def wire(self, r):
        net = title(r[0], 90) if r[0] is not None else None
        pts = points(r[1])
        label = val(r, 2, False)
        col = color(val(r, 3, "#008000"))
        width = val(r, 4, 1)
        key = val(r, 5, None)
        if key is not None:
            require(
                type(key) is int and key > 0 and not net and not label,
                "Only bare connected strokes may share an ID",
            )
        first = key not in self.wire_groups
        if first:
            wid = self.pg.item("WIRE", {})
            if key is not None:
                self.wire_groups[key] = wid
        else:
            wid = self.wire_groups[key]
        for a, b in zip(pts, pts[1:]):
            self.pg.item(
                "LINE",
                dict(startX=a[0], startY=a[1], endX=b[0], endY=b[1], lineGroup=wid, **style(width, col)),
            )
        if net:
            self.pg.attr(wid, "NET", net, position(net, label, "#164B86", 10, False))
        if first:
            self.pg.attr(wid, "Relevance", "[]")

    def port(self, r):
        net, x, y = r[:3]
        net = title(net, 90)
        points([[x, y]], 1)
        side = val(r, 3, "R")
        kind = val(r, 4, "port")
        if kind not in ("port", "power", "ground"):
            raise ValueError("port kind: " + str(kind))
        dx, dy = {"L": (-1, 0), "R": (1, 0), "U": (0, -1), "D": (0, 1)}[side]
        key = kind, side
        col = {"port": "#164B86", "ground": "#007556", "power": "#A52525"}[kind]
        dist = 2 if kind == "port" else 7
        if key not in self.flagcache:
            name = kind + " " + side
            su, du, part = uid(), uid(), uid()
            dd = self.new_doc(
                "SYMBOL",
                su,
                dict(title=name, source="", tags=[], description="", docType=19 if kind == "port" else 18),
                part,
            )
            dd.add("PART", dict(title="", BBOX=[-13, -13, 13, 13]), part)
            pin = dd.item(
                "PIN",
                dict(
                    display=True,
                    x=0,
                    y=0,
                    length=dist,
                    rotation={"L": 180, "R": 0, "U": 90, "D": 270}[side],
                    color=col,
                    pinShape="NONE",
                ),
            )
            for k, v in [
                ("Pin Name", "1"),
                ("Pin Number", "1"),
                ("Pin Type", "BI" if kind == "port" else "IN"),
            ]:
                dd.attr(pin, k, v)
            for i, w in enumerate({"port": [1], "power": [7], "ground": [8, 5, 2]}[kind]):
                dd.graphic(
                    dict(
                        kind="poly",
                        pts=[
                            ((dist + i * 3) * dx + dy * w * j, (dist + i * 3) * dy - dx * w * j)
                            for j in [-1, 1]
                        ],
                        w=1.25,
                        col=col,
                        fill=None,
                    )
                )
            dd.attr(part, "Name", "")
            dd.attr(part, "Global Net Name", "")
            self.libs.append(dd.get())
            symbol = link("Symbol", su, name, "")
            device = link("Device", du, name, "")
            self.libs.append(
                self.new_doc(
                    "DEVICE",
                    du,
                    dict(
                        title=name,
                        source="",
                        images=[],
                        tags=[],
                        attributes={**symbol, "Name": "", "Global Net Name": ""},
                    ),
                ).get()
            )
            self.flagcache[key] = (part, symbol, device)
        part, sy, dv = self.flagcache[key]
        attrs = dict(
            Footprints="[]",
            Devices="[]",
            Symbols="[]",
            DeviceName=dv["DeviceName"],
            FootprintName=None,
            SymbolName=sy["SymbolName"],
        )
        ident = self.pg.item(
            "COMPONENT", dict(x=x, y=y, rotation=0, isMirror=False, attrs=attrs, partId=part)
        )
        loc = (
            False
            if kind == "ground"
            else [x + dx * (dist + 4), y + dy * (dist + 8), ("R" if dx < 0 else "L" if dx > 0 else "C")]
        )
        for k, v in [
            ("Symbol", sy["Symbol"]),
            ("Device", dv["Device"]),
            ("Relevance", "[]"),
            ("Global Net Name", net),
        ]:
            self.pg.attr(ident, k, v)
        self.pg.attr(ident, "Name", net, position(net, val(r, 5, loc), col, 10, True))

    def gfx(self, k, r):
        if k == "texts":
            t = position(r[0], r[1:])
            t.update(kind="text", key="")
        elif k == "rects":
            points([r[0:2], r[2:4]])
            t = dict(
                kind="rect",
                l=r[0],
                t=r[1],
                r=r[2],
                b=r[3],
                col=color(val(r, 4, DARK)),
                w=val(r, 5, 1),
                fill=color(val(r, 6, None)),
            )
        elif k == "circles":
            points([r[:2]], 1)
            t = dict(
                kind="circle",
                x=r[0],
                y=r[1],
                r=r[2],
                col=color(val(r, 3, DARK)),
                w=val(r, 4, 1),
                fill=color(val(r, 5, None)),
            )
        else:
            t = dict(
                kind="poly",
                pts=points(r[0]),
                col=color(val(r, 1, DARK)),
                w=val(r, 2, 1),
                fill=color(val(r, 3, None)),
            )
        self.pg.graphic(t)

    def build(self, data):
        allowed = ("rects", "lines", "circles", "parts", "wires", "nc", "ports", "texts")
        if not isinstance(data, dict) or set(data) - set(allowed):
            raise ValueError("sheet keys: " + str(list(data)[:25]))
        if sum(len(a) for a in data.values()) > 4500 or len(data.get("parts", [])) > 350:
            raise ValueError("sheet too large")
        self.letters = any(val(r, 9, None) == "pin-sheet/1" for r in data.get("parts", []))
        self.inv.fetch([r[1] for r in data.get("parts", [])])
        for k in allowed:
            for i, row in enumerate(data.get(k, [])):
                try:
                    if k == "parts":
                        self.part(row)
                    elif k == "wires":
                        self.wire(row)
                    elif k == "nc":
                        self.noconn(row)
                    elif k == "ports":
                        self.port(row)
                    else:
                        self.gfx(k, row)
                except Exception as e:
                    raise ValueError("%s[%d]: %s: %s" % (k, i, type(e).__name__, str(e)[:180])) from None
        w = external_output(self.root / self.name)
        require(not w.exists() and not w.is_symlink(), "Use a new independent project folder")
        folder = w / "sch" / "Main"
        folder.mkdir(parents=True, exist_ok=False)
        idx = project_index(self.name)
        pf = idx["profile"]
        pf["boards"] = {self.board: dict(uuid=self.board, title="Board1", zIndex=1)}
        pf["schematics"] = {
            self.sch: dict(uuid=self.sch, name="Main", board=self.board, source="", **version)
        }
        pf["sheets"] = {
            self.id: dict(uuid=self.id, title="P1", schematic_uuid=self.sch, zIndex=1, source="", **version)
        }
        out(w / (self.name + ".eprj3"), idx)
        out(
            folder / "Main.ecfg",
            self.new_doc(
                "SCH", self.sch, dict(board=self.board, title="Main", source="", zIndex=None)
            ).get(),
        )
        out(folder / "Main.evar", "")
        out(folder / "P1.esch2", "".join(self.libs + [self.pg.get(), self.font_data()]))
        out(self.root / "manifest.json", dict(pid=self.id, index=self.meta))
        return w
