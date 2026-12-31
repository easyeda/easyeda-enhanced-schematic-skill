"""Review module membership and ink bounds from a native schematic snapshot."""
from collections import Counter, defaultdict
from itertools import combinations
from math import hypot, isfinite
from rc_review import envelope_gap, limits
from physical_review import wire_obstacles
from spatial import bounds, selector


def module_style_ok(rect, heading, style="reference"):
    """Custom frames still need a measurable, upright heading and unfilled dashed box."""
    if (rect.get("line") != "SHORT_DASH" or rect.get("rotation") or rect.get("textRotation")
            or rect.get("fill") != "NONE" or heading.get("rotation")
            or not str(heading.get("value") or "").strip()
            or not all(type(x) in (int, float) and isfinite(x) and x > 0
                       for x in (rect.get("weight"), heading.get("fontSize")))):
        return False
    if style == "custom":
        return True
    return (style == "reference" and rect.get("stroke") == "#4A90E2" and rect["weight"] == 1
            and rect.get("radiusX") == rect.get("radiusY") == 4
            and heading.get("color") == "#1565C0" and heading["fontSize"] == 11
            and heading.get("fontWeight") is True and heading.get("align") == "LEFT_TOP"
            and heading.get("fontFamily") == "Arial")


def contains(outer, inner, clearance=0):
    a, b, c, d = outer
    x, y, u, v = inner
    return a+clearance <= x <= u <= c-clearance and b+clearance <= y <= v <= d-clearance


def overlaps(a, b):
    return a[0]<b[2] and b[0]<a[2] and a[1]<b[3] and b[1]<a[3]


def valid(box):
    return (len(box) == 4 and all(type(v) in (int, float) and isfinite(v) for v in box)
            and box[0] < box[2] and box[1] < box[3])


def describe(item):
    return {key: item[key] for key in ("kind", "id", "owner", "content", "box", "ref") if key in item}


_COINCIDENT = {"body": ("pin", "pinText"), "pin": ("body", "nc", "pinText"),
               "pinText": ("body", "pin"), "nc": ("pin",)}


def _near_pairs(ordered):
    # A compact active list wins on small components. For dense pin banks
    # use a second axis to skip rows, preserving the exact x sweep order.
    if len(ordered)<96 or len(ordered)>16384:
        active=[]
        for item in ordered:
            x,y,right,top=item["box"]
            active=[entry for entry in active if entry[0]>x]
            for _,bottom,end,other in active:
                if end>y and bottom<top:
                    yield item,other
            active.append((right,y,top,item))
        return
    from math import floor
    from heapq import heappush, heappop
    active=0
    ends=[]
    rows={}
    wide=0
    for index,item in enumerate(ordered):
        x,y,right,top=item["box"]
        while ends and ends[0][0]<=x:
            active ^= heappop(ends)[1]
        bit=1<<index
        lo,hi=floor(y/32),floor(top/32)
        if hi-lo>64:
            mask=active
            wide |= bit
        else:
            mask=wide
            for row in range(lo,hi+1):
                prior=rows.get(row,0)
                mask |= prior
                rows[row]=prior | bit
            mask &= active
        while mask:
            pick=mask & -mask
            other=ordered[pick.bit_length()-1]
            box=other["box"]
            if box[3]>y and box[1]<top:
                yield item,other
            mask ^= pick
        heappush(ends,(right,bit))
        active |= bit


def collisions(items):
    """Sweep on x. Built-in pin names may lie in their own symbol's body."""
    ordered=sorted(items,key=lambda item:item["box"][0])
    for item,other in _near_pairs(ordered):
        if (item.get("owner") and item["owner"]==other.get("owner")
                and other["kind"] in _COINCIDENT.get(item["kind"],())):
            continue
        yield dict(severity="error", code="overlap", first=describe(other), second=describe(item))


def valid_junction(q):
    return (isinstance(q, dict) and isinstance(q.get("id"), str) and q["id"]
            and all(type(q.get(k)) in (int, float) and isfinite(q[k]) for k in ("x","y","radius"))
            and q["radius"] > 0)


def pin_clearance(clearance, own=None):
    if own is None:
        return clearance
    if type(own) not in (int,float) or not isfinite(own) or own<.25:
        raise ValueError("ownPinClearance must be at least 0.25")
    return min(clearance,own)


