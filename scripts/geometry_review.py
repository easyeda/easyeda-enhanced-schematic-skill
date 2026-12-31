"""Read-only endpoint review for one sch-snapshot/1 page. No inferred netlist."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import json
from math import isfinite
from pathlib import Path
import sys
from schematic import load


def point(x, y):
    if ((type(x) is not int and type(x) is not float)
            or (type(y) is not int and type(y) is not float) or not isfinite(x) or not isfinite(y)):
        raise ValueError(f"Invalid point ({x!r}, {y!r})")
    return x, y


def records(items, kind):
    if not isinstance(items, list):
        raise ValueError(f"Expected a list for {kind}")
    seen = set()
    for item in items:
        uid = item.get("id") if isinstance(item, dict) else None
        if not isinstance(uid, str) or not uid.strip() or uid in seen:
            raise ValueError(f"Missing or duplicate {kind} ID: {uid!r}")
        seen.add(uid)
        yield uid, item


def net(item):
    value = item.get("net")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"Invalid net: {value!r}")
    return value if value.strip() else ""


def review(data):
    if (not isinstance(data, dict) or data.get("schema") != "sch-snapshot/1"
            or not isinstance(data.get("target"), dict)):
        raise ValueError("Expected sch-snapshot/1 with target metadata")
    findings = []
    pins = defaultdict(list)
    markers = defaultdict(list)
    labels = set()
    axes = defaultdict(int)
    labelled_groups = set()
    ends = defaultdict(list)
    runs = defaultdict(list)
    groups = defaultdict(set)
    names = []
    parent = {}

    def note(severity, code, **detail):
        findings.append(dict(severity=severity, code=code, **detail))

    def root(p):
        parent.setdefault(p, p)
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    parts = segments = 0
    for uid, c in records(data["components"], "component"):
        kind = c["type"]
        p = point(c["x"], c["y"])
        if kind == "part":
            parts += 1
            if not c.get("pins"):
                note("gap", "missing_pins", component=uid, at=p)
            for pid, pin in records(c.get("pins", []), f"{uid} pin"):
                at = point(pin["x"], pin["y"])
                nc = pin.get("nc")
                if nc is None:
                    note("gap", "unknown_nc", component=uid, pin=pid, at=at)
                elif type(nc) is not bool:
                    raise ValueError(f"Invalid NC state at {uid} / {pid}")
                pins[at].append(dict(component=uid, designator=c.get("designator"),
                                     pin=pid, number=pin["number"], nc=nc))
        elif kind in ("netflag", "netport"):
            markers[p].append(uid)
            name = net(c)
            if name:
                names.append((p, name, {"marker": uid}))
            else:
                note("gap", "unnamed_marker", marker=uid, at=p)
        elif kind != "sheet":
            note("gap", "unhandled_component", component=uid, type=kind, at=p)

    for uid, wire in records(data["wires"], "wire"):
        name = net(wire)
        if not isinstance(wire["segments"], list):
            raise ValueError(f"Expected segment list at wire {uid}")
        if not wire["segments"]:
            note("gap", "empty_wire", wire=uid)
        for i, coords in enumerate(wire["segments"]):
            if not isinstance(coords, (list, tuple)) or len(coords) != 4:
                raise ValueError(f"Invalid segment {uid} / {i}")
            a, b = point(coords[0],coords[1]), point(coords[2],coords[3])
            ref = dict(wire=uid, segment=i)
            segments += 1
            if a == b:
                note("review", "zero_length", at=a, **ref)
                continue
            if a[0] != b[0] and a[1] != b[1]:
                note("error", "diagonal", start=a, end=b, **ref)
                continue
            # Index a horizontal segment by y and a vertical segment by x.
            axis = 0 if a[1] == b[1] else 1
            lo, hi = sorted((a[axis], b[axis]))
            runs[axis, a[1-axis]].append((lo, hi, ref))
            axes[a] |= 1 << axis
            axes[b] |= 1 << axis
            ends[a].append(ref)
            ends[b].append(ref)
            groups[uid].update((a, b))
            parent[root(b)] = root(a)
            if name:
                names.append((a, name, ref))
        # A visible name can be at a legitimate stub end or offset from it.
        # Give credit only on its own wire. Never join two wires by text.
        if not isinstance(wire.get("labels", []), list):
            raise ValueError(f"Invalid label list at wire {uid}")
        if wire.get("labels"):
            labelled_groups.add(uid)
        for label in wire.get("labels", []):
            at = point(label["x"], label["y"])
            label_name=net(label)
            if label_name and at in groups.get(uid, ()):
                labels.add(at)
                names.append((at, label_name, {"wire": uid, "label": at}))

    if not parts or not pins:
        note("gap", "no_part_pin_coverage")
    if not ends:
        note("gap", "no_usable_segments")
    graphic_ids = []
    for uid, graphic in records(data.get("graphicPolys", []), "graphic polyline"):
        graphic_ids.append(uid)
        # A graphic can visually close a circuit. Retain the real pin and wire
        # findings as well. Never admit graphic vertices to the electrical graph.
        for at in sorted({point(*p) for p in graphic["endpoints"]}):
            if at in pins or at in markers or at in ends:
                note("review", "graphic_endpoint_contact", graphic=uid, at=at,
                     pins=pins.get(at, []), markers=markers.get(at, []), endpoints=ends.get(at, []))
    if data.get("unmodeled") or graphic_ids or data.get("busLineIds") or data.get("unboundLineIds"):
        details = {key: data[key] for key in ("unboundLineIds", "busLineIds") if data.get(key)}
        if graphic_ids:
            details["graphicPolyIds"] = graphic_ids
        note("gap", "unmodeled_records", counts=data.get("unmodeled", {}), **details)
    for key, actual in (("wires", len(data["wires"])), ("segments", segments),
                        ("pins", sum(map(len, pins.values())))):
        if key in data.get("counts", {}) and data["counts"][key] != actual:
            note("gap", "count_mismatch", kind=key, expected=data["counts"][key], actual=actual)
    # The union phase is over. Resolve each endpoint once, then reuse its
    # island for naming, attachment and orphan checks on this page only.
    roots = {p:root(p) for p in ends}
    for uid, vertices in groups.items():
        if len(vertices)>2 and len({roots[p] for p in vertices}) > 1:
            note("review", "disjoint_wire_group", wire=uid)
    # Only shared, exact endpoints join physical islands. Pure crossings,
    # mid-segment contact and labels on distant islands never cause a union.
    islands = defaultdict(dict)
    for at, name, source in names:
        if at in ends:
            group = islands[roots[at]]
            if name not in group:
                group[name] = dict(at=at, **source)
    for sources in islands.values():
        if len(sources) > 1:
            note("error", "net_conflict", sources=sources)

    index = defaultdict(list)
    for x, y in ends.keys() | pins.keys() | markers.keys():
        index[0, y].append(x)
        index[1, x].append(y)
    for (axis, level), spans in runs.items():
        values = sorted(index[axis, level])
        longest = None
        previous = None
        for lo, hi, ref in sorted(spans, key=lambda v: v[:2]):
            if previous and (lo, hi) == previous[:2]:
                note("review", "duplicate", first=previous[2], second=ref)
            elif longest and lo < longest[1]:
                note("review", "overlap", first=longest[2], second=ref)
            previous = lo, hi, ref
            if not longest or hi > longest[1]:
                longest = lo, hi, ref
            for t in values[bisect_right(values, lo):bisect_left(values, hi)]:
                p = (t, level) if axis == 0 else (level, t)
                note("review", "midspan_contact", at=p, through=ref,
                     endpoints=ends.get(p, []), pins=pins.get(p, []), markers=markers.get(p, []))

    for p, contacts in pins.items():
        if len(contacts) > 1:
            # A third wire at a pin pile-up does not create separation.
            note("error", "coincident_pins", at=p, pins=contacts, endpoints=ends.get(p, []))
        for pin in contacts:
            if pin["nc"] and p in ends:
                note("error", "nc_wired", at=p, **pin, endpoints=ends[p])
            elif p not in ends and pin["nc"] is False and len(contacts) == 1 and p not in markers:
                note("review", "pin_without_endpoint", at=p, **pin)
        if p not in ends and (len(contacts) > 1 or p in markers):
            note("review", "direct_contact", at=p, pins=contacts, markers=markers.get(p, []))
    for p, ids in markers.items():
        if len(ids) > 1:
            note("error", "coincident_markers", at=p, markers=ids)
        if p not in ends and p not in pins:
            note("review", "marker_without_endpoint", at=p, markers=ids)
    for p, refs in ends.items():
        if len(refs) == 1 and p not in pins and p not in markers and p not in labels:
            note("review", "unanchored_end", at=p, **refs[0])
        if p in pins or p in markers:
            continue
        ids = {r["wire"] for r in refs}
        # Separate fanouts must not face each other tip-to-tip in empty
        # space. A single continuous WIRE may have ordinary splits and bends.
        if len(refs)==2 and len(ids)==2:
            if ids & labelled_groups or axes[p] in (1,2):
                note("review", "stacked_stub_ends", at=p, endpoints=refs)
    # A closed loop, a layer of duplicates, or two labels can leave no
    # degree-one free end. Such a run still needs an actual component pin.
    components = set(roots.values())
    attached = {roots[p] for p in pins if p in ends}
    open_runs = {roots[p] for p,refs in ends.items() if len(refs)==1 and
                 p not in pins and p not in markers and p not in labels}
    orphaned = components - attached - open_runs
    if orphaned:
        by_island = defaultdict(set)
        for uid, vertices in groups.items():
            for p in vertices:
                r=roots[p]
                if r in orphaned:
                    by_island[r].add(uid)
        for r in sorted(orphaned):
            note("error", "wire_without_pin", at=r, wires=sorted(by_island[r]))

    count = Counter(item["severity"] for item in findings)
    summary = dict(components=len(data["components"]), parts=parts, pins=sum(map(len, pins.values())),
                   wires=len(data["wires"]), segments=segments, islands=len(components),
                   errors=count["error"], review=count["review"], gaps=count["gap"])
    return dict(schema="sch-geometry/1", target=data["target"], summary=summary, findings=findings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        report = review(load(args.snapshot))
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        parser.error(str(exc))
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["summary"]["errors"] > 0)


if __name__ == "__main__":
    sys.exit(main())
