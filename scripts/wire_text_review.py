"""Standalone, read-only wire/lettering check. No selection plan or approvals needed."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from layout_review import valid, wire_text_findings, ink_gaps, collisions
from schematic import load


def review(data, clearance=1, *, check_pairs=False):
    if data.get("schema") != "sch-snapshot/1":
        raise ValueError("Not a single-sheet schematic snapshot")
    visual = data.get("visual") or {}
    owners = {p["id"]: p.get("designator") or p.get("net") for p in data["components"]}
    texts, issues = [], []
    def gap(detail):
        issues.append(dict(code="incomplete_wire_text_coverage",severity="gap",detail=detail))
    if visual.get("method") != "native-svg-canvas/1" or visual.get("gaps") != []:
        gap("Missing SVG ink bounds or incomplete capture")
    if data.get("unmodeled"):
        gap("Unmodeled primitives in page")
    for t in visual.get("items", []):
        if t.get("kind") not in ("text", "pinText"):
            continue
        if not valid(t.get("box", [])) or (t.get("owner") and t["owner"] not in owners):
            gap("Invalid text bounds or owner: " + str(t.get("id")))
            continue
        texts.append(dict(t, ref=owners.get(t.get("owner"))))
    seen = {t["id"] for t in texts}
    if any(t["id"] not in seen for t in data["texts"]):
        gap("Missing annotation")
    if len({t["id"] for t in texts if not t.get("owner")}) < (
            len(data["texts"]) + sum(len(w["labels"]) for w in data["wires"])):
        gap("Missing net label")
    owned = {}
    for t in texts:
        if t["kind"]=="text":
            owned.setdefault(t.get("owner"),set()).add(t["id"])
    for p in data["components"]:
        if len(owned.get(p["id"],())) < len(p.get("visible", [])):
            gap("Missing visible component attribute: " + p["id"])
    count = sum(len(w["segments"]) for w in data["wires"])
    if count == 0 or not texts or data.get("counts", {}).get("segments", count) != count:
        gap("Check segment and text coverage")
    if any(x!=u and y!=v for w in data["wires"] for x,y,u,v in w["segments"]):
        gap("Diagonal wire requires geometry review")
    for detail in ink_gaps(data["wires"], visual):
        gap(detail)
    nearest = {}
    if check_pairs:
        issues.extend(dict(row,code="text_overlap") for row in collisions(texts))
    issues.extend(wire_text_findings(data, texts, clearance, nearest))
    complete = not any(i["severity"]=="gap" for i in issues)
    return dict(schema="sch-wire-text/1", page=data["target"]["page"], clear=not issues,
                requiredClearance=clearance, segments=count, textLines=len(texts),
                nodes=len(visual.get("junctions") or []), nearest=nearest if complete else None,
                byCode=dict(Counter(i["code"] for i in issues)),
                findings=issues)


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("--clearance",type=float,default=1)
    args=parser.parse_args()
    try:
        result=review(load(args.snapshot),args.clearance)
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        parser.error(str(exc))
    sys.exit(0 if result["clear"] else 1)
