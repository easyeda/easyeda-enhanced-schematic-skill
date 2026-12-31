"""Plan short, straight exits from explicitly selected free pins. No editor calls.

python -B scripts/fanout_plan.py snapshot.json request.json
Use a list of designator, pin, net and kind records with optional length.
Kinds: label, ground, power, port (direction IN, OUT or BI). API Y increases up.
"""
import argparse
import json
import math
import sys
from pathlib import Path
from collections import Counter, defaultdict
from itertools import combinations

from schematic import dump, load, check_outputs
from spatial import bounds as frame_bounds
from part_roles import is_passive
from rc_review import review as rc_review
from physical_review import DEFAULT_LEAD, MIN_LEAD
from route_grid import inside, marker_box, pad, touch


# Unit vectors and counterclockwise rotation from the upright Power symbol.
SIDES = {"top": (0, 1, 0), "left": (-1, 0, 90),
         "bottom": (0, -1, 180), "right": (1, 0, 270)}


def finite(n):
    return type(n) in (int, float) and math.isfinite(n)


def bounds(x, y, u, v):
    if not all(map(finite, (x, y, u, v))):
        raise ValueError("Expected finite coordinates")
    return min(x, u), min(y, v), max(x, u), max(y, v)


def touches(a, b):
    # Exact for closed axis-aligned segments, points and boxes.
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def scene(snapshot):
    parts, obstacles = defaultdict(list), []
    for c in snapshot["components"]:
        if c["type"] != "part":
            obstacles.append((bounds(c["x"], c["y"], c["x"], c["y"]), "marker", c["id"]))
            continue
        parts[c["designator"]].append(c)
        b = c.get("body")
        if not b:
            raise ValueError(f'Missing component bounds for {c["id"]}')
        obstacles.append((bounds(b["minX"], b["minY"], b["maxX"], b["maxY"]), "body", c["id"]))
        for p in c["pins"]:
            obstacles.append((bounds(p["x"], p["y"], p["x"], p["y"]), "pin", p))
    for obj in (snapshot.get("visual") or {}).get("items",[]):
        if obj["kind"] in {"symbol","pin","nc","text","pinText"}:
            obstacles.append((bounds(*obj["box"]),"bar" if obj["kind"]=="pin" else obj["kind"],obj["id"]))
    for dot in (snapshot.get("visual") or {}).get("junctions",[]):
        radius=dot["radius"]
        if not finite(radius) or radius<=0:
            raise ValueError("Invalid junction")
        obstacles.append((pad(bounds(dot["x"],dot["y"],dot["x"],dot["y"]),radius),"dot",dot["id"]))
    for w in snapshot["wires"]:
        widths=w.get("widths",[])
        for index,seg in enumerate(w["segments"]):
            # The bounding box conservatively blocks non-orthogonal legacy lines.
            stroke=widths[index] if index<len(widths) else 1
            if not finite(stroke) or stroke<=0:
                raise ValueError("Invalid wire width")
            obstacles.append((pad(bounds(*seg),stroke/2), "wire", w["id"]))
        for label in w.get("labels", []):
            obstacles.append((bounds(label["x"], label["y"], label["x"], label["y"]), "label", w["id"]))
    return parts, obstacles


def marker_space(kind,name,x,y,dx,dy):
    if kind=="label":
        return marker_box(kind,name,(x,y))
    # Rotate both the stem and its ink envelope. An anchor point alone is
    # insufficient to exclude an overlap with a MOS symbol or another flag.
    span=11 if kind=="ground" else max(9,5*len(name)+3)
    reach=21 if kind!="port" else max(35,13*len(name)+10)
    if dx:
        return (min(x,x+dx*reach)-.5,y-span,max(x,x+dx*reach)+.5,y+span)
    return (x-span,min(y,y+dy*reach)-.5,x+span,max(y,y+dy*reach)+.5)


def validate_request(r):
    if not isinstance(r, dict) or set(r) - {"designator", "pin", "net", "kind", "length", "direction"}:
        raise ValueError("Expected a request object with only supported keys")
    for k in ("designator", "pin", "net", "kind"):
        s = r.get(k)
        if not isinstance(s, str) or not s.strip() or s != s.strip() or not s.isprintable():
            raise ValueError(f"Expected a non-empty string for {k}")
    if r["kind"] not in ("label", "power", "ground", "port"):
        raise ValueError("Unknown kind")
    if r["kind"] == "port":
        if r.get("direction") not in ("IN", "OUT", "BI"):
            raise ValueError("Set port direction to IN, OUT or BI")
    elif "direction" in r:
        raise ValueError("Only ports accept direction")
    if "length" in r and (not finite(r["length"]) or r["length"]<0 or
                          (r["length"]==0 and r["kind"] not in ("power","ground"))):
        raise ValueError("Length must be finite and positive")