def wire_text_findings(data, items, clearance, nearest=None, *, own_pin=None):
    """Compare glyph ink to the entire stroked segment, including bends and junctions."""
    if type(clearance) not in (int, float) or not isfinite(clearance) or clearance < 0:
        raise ValueError("wireTextClearance must be finite and non-negative")
    own=pin_clearance(clearance,own_pin)
    texts = [t for t in items if t["kind"] in ("text", "pinText")]
    nearby = selector(texts,len(data["wires"]))
    nodes = defaultdict(list)
    pin_numbers = defaultdict(set)
    names = {}
    dots = {(q["x"], q["y"]): q for q in ((data.get("visual") or {}).get("junctions") or [])
            if valid_junction(q)}
    best = float("inf") if nearest is not None else 0
    for part in data["components"]:
        if part["type"] != "part":
            continue
        native = {str(v["number"]): v for v in (part.get("native") or {}).get("pins", [])}
        for pin in part["pins"]:
            key = str(pin["number"])
            name = str(part.get("designator") or part["id"]) + "." + key
            p = native.get(key, {})
            names[name] = pin.get("pinName") or p.get("name") or ""
            nodes[pin["x"], pin["y"]].append((name, p.get("net")))
            pin_numbers[pin["x"], pin["y"]].add((part["id"],key))
    reported_dots = set()
    for w in data["wires"]:
        widths = w.get("widths", [w.get("width", 1)] * len(w["segments"]))
        line_ids = w.get("segmentIds", [None] * len(w["segments"]))
        if len(widths) != len(w["segments"]) or len(line_ids) != len(w["segments"]):
            yield dict(code="wire_ink_inventory", severity="gap", wire=w["id"])
            continue
        contacts = None
        for index, coords in enumerate(w["segments"]):
            x,y,u,v = coords
            width = widths[index]
            if type(width) not in (int, float) or not isfinite(width) or width <= 0:
                yield dict(code="wire_ink_width", severity="gap", wire=w["id"], segment=index)
                continue
            if x != u and y != v:  # geometry_review rejects diagonal segments separately.
                continue
            a,b,c,d = min(x,u),min(y,v),max(x,u),max(y,v)
            r = width / 2
            ends = [dots[p] for p in ((x,y), (u,v)) if p in dots]
            radius = max([r] + [q["radius"] for q in ends]) if ends else r
            margin = max(clearance, best) + radius
            x0,y0,x1,y1 = a-margin,b-margin,c+margin,d+margin
            for t in nearby(x0,y0,x1,y1) if nearby else texts:
                left, bottom, right, top = t["box"]
                if right < x0 or left > x1 or top < y0 or bottom > y1:
                    continue
                # Euclidean distance from an axis-aligned segment to the measured text rectangle.
                dist = hypot(max(0, a-right, left-c), max(0, b-top, bottom-d)) - r
                dot = None
                for q in ends:
                    gap = hypot(max(0, left-q["x"], q["x"]-right),
                                max(0, bottom-q["y"], q["y"]-top)) - q["radius"]
                    if gap < dist:
                        dist, dot = gap, q
                # Return a measured minimum even when every letter is clear.
                # Only the library's own pin number at this exact exit may
                # need a tighter tolerance. No exemption for a name or value.
                number=(t.get("owner"),t.get("content"))
                same=t["kind"]=="pinText" and (number in pin_numbers[x,y] or number in pin_numbers[u,v])
                required=own if same else clearance
                failed = dist <= 0 or dist < required
                if not failed and (nearest is None or dist >= best):
                    continue
                if contacts is None:
                    points = {(s[i], s[i+1]) for s in w["segments"] for i in (0, 2)}
                    contacts = sorted({name for p in points for name, net in nodes.get(p,())})
                    nets = sorted({net for p in points for name, net in nodes.get(p,()) if net})
                detail = dict(wire=w["id"], segment=index, lineId=line_ids[index], coords=coords,
                              width=width, net=w.get("net") or (nets[0] if len(nets)==1 else ""),
                              terminals=contacts, pinNames={n:names[n] for n in contacts if names[n]},
                              text=describe(t), junction=dot,
                              clearance=round(max(0.0,dist),6), required=required)
                if nearest is not None and dist < best:
                    nearest.update(detail)
                    best = max(0.0, dist)
                if not failed:
                    continue
                if dot:
                    key = (dot["x"], dot["y"], t["id"], t.get("line", 0))
                    if key in reported_dots:
                        continue
                    reported_dots.add(key)
                yield dict(severity="error", code="wire_text_contact" if dist <= 0 else "wire_text_clearance",
                           **detail)


