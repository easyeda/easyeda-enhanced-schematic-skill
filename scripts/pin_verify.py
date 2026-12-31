"""Compare one compiled sheet with its independent native export and snapshot."""

import json
from collections import Counter
from pathlib import Path

from part_roles import is_rc
from pin_rules import electrical, interface_review
from pin_sheet import check, load_json
from rc_review import (
    MAX_BODY_GAP,
    MAX_DETOUR,
    MAX_WIRE,
    Page,
    distance,
    envelope_gap,
    xy,
)


def compare(plan, native, snapshot, observation, drc):
    check(plan.get("schema") == "sch-pin-plan/1", "Missing pin plan")
    check(snapshot.get("schema") == "sch-snapshot/1", "Missing native snapshot")
    check(observation.get("schema") == "sch-observation/1", "Run native observation first")
    check(isinstance(drc, list), "Missing native DRC list")
    digest = snapshot.get("bodySHA256")
    check(
        digest
        and digest == observation.get("bodySHA256")
        and snapshot.get("target") == observation.get("target"),
        "Stale observation",
    )
    report = observation["coverage"]
    check(
        all(
            v in observation["checksRun"]
            for v in ("geometry", "physical", "localRC", "connectivity", "wireText")
        ),
        "Incomplete native observation",
    )
    issues = []

    def issue(code, ref="", **info):
        issues.append(dict(code=code, ref=ref, **info))

    page = Page(snapshot)
    table = plan["devices"]
    check(table and isinstance(table, dict), "Empty pin plan")
    check(
        native.get("projectId") and native["projectId"] == snapshot["target"].get("project"),
        "Netlist belongs to a different project",
    )
    if all("pinNames" in d and "nominal" in d for d in table.values()):
        issues.extend(electrical(table, plan["rails"], plan["returns"]))
    else:
        issue("incomplete_pin_roles")
    interface = interface_review(table, plan["rails"], plan["returns"])
    issues.extend(row for row in interface if row.get("blocking"))
    by_uid = native["components"]
    check(isinstance(by_uid, dict) and by_uid, "Empty native inventory")
    refs = {v["props"]["Designator"]: k for k, v in by_uid.items()}
    if len(refs) != len(by_uid) or len(table) != report["parts"]:
        issue("component_count")
    for ref in sorted(set(refs) | set(page.parts) | set(table)):
        if ref not in table or ref not in refs or len(page.parts.get(ref, [])) != 1:
            issue("inventory", ref)
    if snapshot.get("netGaps") != [] or snapshot.get("unmodeled"):
        issue("missing_native_coverage")
    if drc:
        issue("native_drc", count=len(drc), rules=dict(Counter(d.get("rule", "?") for d in drc)))
    observed = observation["findings"]
    if observed or any(report[k] for k in ("errors", "gaps", "review")):
        issue("observation", counts=observation["byCode"])
    counts = Counter()
    native_counts = Counter()
    pins = {}
    rc = set()
    for ref, row in table.items():
        mapping = row["nets"]
        check(mapping, "Missing pin map " + ref)
        if len(mapping) == 2 and is_rc(ref):
            rc.add(ref)
        for name in mapping.values():
            if name:
                counts[name] += 1
        if ref not in refs or len(page.parts.get(ref, [])) != 1:
            continue
        unit = page.parts[ref][0]
        readback = unit["native"]
        item = by_uid[refs[ref]]
        props = item["props"]
        if refs[ref] != unit.get("uniqueId") or props["Unique ID"] != refs[ref]:
            issue("identity", ref)
        if (
            row["id"] != props.get("Supplier Part")
            or not row["mpn"]
            or row["mpn"] != props.get("Manufacturer Part")
        ):
            issue("part_number", ref)
        if row["value"] != props.get("Name"):
            issue("displayed_value", ref)
        labels = {v["key"]: v["value"] for v in unit["visible"]}
        if labels.get("Name") != row["value"] or labels.get("Designator") != ref:
            issue("hidden_legend", ref)
        for key in ("Symbol", "Device", "Footprint"):
            if not props.get(key) or props[key] != readback.get(key.lower()):
                issue("binding", ref, field=key)
        if set(mapping) != set(row["pads"]):
            issue("pin_pad_set", ref)
        n1 = item["pinInfoMap"]
        if "pinNames" in row:
            actual_names = {str(k): str(pin.get("name") or "") for k, pin in n1.items()}
            if actual_names != row["pinNames"]:
                issue("pin_roles", ref)
            if (props.get("Value") or None) != (row.get("nominal") or None):
                issue("nominal_value", ref)
        n2 = {str(x["number"]): x for x in readback["pins"]}
        n3 = {str(x["number"]): x for x in unit["pins"]}
        if (
            len(n2) != len(readback["pins"])
            or len(n3) != len(unit["pins"])
            or any(set(z) != set(mapping) for z in (n1, n2, n3))
        ):
            issue("pin_inventory", ref)
            continue
        for no, want in mapping.items():
            key = ref + "." + no
            pin = n3[no]
            pins[ref, no] = pin
            actual = [n1[no].get("net") or None, n2[no].get("net") or None]
            if actual[0]:
                native_counts[actual[0]] += 1
            if actual != [want, want] or pin.get("nc") is not (want is None):
                issue("pin_net", key, expected=want, actual=actual, nc=pin.get("nc"))
            if want and (xy(pin) not in page.links or page.names[page.node(pin)] != {want.upper()}):
                issue("pin_path", key)
    if len(pins) != report["pins"]:
        issue("pin_count")
    if not counts:
        issue("empty_nets")
    singles = sorted(n for n, count in counts.items() if count == 1)
    if singles:
        issue("one_pin_net", nets=singles)
    links = {r["ref"]: r for r in plan["links"]}
    if len(links) != len(plan["links"]):
        issue("duplicate_anchor")
    for ref in sorted(rc - set(links)):
        issue("missing_rc_anchor", ref)
    proofs = []
    for ref, q in links.items():
        root = q["anchor"]
        chain = set()
        tail = q
        while True:
            r = tail["ref"]
            source = tail["sourceRef"]
            p = tail["pin"]
            u = tail["sourcePin"]
            if (
                r in chain
                or (source, u) not in pins
                or (r, p) not in pins
                or len(table[r]["nets"]) != 2
                or table[r]["nets"][p] != tail["net"]
                or table[source]["nets"][u] != tail["net"]
                or tail["net"] in plan["returns"]
                or not tail["net"]
                or len(set(table[r]["nets"].values())) != 2
                or root not in table
                or table[r]["block"] != table[root]["block"]
            ):
                issue("broken_chain", ref, at=r)
                break
            chain.add(r)
            if source == root and u == q["anchorPin"] and root not in links:
                break
            if (
                source not in links
                or u == links[source]["pin"]
                or links[source]["anchor"] != root
                or links[source]["anchorPin"] != q["anchorPin"]
            ):
                issue("wrong_anchor", ref, at=source)
                break
            tail = links[source]
        a = q["sourceRef"]
        b = q["sourcePin"]
        c = q["pin"]
        if (a, b) not in pins or (ref, c) not in pins:
            continue
        start, end = xy(pins[a, b]), xy(pins[ref, c])
        line = page.route(start, end)
        if not line or page.names[page.root(start)] != {q["net"].upper()}:
            issue("missing_direct_wire", ref, source=a + "." + b)
            continue
        box1, box2 = page.parts[a][0].get("body"), page.parts[ref][0].get("body")
        if not box1 or not box2:
            issue("missing_bounds", ref)
            continue
        length, points = line
        detour = length - distance(start, end)
        gap = envelope_gap(box1, box2)
        detail = dict(length=length, detour=detour, gap=round(gap, 3))
        if length > MAX_WIRE or detour > MAX_DETOUR or gap > MAX_BODY_GAP:
            issue("route_too_far", ref, source=a + "." + b, **detail)
        proofs.append(dict(ref=ref, source=a + "." + b, points=points, **detail))
    nearest = observation.get("nearest") or {}
    rails = sorted(set(plan["rails"]) | set(plan["returns"]))
    detail = dict(
        checks=observation["checksRun"],
        segments=report.get("segments"),
        distinctParts=len({x["props"].get("Supplier Part") for x in by_uid.values()} - {None, ""}),
        supplyPins={name: native_counts[name] for name in rails},
    )
    if nearest.get("clearance") is not None:
        detail["wireText"] = dict(
            ref=(nearest.get("text") or {}).get("ref"),
            net=nearest.get("net"),
            minimum=nearest["clearance"],
            required=nearest.get("required"),
        )
    return dict(
        schema="sch-pin-review/1",
        clean=not issues,
        parts=len(table),
        pins=len(pins),
        nc=sum(p["nc"] is True for p in pins.values()),
        nets=len(counts),
        rc=len(rc),
        rcWired=sum(p["ref"] in rc for p in proofs),
        links=len(proofs),
        maxWire=max((p["length"] for p in proofs), default=0),
        drc=len(drc),
        byCode=observation["byCode"],
        issues=issues,
        interfaceReview=interface,
        evidence=detail,
        proofs=proofs,
    )


def verify(plan, directory, full=False):
    path = Path(directory)
    report = compare(
        load_json(plan),
        *(load_json(path / (k + ".json")) for k in ("net", "snapshot", "observation", "drc")),
    )
    if not full:
        report.pop("proofs")
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("intent")
    parser.add_argument("export")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    result = verify(args.intent, args.export, args.full)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    raise SystemExit(0 if result["clean"] else 1)
