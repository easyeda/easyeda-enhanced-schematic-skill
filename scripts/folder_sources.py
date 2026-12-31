"""Check local eprj3 library copies against their exact source UUIDs. Read only."""
from collections import defaultdict
from hashlib import sha256
from schematic import decode
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError("Folder page: " + message)


def documents(content):
    """A saved .esch2 is a sequence of library documents and one page, with tombstones."""
    docs = {}
    current = None
    for line in content.decode("utf-8-sig").split("\n"):
        if not line.strip():
            continue
        # A terminal tombstone can finish with || (no additional record
        # terminator). Split the separator before stripping a trailing |.
        h, body = line.rstrip("\r").split("||", 1)
        body = body.removesuffix("|")
        h = decode(h)
        kind = h["type"]
        if kind == "DOCHEAD":
            head = decode(body)
            key = head["uuid"]
            require(key and key not in docs, "non-unique document")
            current = {"header": head, "atoms": {}}
            docs[key] = current
        elif kind in ("META", "CANVAS", "COMPONENT", "ATTR", "WIRE", "LINE"):
            require(current is not None, "missing header")
            key = kind, h["id"]
            if body:
                current["atoms"][key] = decode(body)
            else:
                current["atoms"].pop(key, None)
    return docs


def map_copies(snapshot, plan, path, *, match_layout=True, unwired=False):
    """Return evidence, never edit the snapshot, approved plan or netlist."""
    content = Path(path).read_bytes()
    docs = documents(content)
    target = snapshot["target"]
    pages = [k for k, d in docs.items() if d["header"]["docType"] == "SCH_PAGE"]
    require(pages == [target["page"]], "unexpected schematic page")
    atoms = docs[pages[0]]["atoms"]
    if unwired:
        require(not any(kind in ("WIRE", "LINE") for kind, _ in atoms), "saved page is wired")
    meta = atoms["META", "META"]
    axis = atoms.get(("CANVAS", "CANVAS"), {}).get("yAxisDirection", "down")
    require(axis in ("up", "down"), "invalid Y axis")
    require(meta["schematic"] == target["schematic"] and meta["title"] == target["pageName"],
            "page parent or title mismatch")
    attrs = defaultdict(dict)
    for (kind, uid), v in atoms.items():
        if kind == "ATTR" and v.get("key") in ("Device", "Symbol", "Footprint", "Designator",
                                                "Unique ID", "Manufacturer Part", "Supplier Part"):
            entry = attrs[v["parentId"]]
            require(v["key"] not in entry, "ambiguous component attribute")
            entry[v["key"]] = v.get("value")
    ids = {key for kind, key in atoms if kind == "COMPONENT"}
    components = snapshot["components"]
    all_ids = {p["id"] for p in components}
    # During staged editing the file may still contain the original placement and
    # no net flags/ports yet. Never relax the actual part/sheet ID set.
    required = {p["id"] for p in components if p["type"] not in ("netflag", "netport")}
    require(ids == all_ids if match_layout else required <= ids <= all_ids,
            "component inventory changed")
    report = {"fileSHA256": sha256(content).hexdigest(), "parts": {}}
    for part in snapshot["components"]:
        if part["type"] != "part":
            continue
        ref, uid, actual = part["designator"], part["id"], part["native"]
        expected = plan["parts"][ref]
        a = attrs[uid]
        pos = atoms["COMPONENT", uid]
        direction = pos.get("yAxisDirection", axis)
        require(direction in ("up", "down"), ref + " invalid Y axis")
        if match_layout:
            require((pos["x"], pos["y"] if direction == "up" else -pos["y"]) == (part["x"], part["y"])
                    and pos["rotation"] == part["rotation"] and pos["isMirror"] == part["mirror"],
                    ref + " moved")
        require(a["Designator"] == ref and a["Unique ID"] == part["uniqueId"] and
                a["Device"] == actual["device"] and a["Symbol"] == actual["symbol"] and
                a.get("Footprint") in (None, "", actual["footprint"]), ref + " identity mismatch")
        linked = {}
        for k in ("device", "symbol", "footprint"):
            copy_id = actual[k]
            rec = docs[copy_id]
            head = rec["header"]
            metadata = rec["atoms"]["META", "META"]
            require(head["docType"] == k.upper() and head.get("version"), ref + " invalid " + k)
            source = metadata.get("source")
            require(source and source == expected[k] + "|" + expected["libraryUuid"],
                    ref + " " + k + " source differs from the selected library")
            version = expected.get("sourceVersions", {}).get(k)
            require(version is None or version == head["version"], ref + " " + k + " version changed")
            linked[k] = {"local": copy_id, "source": source, "version": head["version"]}
        d = docs[actual["device"]]["atoms"]["META", "META"]["attributes"]
        require(d["Symbol"] == actual["symbol"] and d["Footprint"] == actual["footprint"],
                ref + " library binding mismatch")
        require(d["Manufacturer Part"] == expected["mpn"] == a["Manufacturer Part"] == actual["mpn"],
                ref + " part number mismatch")
        if expected.get("code"):
            require(d["Supplier Part"] == a["Supplier Part"] == expected["code"],
                    ref + " supplier code mismatch")
        report["parts"][ref] = linked
    return report


def connection_records(atoms):
    """Compare wire IDs, oriented segment geometry, component placement and net attributes."""
    axis = atoms.get(("CANVAS", "CANVAS"), {}).get("yAxisDirection", "down")
    result = {}
    for (kind, uid), v in atoms.items():
        direction = v.get("yAxisDirection", axis)
        require(direction in ("up", "down"), "unknown record axis")
        sign = 1 if direction == "up" else -1
        if kind == "WIRE":
            value = ()
        elif kind == "LINE":
            require(("WIRE", v["lineGroup"]) in atoms, "unbound line")
            value = (v["lineGroup"], v["startX"], sign*v["startY"],
                     v["endX"], sign*v["endY"], v.get("strokeWidth"))
        elif kind == "COMPONENT":
            value = (v["x"], sign*v["y"], v.get("rotation", 0), v.get("isMirror", False))
        elif kind == "ATTR" and v.get("key") in (
                "NET", "Global Net Name", "Name", "Designator", "Unique ID", "Symbol", "Device"):
            value = (v.get("parentId"), v["key"], v.get("value"), v.get("valueVisible"),
                     v.get("x"), sign*v["y"] if v.get("y") is not None else None)
        else:
            continue
        result[kind, uid] = value
    return result


def verify_connections(path, expected_hash, live_source, page):
    """Supplement library provenance with a same-file, post-persist connection check."""
    content = Path(path).read_bytes()
    require(sha256(content).hexdigest() == expected_hash, "file changed during verification")
    disk = documents(content)[page]
    live = documents(live_source.encode("utf-8"))[page]
    require(disk["header"]["docType"] == live["header"]["docType"] == "SCH_PAGE",
            "wrong page type")
    expected = connection_records(live["atoms"])
    require(any(k == "LINE" for k, _ in expected), "missing live wires")
    actual = connection_records(disk["atoms"])
    require(actual == expected, "persisted component, wire or label differs from live page")
    return sum(k == "LINE" for k, _ in actual)
