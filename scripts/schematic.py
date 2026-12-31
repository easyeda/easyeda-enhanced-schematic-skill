"""Decode a single, current SCH_PAGE snapshot. All public coordinates are API Y-up."""
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _number(value):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("Non-finite number in JSON")
    return n


def decode(data):
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig")
    return json.loads(data, object_pairs_hook=_unique, parse_float=_number, parse_constant=_number)


def load(path):
    return decode(Path(path).read_bytes())


SKILL_DIR = Path(__file__).resolve().parents[1]


def external_output(path):
    """Keep project artifacts out of the installed skill, even through aliases."""
    path = Path(path)
    resolved = path.resolve()
    if resolved.is_relative_to(SKILL_DIR) or Path(os.path.abspath(path)).is_relative_to(SKILL_DIR):
        raise ValueError("Choose a work directory outside the skill")
    return path


def new_output(path):
    output = external_output(path)
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("Use a new file in an existing external work directory")
    return output


def check_outputs(parser, *paths):
    """Check every destination before any capture, export or editor operation."""
    try:
        for path in paths:
            if path is not None:
                new_output(path)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))


def dump(path, obj):
    with external_output(path).open("x", encoding="utf8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def atom(line):
    head, body = line.rstrip("\r").removesuffix("|").split("||", 1)
    return decode(head), decode(body)


def records(source, page):
    seen = set()
    for i, line in enumerate(source.rstrip("\r\n").split("\n")):
        header, body = atom(line)
        kind = header["type"]
        if not isinstance(body, dict):
            raise ValueError("Expected a materialized page, not an incremental edit log")
        if i == 0:
            if kind != "DOCHEAD" or body.get("docType") != "SCH_PAGE" or body.get("uuid") != page:
                raise ValueError("Source page mismatch")
            continue
        key = header.get("id")
        if kind == "DOCHEAD" or not key or key in seen:
            raise ValueError(f"Expected one stable page. Check line {i+1}")
        if body.get("yAxisDirection") == "up":
            raise ValueError("Unsupported source axis. Verify source coordinates before conversion")
        seen.add(key)
        yield kind, key, body


def normalize(raw, target):
    """Fit canvas components and Source wire/annotation records into one coordinate system."""
    list(records(raw["lastHeader"], target["page"]))
    values = list(records(raw["source"], target["page"]))
    parts = raw["components"]
    ids = {p["id"]: p for p in parts}
    if len(ids) != len(parts) or set(ids) != {i for k, i, v in values if k == "COMPONENT"}:
        raise ValueError("Canvas and source component sets differ")
    wires = {i: dict(id=i, net="", segments=[], labels=[], segmentIds=[], widths=[])
             for k, i, v in values if k == "WIRE"}
    visual = raw.get("visual") or {}
    ink = visual.get("wireInk")
    meta = defaultdict(dict)
    rects, texts, extra = [], [], Counter()
    buses = {i for k, i, v in values if k == "BUS"}
    unbound_lines, bus_lines, graphics = [], [], []
    for k, i, v in values:
        if k == "COMPONENT":
            p = ids[i]
            if (p["x"], p["y"]) != (v["x"], -v["y"]):
                raise ValueError("Coordinate mismatch: " + i)
        elif k == "RECT":
            x, right = sorted((v["dotX1"], v["dotX2"]))
            bottom, y = sorted((-v["dotY1"], -v["dotY2"]))
            rects.append(dict(id=i, x=x, top=y, width=right-x, height=y-bottom,
                              radiusX=v["radiusX"], radiusY=v["radiusY"], stroke=v["strokeColor"],
                              line=v["strokeStyle"], weight=v["strokeWidth"], fill=v["fillStyle"],
                              fillColor=v["fillColor"], rotation=v.get("rotation"),
                              textRotation=(v.get("text") or {}).get("rotation")))
        elif k == "TEXT":
            t = {key: v.get(key) for key in ("x", "rotation", "align", "color", "fontFamily",
                                              "fontSize", "fontWeight", "value", "italic", "underline")}
            texts.append(dict(t, id=i, y=-v["y"]))
        elif k == "ATTR":
            host, key = v.get("parentId"), v.get("key")
            if host in wires and key == "NET":
                name = v.get("value") or ""
                w = wires[host]
                if name and w["net"] and w["net"] != name:
                    raise ValueError("Multiple NET attributes on wire " + host)
                w["net"] = name or w["net"]
                if name and v.get("valueVisible") and None not in (v.get("x"), v.get("y")):
                    w["labels"].append(dict(x=v["x"], y=-v["y"], net=name))
            elif host in ids and key in ("Designator", "Name", "Global Net Name"):
                meta[host][key] = dict(v,attributeId=i)
        elif k == "POLY":
            # Keep graphic endpoints for inspection. They have no electrical edges.
            extra[k] += 1
            points = v.get("points")
            graphic = dict(id=i, endpoints=[])
            if isinstance(points, list) and len(points) >= 2 and v.get("closed") is False:
                pair = (points[0], points[-1])
                if all(isinstance(p,dict) and type(p.get("x")) in (float,int)
                       and type(p.get("y")) in (float,int) for p in pair):
                    graphic["endpoints"] = [[p["x"], -p["y"]] for p in pair]
            graphics.append(graphic)
        elif k == "LINE":
            group = v.get("lineGroup")
            if isinstance(group, str) and group in buses:
                extra["busLine"] += 1
                bus_lines.append(i)
                continue
            if not isinstance(group, str) or group not in wires:
                extra["otherLine"] += 1
                unbound_lines.append(i)
                continue
            wire = wires[group]
            wire["segments"].append(
                [v["startX"], -v["startY"], v["endX"], -v["endY"]])
            wire["segmentIds"].append(i)
            measured = (ink or {}).get(i)
            if ink is not None and (not measured or measured.get("wire") != wire["id"]):
                visual["gaps"].append("Unbound SVG wire segment " + i)
            wire["widths"].append(measured["width"] if measured else v.get("strokeWidth") or 1)
        elif k not in ("CANVAS", "WIRE", "META"):
            extra[k] += 1
    if ink is not None:
        missing = set(ink) - {i for w in wires.values() for i in w["segmentIds"]}
        visual["gaps"].extend("Unmodeled SVG wire segment " + i for i in sorted(missing))
    for p in parts:
        attrs = meta[p["id"]]
        if p["type"] == "netflag" and not p["net"]:
            p["net"] = attrs.get("Global Net Name", {}).get("value")
        p["visible"] = [dict(key=k,id=a["attributeId"],value=a["value"], x=a["x"], y=-a["y"])
                        for k, a in attrs.items() if a.get("valueVisible") and
                        a.get("value") and None not in (a.get("x"), a.get("y"))]
    counts = dict(types=dict(Counter(p["type"] for p in parts)), pins=sum(len(p["pins"]) for p in parts),
                  wires=len(wires), segments=sum(len(w["segments"]) for w in wires.values()),
                  labels=sum(len(w["labels"]) for w in wires.values()),
                  rectangles=len(rects), texts=len(texts))
    import hashlib
    digest = hashlib.sha256(raw["source"].partition("\n")[2].encode("utf8")).hexdigest()
    return dict(schema="sch-snapshot/1", target=target, bodySHA256=digest, counts=counts,
                components=parts, wires=list(wires.values()), rectangles=rects, texts=texts,
                unmodeled=dict(extra), unboundLineIds=unbound_lines, busLineIds=bus_lines,
                graphicPolys=graphics,
                visual=raw.get("visual"), netGaps=raw.get("netGaps"))