def ink_gaps(wires, visual):
    ink = visual.get("wireInk")
    count = sum(len(w["segments"]) for w in wires)
    if not count:
        return
    if not isinstance(ink, dict) or len(ink)!=count or not isinstance(visual.get("junctions"),list):
        yield "Legacy or partial snapshot. Re-capture SVG for stroke widths and junctions."
        return
    seen=set()
    for w in wires:
        ids, widths = w.get("segmentIds", []), w.get("widths", [])
        if (len(ids)!=len(w["segments"]) or len(widths)!=len(ids)
                or any(ink.get(uid)!={"width":width,"wire":w["id"]} for uid,width in zip(ids,widths))):
            yield "Wire ink mismatch: " + w["id"]
        seen.update(ids)
    if seen != ink.keys():
        yield "Non-unique or unbound segment ID"
    ends = Counter((seg[i],seg[i+1]) for w in wires for seg in w["segments"] for i in (0,2))
    positions, ids = set(), set()
    for q in visual["junctions"]:
        if not valid_junction(q):
            yield "Invalid SVG junction"
            continue
        p = (q["x"],q["y"])
        if p not in ends or p in positions or q["id"] in ids:
            yield "Unbound or duplicate SVG junction " + q["id"]
        positions.add(p)
        ids.add(q["id"])
    for p, n in ends.items():
        if n >= 3 and p not in positions:
            yield "Missing SVG junction at " + str(p)