def plan(snapshot, requests, *, measured=None, policy=None):
    if snapshot.get("schema") != "sch-snapshot/1" or snapshot.get("unmodeled"):
        raise ValueError("Need a sch-snapshot/1 page without unmodeled primitives")
    if not isinstance(requests, list) or not requests:
        raise ValueError("Expected a non-empty JSON array")
    for r in requests:
        validate_request(r)
    parts, obstacles = measured if measured is not None else scene(snapshot)
    # A series of one-pin commands must never turn an RC into two labels.
    # On pages containing passives only permit auxiliary IC/connector exits
    # after all physical RC paths have been checked on the same capture.
    passive={r for r in parts if is_passive(r,policy or {})}|set((policy or {}).get("rc",{}))
    if passive and (not policy or any(r["designator"] in passive for r in requests)
                    or rc_review(snapshot,policy)):
        return dict(schema="sch-fanout/1",target=snapshot["target"],bodySHA256=snapshot["bodySHA256"],
                    written=False,candidates=[],blocked=[dict(index=i,reason="requires_rc_routes")
                    for i in range(len(requests))],pending=[])
    counts = Counter((r["designator"], r["pin"]) for r in requests)
    blocked, proposals = [], []
    for i, r in enumerate(requests):
        ref, number = r["designator"], r["pin"]
        item = dict(index=i, designator=ref, pin=number, net=r["net"], kind=r["kind"])
        if counts[ref, number] > 1:
            blocked.append(dict(item, reason="duplicate_request"))
            continue
        if len(parts[ref]) != 1:
            blocked.append(dict(item, reason="part_not_unique", matches=len(parts[ref])))
            continue
        part = parts[ref][0]
        pins = [p for p in part["pins"] if p["number"] == number]
        if len(pins) != 1:
            blocked.append(dict(item, reason="pin_not_unique", matches=len(pins)))
            continue
        p = pins[0]
        item.update(componentId=part["id"], pinId=p["id"], start=[p["x"], p["y"]])
        if p.get("nc") is not False or p.get("side") not in SIDES:
            reason = "no_connect" if p.get("nc") else "unknown_nc_or_side"
            blocked.append(dict(item, reason=reason))
            continue
        dx, dy, angle = SIDES[p["side"]]
        flag = r["kind"] in ("power", "ground")
        length = r.get("length", DEFAULT_LEAD if flag else 45)
        if flag and length<MIN_LEAD:
            length=DEFAULT_LEAD
        x, y = p["x"] + dx * length, p["y"] + dy * length
        line = [p["x"], p["y"], x, y]
        box = bounds(*line)
        mark = marker_space(r["kind"],r["net"],x,y,dx,dy)
        if line[:2] == line[2:]:
            raise ValueError("Degenerate lead length")
        hits = [dict(kind=k, id=obj["id"] if k == "pin" else obj)
                for b, k, obj in obstacles if obj is not p and not (k=="bar" and obj==p["id"])
                and (touches(pad(box,1.5),b) or touches(pad(mark,1),b))]
        if hits:
            blocked.append(dict(item, reason="occupied", hits=hits))
            continue
        marker = dict(x=x, y=y, net=r["net"], kind=r["kind"])
        if flag:
            marker["type"] = "Power" if r["kind"] == "power" else "Ground"
            marker["rotation"] = angle if r["kind"] == "power" else (angle + 180) % 360
        if r["kind"] == "port":
            marker["direction"] = r["direction"]
        proposals.append(((pad(box,1.5),pad(mark,1)), dict(item, line=line, marker=marker, side=p["side"])))

    clashes = defaultdict(list)
    for (a, u), (b, v) in combinations(proposals, 2):
        if any(touches(x,y) for x in a for y in b):
            clashes[u["index"]].append(v["index"])
            clashes[v["index"]].append(u["index"])
    candidates = []
    for _, item in proposals:
        if item["index"] in clashes:
            blocked.append(dict(item, reason="candidate_collision", others=clashes[item["index"]]))
        else:
            candidates.append(item)
    return dict(schema="sch-fanout/1", target=snapshot["target"], bodySHA256=snapshot["bodySHA256"],
                written=False, candidates=candidates, blocked=sorted(blocked, key=lambda e: e["index"]),
                pending=["marker orientation and clearance", "text and frame clearance",
                         "pin assignments and native netlist", "native DRC"])


