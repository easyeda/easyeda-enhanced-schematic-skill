"""Build a new, empty SCH_PAGE and its SVG preview from an explicit or adaptive frame.

Coordinates in the JSON are Y-up. Both output formats use Y-down. No EDA
session, project manifest, symbols, net names or library objects are needed.
"""
import argparse
from itertools import combinations
import json
import math
from pathlib import Path
import re
import secrets
import time
from xml.etree import ElementTree as ET
from schematic import load, external_output
from svg_output import canvas, serialize
from frame_layout import adaptive, PAPER
from spatial import bounds


# Convert a native type size to the preview's SVG user units.
SVG_FONT_SCALE = 0.87577506949


def validate(frame):
    """Reject ambiguous geometry and fields the two renderers cannot reproduce."""
    def require(ok, reason):
        if not ok:
            raise ValueError(reason)

    def numeric(item, fields):
        for field in fields.split():
            v = item[field]
            require(type(v) in (int, float) and math.isfinite(v), f"Invalid {field}")

    def color(v):
        require(isinstance(v, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", v), "Expected #RRGGBB")

    def module(item):
        i = item["module"]
        require(type(i) is int and 1 <= i <= 20, "Module number must be 1–20")
        return i

    require(isinstance(frame, dict) and set(frame) == {"rectangles", "texts"}
            and all(isinstance(v, list) for v in frame.values()), "Expected frame arrays")
    boxes = {}
    for r in frame["rectangles"]:
        numeric(r, "x top width height radiusX radiusY weight")
        require(r["width"] > 0 and r["height"] > 0 and r["weight"] > 0
                and 0 <= r["radiusX"] <= r["width"] / 2
                and 0 <= r["radiusY"] <= r["height"] / 2, "Invalid rectangle dimensions")
        color(r["stroke"])
        require(r["fill"] == "NONE" and r["fillColor"] is None
                and r["line"] in ("SOLID", "SHORT_DASH"), "Unsupported frame styling")
        role = r["role"]
        require(role in ("outer", "inner", "title", "module"), "Unknown rectangle role")
        key = module(r) if role == "module" else role
        require(key not in boxes, f"Duplicate rectangle {key}")
        boxes[key] = bounds(r)
    count = len(boxes)-3
    require(1 <= count <= 20 and set(boxes) == {"outer","inner","title",*range(1,count+1)},
            "Need outer, inner, title block and consecutively numbered modules")
    blocks = ["title", *range(1, count+1)]
    for key in ["inner", *blocks]:
        x, y, right, top = boxes["outer" if key == "inner" else "inner"]
        a, b, c, d = boxes[key]
        require(x <= a < c <= right and y <= b < d <= top, f"Rectangle {key} outside frame")
    for first, second in combinations(blocks, 2):
        x, y, right, top = boxes[first]
        a, b, c, d = boxes[second]
        require(right <= a or c <= x or top <= b or d <= y, f"Overlap: {first}, {second}")

    headings = set()
    for t in frame["texts"]:
        numeric(t, "x y fontSize")
        color(t["color"])
        require(t["align"] == "LEFT_TOP" and type(t["fontWeight"]) is bool
                and t["fontSize"] > 0, "Expected positive font size, boolean weight and LEFT_TOP")
        for field in ("fontFamily", "value"):
            s = t[field]
            require(isinstance(s, str) and s.strip() and not re.search(
                r"[\x00-\x1f\ud800-\udfff\ufffe\uffff]", s), f"Invalid single-line {field}")
        require(t["role"] in ("heading", "note", "title"), "Unknown text role")
        key = "title" if t["role"] == "title" else module(t)
        if t["role"] == "heading":
            require(key not in headings, f"Duplicate heading {key}")
            headings.add(key)
        x, y, right, top = boxes[key]
        require(x <= t["x"] < right and y + t["fontSize"] <= t["y"] <= top,
                f"Text anchor outside {key}: {t['value']}")
    require(len(headings) == count, "Need one heading per module")


def native(frame, schematic=None, page_name="P1"):
    """Emit SCH_PAGE records. An absent parent gets a fresh, unbound placeholder."""
    validate(frame)
    if not isinstance(page_name,str) or not page_name.strip() or re.search(r"[\x00-\x1f]",page_name):
        raise ValueError("Expected a non-empty, single-line page name")
    if schematic is None:
        schematic = secrets.token_hex(8)
    elif not re.fullmatch(r"[0-9a-fA-F]{16}(?:[0-9a-fA-F]{16})?", schematic):
        raise ValueError("Expected a verified schematic UUID (16 or 32 hex digits)")

    def encode(value):
        out = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return out.replace("|", "\\u007c")  # The page record delimiter is outside JSON.

    lines = []

    def emit(kind, body):
        header = dict(type=kind)
        if kind != "DOCHEAD":
            header.update(ticket=len(lines), id=kind if kind in ("CANVAS", "META") else secrets.token_hex(8))
        if kind in ("RECT", "TEXT"):
            body.update(zIndex=len(lines) - 1, locked=False)
        lines.append(encode(header) + "||" + encode(body) + "|\n")

    stamp = time.time_ns() // 1_000_000
    emit("DOCHEAD", dict(docType="SCH_PAGE", client=secrets.token_hex(8), uuid=secrets.token_hex(8),
                         updateTime=stamp, version=str(stamp), editVersion="4.1.148"))
    emit("CANVAS", dict(originX=0, originY=0))
    emit("META", dict(schematic=schematic, title=page_name, source="", zIndex=1))
    for r in frame["rectangles"]:
        x, bottom, right, top = bounds(r)
        # TSchRect.text is optional. A null-filled TSchText fails strict schema checks.
        emit("RECT", dict(radiusX=r["radiusX"], radiusY=r["radiusY"], dotX1=x, dotX2=right,
                          dotY1=-top, dotY2=-bottom, strokeColor=r["stroke"], strokeStyle=r["line"],
                          fillColor=r["fillColor"], strokeWidth=r["weight"], fillStyle=r["fill"],
                          rotation=0))
    for t in frame["texts"]:
        emit("TEXT", dict(x=t["x"], y=-t["y"], rotation=0, color=t["color"],
                          fontFamily=t["fontFamily"], fontSize=t["fontSize"], fontWeight=t["fontWeight"],
                          italic=False, underline=False, strikeout=False, align=t["align"], value=t["value"],
                          fillColor=t["color"]))
    return "".join(lines)


def svg(frame):
    """Use the source axes for both preview layers. Font fallback depends on the viewer."""
    outer = next(r for r in frame["rectangles"] if r["role"] == "outer")
    pad = outer["weight"] / 2
    view = (outer["x"] - pad, -outer["top"] - pad, outer["width"] + 2 * pad, outer["height"] + 2 * pad)
    root = canvas(
                      viewBox=" ".join(f"{v:g}" for v in view),
                      width=f"{view[2]:g}", height=f"{view[3]:g}", style="background:white")
    paper = next((name for name,size in PAPER.items() if size == (outer["width"],outer["height"])), "")
    ET.SubElement(root, "title").text = (paper+" 原理图分区模板").strip()
    for r in frame["rectangles"]:
        node = ET.SubElement(root, "rect", x=str(r["x"]), y=str(-r["top"]),
                             width=str(r["width"]), height=str(r["height"]), fill="none",
                             rx=str(r["radiusX"]), ry=str(r["radiusY"]), stroke=r["stroke"])
        node.set("stroke-width", str(r["weight"]))
        if r["line"] == "SHORT_DASH":
            node.set("stroke-dasharray", "6,7")
    for t in frame["texts"]:
        node = ET.SubElement(root, "text", x=str(t["x"]), y=str(-t["y"]), dy=str(t["fontSize"]),
                             fill=t["color"])
        # Convert native font size to preview size only.
        node.set("font-size", f'{t["fontSize"] * SVG_FONT_SCALE:.10f}'.rstrip("0").rstrip("."))
        node.set("dominant-baseline", "ideographic")
        node.set("font-weight", "bold" if t["fontWeight"] else "normal")
        node.set("font-family", t["fontFamily"] + ", Microsoft YaHei, Noto Sans CJK SC, sans-serif")
        node.set("xml:space", "preserve")
        node.text = t["value"]
    return serialize(root)


def read_frame(path, no_notes=False):
    frame = load(path)
    validate(frame)
    if no_notes:
        frame["texts"] = [t for t in frame["texts"] if t["role"] != "note"]
    return frame


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("template", type=Path, nargs="?")
    p.add_argument("--plan", type=Path, help="Generate landscape A3/A4 modules in plan order, subject to fit")
    p.add_argument("--json", type=Path, help="New editable frame parameters")
    p.add_argument("--page-name", help="Sheet name for a template, default P1")
    p.add_argument("--source", type=Path, help="New .esch2 page file")
    p.add_argument("--schematic", help="Verified parent schematic UUID for META (default: new placeholder)")
    p.add_argument("--svg", type=Path, help="New SVG preview file")
    p.add_argument("--no-notes", action="store_true", help="Omit small module annotations")
    args = p.parse_args(argv)
    if bool(args.template)==bool(args.plan):
        p.error("Choose one template or --plan")
    if not (args.source or args.svg or args.json):
        p.error("Specify --source, --svg or --json")
    if args.plan and args.page_name:
        p.error("Use sheet.page or target.pageName in an adaptive plan")
    if args.schematic is not None and not args.source:
        p.error("--schematic requires --source")
    try:
        if args.plan:
            plan=load(args.plan)
            if args.no_notes:
                for module in plan["modules"]:
                    module.pop("note",None)
            frame=adaptive(plan)
            validate(frame)
            page_name=plan.get("sheet",{}).get("page",plan.get("target",{}).get("pageName","P1"))
            target=plan.get("target",{})
            if target.get("pageName") and target["pageName"]!=page_name:
                raise ValueError("Sheet name does not match target")
            if args.schematic and target.get("schematic") and target["schematic"]!=args.schematic:
                raise ValueError("Parent schematic does not match target")
        else:
            frame=read_frame(args.template,args.no_notes)
            page_name=args.page_name or "P1"
        outputs = []
        for path, suffix in ((args.source, ".esch2"), (args.svg, ".svg"),(args.json,".json")):
            if path:
                external_output(path)
                if path.suffix.lower() != suffix or path.exists() or not path.parent.is_dir():
                    p.error(f"Use a new {suffix} path in an existing directory: {path}")
                content=(native(frame,args.schematic,page_name) if suffix==".esch2" else
                         svg(frame) if suffix==".svg" else json.dumps(frame,ensure_ascii=False,indent=2)+"\n")
                outputs.append((path, content))
        for path, data in outputs:
            with path.open("x", encoding="utf-8", newline="\n") as f:
                f.write(data)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