def review(data, plan):
    issues = []

    def note(code, severity="error", **fields):
        issues.append(dict(code=code, severity=severity, **fields))

    if data.get("schema") != "sch-snapshot/1":
        raise ValueError("Invalid page")
    visual = data.get("visual") or {}
    if not visual.get("items") or visual.get("gaps") != [] or visual.get("method") != "native-svg-canvas/1":
        note("incomplete_visual", "gap", detail=visual.get("gaps"))
    modules = plan.get("modules", [])
    if not modules:
        note("missing_module_plan", "gap")
    if len({m["title"] for m in modules}) != len(modules):
        note("duplicate_module_title")
    expected = {}
    for m in modules:
        if not m["title"].strip() or not m["members"]:
            note("empty_module", title=m["title"])
        for ref in m["members"]:
            if ref in expected:
                note("multiple_modules", ref=ref)
            expected[ref] = m["title"]

    boxes, all_frames = {}, []
    for rect in data["rectangles"]:
        b = bounds(rect)
        if not valid(b) or rect.get("rotation") or rect.get("textRotation"):
            note("unsupported_frame", "gap", frame=rect["id"])
            continue
        all_frames.append((rect, b))
        if rect["line"] != "SHORT_DASH":
            continue
        candidates = [t for t in data["texts"] if abs(t["x"]-rect["x"]-10) < 0.01
                      and abs(t["y"]-rect["top"]+10) < 0.01]
        if len(candidates) != 1:
            note("module_heading", box=b)
            continue
        t = candidates[0]
        title = t["value"]
        if title in boxes:
            note("duplicate_frame", title=title)
        boxes[title] = b
        if not module_style_ok(rect, t, plan.get("frameStyle", "reference")):
            note("module_style", title=title, box=b)
    for m in modules:
        if m["title"] not in boxes:
            note("missing_frame", title=m["title"])
    for title in boxes.keys() - {m["title"] for m in modules}:
        note("unplanned_module", title=title)
    for (a, left), (b, right) in combinations(boxes.items(), 2):
        if overlaps(left, right):
            note("overlapping_modules", titles=[a,b])
    parts = [p for p in data["components"] if p["type"] == "part"]
    refs = Counter(p["designator"] for p in parts)
    for ref in expected.keys() | refs.keys():
        if not ref or refs[ref] != 1 or ref not in expected:
            note("module_membership", ref=ref, count=refs[ref])
    for ref, rule in plan.get("rc", {}).items():
        for member in [rule["ic"], *rule.get("via", [])]:
            if ref not in expected or expected.get(member) != expected[ref]:
                note("rc_outside_ic_module", ref=ref, member=member)
    # Screen isolated groups even if somebody ran long wires to them.
    limit = limits(plan)["maxRcGap"]
    bodies = {p["designator"]:p["body"] for p in parts if p.get("body")}
    for ref, rule in plan.get("rc", {}).items():
        path = [ref, *rule.get("via", []), rule["ic"]]
        for a, b in zip(path, path[1:]):
            if a in bodies and b in bodies:
                x,y = bodies[a], bodies[b]
                gap = envelope_gap(x,y)
                if gap > limit:
                    note("rc_isolated",ref=ref,pair=[a,b],gap=gap,limit=limit)

    items = []
    by_owner = defaultdict(list)
    by_kind = defaultdict(set)
    count_ids = Counter()
    ids = {p["id"]:p.get("designator") or p.get("net") for p in data["components"]}
    sheets = {p["id"] for p in data["components"] if p["type"]=="sheet"}
    for obj in visual.get("items", []):
        if not valid(obj["box"]) or (obj.get("owner") and obj["owner"] not in ids):
            note("invalid_bounds", "gap", item=obj.get("id"))
            continue
        item = dict(obj, ref=ids.get(obj.get("owner")))
        items.append(item)
        by_owner[item.get("owner")].append(item)
        by_kind[item["kind"]].add(item["id"])
        count_ids[item["id"],item.get("line",0)] += 1
    if any(n > 1 for n in count_ids.values()):
        note("duplicate_visual_id", "gap")
    for t in data["texts"]:
        if t["id"] not in by_kind["text"]:
            note("unmeasured_text", "gap", id=t["id"])
    visible = {i["id"] for i in by_owner[None] if i["kind"] == "text"}
    if len(visible) < len(data["texts"]) + sum(len(w["labels"]) for w in data["wires"]):
        note("unmeasured_net_labels", "gap")
    for p in data["components"]:
        uid, ref = p["id"], p.get("designator")
        attached = by_owner[uid]
        if len({i["id"] for i in attached if i["kind"]=="text"}) < len(p.get("visible", [])):
            note("unmeasured_attribute", "gap", component=uid)
        if uid in sheets:
            continue
        if p["type"] != "part":
            if uid not in by_kind["symbol"]:
                note("unmeasured_symbol", "gap", component=uid)
            continue
        for pin in p["pins"]:
            if pin["id"] not in by_kind["pin"]:
                note("unmeasured_pin", "gap", ref=ref, pin=pin["number"])
        if sum(i["kind"]=="nc" for i in attached) != sum(bool(i["nc"]) for i in p["pins"]):
            note("unmeasured_nc", "gap", ref=ref)
        body = p.get("body") or {}
        box = [body.get(k) for k in ("minX", "minY", "maxX", "maxY")]
        if not valid(box):
            note("unmeasured_body", "gap", ref=ref)
            continue
        # Include half the standard 1-unit symbol outline on each side.
        items.append(dict(kind="body", ref=ref, id=uid, owner=uid,
                          box=[v+delta for v,delta in zip(box,(-.5,-.5,.5,.5))]))
    issues.extend(collisions(items))
    for message in ink_gaps(data["wires"], visual):
        note("incomplete_wire_ink", "gap", detail=message)
    issues.extend(wire_text_findings(data, items, plan.get("wireTextClearance", 1),
                                     own_pin=plan.get("ownPinClearance")))
    # Standalone document annotations may sit in the title block. NET labels may not.
    annotations = {t["id"] for t in data["texts"]}
    for item in items:
        box = item["box"]
        belongs = [title for title,b in boxes.items() if contains(b,box,.5)]
        if item["kind"] == "body":
            wanted = expected.get(item["ref"])
            if belongs != [wanted]:
                note("wrong_module", ref=item["ref"], expected=wanted, actual=belongs, box=box)
        elif item.get("owner") in sheets:
            # Sheet legends are checked for collisions, but not module membership.
            continue
        elif item.get("owner"):
            wanted = expected.get(item.get("ref"))
            if len(belongs) != 1 or (wanted and wanted not in belongs):
                note("outside_module", item=describe(item), expected=wanted)
        elif item["kind"] == "text" and item["id"] not in annotations and len(belongs)!=1:
            note("label_outside_module",item=describe(item))
        for rect,b in all_frames:
            half = (rect.get("weight") or 1)/2
            outer = (b[0]-half,b[1]-half,b[2]+half,b[3]+half)
            if overlaps(outer,box) and not contains(b,box,half):
                note("frame_contact", item=describe(item), frame=rect["id"])
    issues.extend(wire_obstacles(data,items))
    for w in data["wires"]:
        for index,(x,y,u,v) in enumerate(w["segments"]):
            seg = (min(x,u),min(y,v),max(x,u),max(y,v))
            if not any(contains(b,seg,.5) for b in boxes.values()):
                note("wire_outside_module",wire=w["id"],segment=index,box=seg)
    return issues