def choose(options):
    """Try the most constrained pin first. Never release a partial assignment."""
    order=sorted(options,key=lambda i:(len(options[i]),i))
    selected={}
    trials=0
    cursor=[0]*len(order)
    pos=0
    while 0<=pos<len(order) and trials<8192:
        i=order[pos]
        selected.pop(i,None)
        if cursor[pos]>=len(options[i]):
            cursor[pos]=0
            pos-=1
            continue
        ink,item=options[i][cursor[pos]]
        cursor[pos]+=1
        trials+=1
        if any(touch(a,b) for a in ink for boxes,_ in selected.values() for b in boxes):
            continue
        selected[i]=ink,item
        pos+=1
    return [selected[i][1] for i in sorted(selected)] if pos==len(order) else []


def prepare(snapshot,requests,policy=None):
    """Quiet default for straight exits. Use safe_draw for multi-bend routes."""
    result=dict(schema="sch-fanout/1",written=False,status="deferred",candidates=[])
    try:
        visual=snapshot.get("visual") or {}
        if (visual.get("method")!="native-svg-canvas/1" or visual.get("gaps")!=[] or not visual.get("items")
                or not snapshot.get("bodySHA256") or not isinstance(requests,list) or not requests):
            return result
        result.update(target=snapshot["target"],bodySHA256=snapshot["bodySHA256"])
        measured=scene(snapshot)
        frames=[pad(frame_bounds(r),-3) for r in snapshot["rectangles"] if r["line"]=="SHORT_DASH"]
        if not frames:
            return result
        choices={}
        seen=set()
        for i,r in enumerate(requests):
            validate_request(r)
            key=(r["designator"],r["pin"])
            if key in seen:
                return result
            seen.add(key)
            flag=r["kind"] in ("power","ground")
            start=r.get("length",DEFAULT_LEAD if flag else 45)
            if flag and start<MIN_LEAD:
                start=DEFAULT_LEAD
            choices[i]=[]
            lengths=[start]+[start+sign*n for n in (5,10,15,20,25,30,40,55,75) for sign in (-1,1)]
            for length in dict.fromkeys(lengths+[45,40,DEFAULT_LEAD,MIN_LEAD]):
                if length<MIN_LEAD:
                    continue
                raw=plan(snapshot,[dict(r,length=length)],measured=measured,policy=policy)
                if not raw["candidates"]:
                    if raw["blocked"][0]["reason"]!="occupied":
                        return result
                    continue
                item=dict(raw["candidates"][0],index=i)
                x,y,u,v=item["line"]
                dx,dy,_=SIDES[item["side"]]
                mark=marker_space(item["kind"],item["net"],u,v,dx,dy)
                bar=pad(bounds(x,y,u,v),1.5)
                if item["kind"]=="label" and touch(bar,mark):
                    continue
                ink=bar,pad(mark,1)
                rooms=[room for room in frames if inside(room,(x,y,x,y))]
                if len(rooms)==1 and all(inside(rooms[0],b) for b in ink):
                    choices[i].append((ink,item))
            if not choices[i]:
                return result
        items=choose(choices)
        if items:
            result.update(status="planned",candidates=items)
    except (OSError,AttributeError,TypeError,ValueError,KeyError,IndexError,OverflowError):
        pass
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("request")
    parser.add_argument("--output",type=Path)
    parser.add_argument("--plan",type=Path,help="Required for auxiliary exits on a page containing RC parts")
    parser.add_argument("--diagnose",action="store_true",help="Inspect exact requested lengths without retrying")
    args = parser.parse_args()
    check_outputs(parser, args.output)
    try:
        action=plan if args.diagnose else prepare
        result=action(load(args.snapshot),load(args.request),policy=load(args.plan) if args.plan else None)
    except (OSError, AttributeError, TypeError, ValueError, KeyError, OverflowError) as exc:
        if args.diagnose:
            parser.error(str(exc))
        result=prepare({},[])
    if args.output:
        dump(args.output,result)
    else:
        print(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
    return int(args.diagnose and bool(result["blocked"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
