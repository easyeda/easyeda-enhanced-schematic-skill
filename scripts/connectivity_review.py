"""Cross-check physical wire islands and declared signal ports on a native readback."""
from collections import Counter, defaultdict

from geometry_review import net
from physical_review import is_return
from rc_review import Page, strings, xy


DIRECTIONS = ("IN", "OUT", "BI")


def review(data, plan, *, page=None):
    """Return blocking findings. This pass needs real native pin nets, not projected ink."""
    try:
        return _review(data, plan, page)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        return [dict(code="connectivity_coverage", severity="gap", detail=str(exc))]


def _review(data, plan, page):
    if data["schema"] != "sch-snapshot/1":
        raise ValueError("Expected sch-snapshot/1")
    ports = plan.get("netPorts", {})
    if not isinstance(ports, dict) or not all(isinstance(k, str) for k in ports):
        raise ValueError("netPorts must map ref:pin to a direction")
    for field in ("returns", "powerNets"):
        if not strings(plan.get(field, [])):
            raise ValueError(field + " must contain unique net names")
    returns = {k.upper() for k in plan.get("returns", [])}
    power = set(plan.get("powerNets", []))
    findings = []

    def report(code, severity="error", **detail):
        findings.append(dict(code=code, severity=severity, **detail))

    # Reuse the RC path graph. Equal names and unsplit crossings add no edges.
    # Keep original spelling for comparison with the case-sensitive plan.
    page = page or Page(data)
    names = defaultdict(dict)
    degree = Counter()
    pins = defaultdict(list)
    markers = defaultdict(list)
    by_key = defaultdict(list)
    for wire in data["wires"]:
        roots = set()
        for x, y, u, v in wire["segments"]:
            if (x == u) == (y == v):
                continue  # zero-length / diagonal already reported by geometry_review
            degree.update(((x, y), (u, v)))
            root = page.root((x, y))
            roots.add(root)
            if net(wire):
                names[root].setdefault(net(wire), dict(wire=wire["id"], at=(x, y)))
        # A moved NET attribute still belongs to its own WIRE. Never attach it
        # to an unrelated island underneath the text.
        for label in wire.get("labels", []):
            if net(label):
                for root in roots:
                    names[root].setdefault(net(label), dict(wire=wire["id"], label=xy(label)))

    for part in data["components"]:
        kind = part["type"]
        if kind in ("netport", "netflag"):
            root = page.node(part)
            markers[root].append(part)
            name = net(part)
            if name:
                names[root].setdefault(name, dict(marker=part["id"], at=xy(part)))
            ground = is_return(name, returns)
            if kind == "netport":
                if name in power or ground:
                    report("port_on_supply", marker=part["id"], net=name, at=xy(part))
                if part.get("direction") not in DIRECTIONS:
                    report("port_direction_unknown", "gap", marker=part["id"], at=xy(part),
                           evidence=part.get("directionEvidence"))
            elif "powerNets" in plan and name not in power and not ground:
                report("flag_on_signal", marker=part["id"], net=name, at=xy(part))
            continue
        if kind != "part":
            continue
        native = defaultdict(list)
        for row in (part.get("native") or {}).get("pins", []):
            native[row["number"]].append(net(row))
        for pin in part["pins"]:
            key = part["designator"] + ":" + pin["number"]
            at = xy(pin)
            root = page.root(at)
            by_key[key].append((root, pin))
            if at not in degree:
                continue
            pins[root].append(key)
            values = native[pin["number"]]
            if pin.get("nc") is False and (len(values) != 1 or not values[0]):
                report("island_pin_net_missing", "gap", pin=key, at=at)
            for value in values:
                if value:
                    names[root].setdefault(value, dict(pin=key, at=at))

    for root, sources in sorted(names.items()):
        if len(sources) > 1:
            report("island_net_conflict", sources=sources, pins=sorted(pins[root]),
                   markers=sorted(m["id"] for m in markers[root]))

    # A planned export is one independent, unbranched wire from the specified
    # pin to one port. A matching label or another pin on the same net is insufficient.
    tips = defaultdict(set)
    branches = set()
    for at, count in degree.items():
        if count == 1:
            tips[page.root(at)].add(at)
        elif count > 2:
            branches.add(page.root(at))
    bound = set()
    for key, direction in sorted(ports.items()):
        ref, _, number = key.rpartition(":")
        rule = plan.get("parts", {}).get(ref, {}).get("pinMap", {}).get(number)
        if not ref or not number or direction not in DIRECTIONS or not rule or not net(rule):
            report("invalid_port_plan", "gap", pin=key, expected=direction)
            continue
        expected = net(rule)
        if rule.get("nc", expected == "NC") or expected in power or is_return(expected, returns):
            report("invalid_port_net", pin=key, net=expected)
            continue
        if len(by_key[key]) != 1:
            report("port_pin_inventory", "gap", pin=key, count=len(by_key[key]))
            continue
        root, pin = by_key[key][0]
        exports = [m for m in markers[root] if m["type"] == "netport"]
        if len(exports) != 1:
            report("port_missing" if not exports else "port_ambiguous", pin=key,
                   expected=expected, at=xy(pin), markers=sorted(m["id"] for m in exports))
            continue
        port = exports[0]
        uid = port["id"]
        if (pin.get("nc") is not False or pins[root] != [key] or len(markers[root]) != 1
                or uid in bound or root in branches or xy(pin) == xy(port)
                or tips[root] != {xy(pin), xy(port)}):
            report("port_not_dedicated", pin=key, marker=uid, at=xy(port), pins=sorted(pins[root]))
        bound.add(uid)
        if net(port) != expected:
            report("port_net_mismatch", pin=key, marker=uid, expected=expected, actual=net(port))
        if port.get("direction") in DIRECTIONS and port["direction"] != direction:
            report("port_direction_mismatch", pin=key, marker=uid, expected=direction,
                   actual=port["direction"])
    if "netPorts" in plan or "parts" in plan:
        for group in markers.values():
            for marker in group:
                if marker["type"] == "netport" and marker["id"] not in bound:
                    report("unplanned_port", marker=marker["id"], net=net(marker), at=xy(marker))
    return findings
