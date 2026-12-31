"""Quiet, offline placement and routing planner for a fresh isolated candidate.

python -B scripts/safe_draw.py measured.json plan.json --output trial.json [--diagnose] [--strict-exit]

No native write, no selection or approval changes. A deferred plan contains no
partial drawing commands. The plan is never a substitute for native readback.
"""
import argparse
from collections import Counter, defaultdict
from itertools import pairwise
import json
from pathlib import Path
import sys

import geometry_review
import layout_review
import layout_quality
import physical_review
import rc_review
from draft_layout import arrange, modules, terminal_pair
from physical_review import MIN_LEAD, is_return, positive, xy
from route_grid import pad, route_room, touch
from schematic import dump, load, check_outputs, external_output


def _note(rows,stage,code,**detail):
    """Bound the failure summary. Never return moves, wires or partial proofs."""
    if rows is not None and len(rows)<4:
        entry=dict(stage=stage,code=code,**detail)
        if entry not in rows:
            rows.append(entry)
    return None


def valid_inputs(data,plan,*,readback=False,diagnostics=None):
    def reject(code,**detail):
        _note(diagnostics,"input",code,**detail)
        return False
    if not isinstance(data,dict) or not isinstance(plan,dict):
        return reject("expected_objects")
    if plan.get("layoutMode","balanced") not in ("fast","balanced","quality"):
        return reject("invalid_layout_mode")
    if "boardReview" in plan:
        from board_review import review
        findings=review(plan)["findings"]
        if findings:
            return reject(**findings[0])
    if any(not r.get("terminal") for r in plan.get("rc",{}).values()):
        return reject("missing_rc_terminal")
    visual=data.get("visual") or {}
    if data.get("schema")!="sch-snapshot/1" or not data.get("bodySHA256"):
        return reject("invalid_snapshot")
    if not data["target"].get("page") or data["target"].get("pages",1)!=1:
        return reject("single_page_required")
    if (visual.get("method")!="native-svg-canvas/1" or not visual.get("items")
            or visual.get("gaps")!=[] or data.get("unmodeled")):
        return reject("incomplete_capture")
    target=plan.get("target",{})
    for key in ("project","schematic","page"):
        if not target.get(key) and not target.get(key+"Name"):
            return reject("missing_target",field=key)
        if any(target[k]!=data["target"].get(k) for k in (key,key+"Name") if k in target):
            return reject("target_mismatch",field=key)
    if any(c["type"] not in ("part","netflag","netport","sheet") for c in data["components"]):
        return reject("unsupported_component")
    if not readback and any(c["type"]=="netport" for c in data["components"]):
        # Preserve port direction rather than silently substituting a label.
        return reject("existing_netport")
    annotations={t["id"] for t in data["texts"]}
    seen={t["id"] for t in visual["items"] if t["kind"]=="text" and not t.get("owner")}
    if not annotations<=seen or len(seen)!=len(annotations)+sum(len(w["labels"]) for w in data["wires"]):
        return reject("text_inventory")
    refs=[x for m in plan["modules"] for x in m["members"]]
    if (not refs or len(set(refs))!=len(refs) or set(refs)!=set(plan["parts"]) or
            not set(plan["ics"])<=set(refs) or not set(plan["rc"])<=set(refs)):
        return reject("module_membership")
    links=plan.get("localLinks",{})
    if not isinstance(links,dict):
        return reject("invalid_local_links")
    membership={r:m["title"] for m in plan["modules"] for r in m["members"]}
    returns={n.upper() for n in plan["returns"]}
    for ref,rule in links.items():
        if (ref not in membership or not isinstance(rule,dict)
                or set(rule)!={"pin","to","toPin"} or not all(isinstance(k,str) and k for k in rule.values())
                or rule["to"]==ref or membership.get(rule["to"])!=membership[ref]):
            return reject("invalid_local_link",ref=ref)
        a=plan["parts"][ref]["pinMap"].get(rule["pin"])
        b=plan["parts"][rule["to"]]["pinMap"].get(rule["toPin"])
        if (not a or not b or a.get("nc") or b.get("nc") or a["net"]=="NC"
                or a["net"]!=b["net"] or is_return(a["net"],returns)):
            return reject("local_pin_mismatch",ref=ref,peer=rule["to"])
    for c in data["components"]:
        if c["type"]!="part":
            continue
        ref=c["designator"]
        if ref not in plan["parts"]:
            return reject("unplanned_part",ref=ref)
        part=plan["parts"][ref]
        if (c.get("native") or {}).get("mpn") and part.get("mpn") and c["native"]["mpn"]!=part["mpn"]:
            return reject("mpn_mismatch",ref=ref)
        pins=part["pinMap"]
        if sorted(pins)!=sorted(str(p["number"]) for p in c["pins"]):
            return reject("pin_inventory",ref=ref)
        for pin in c["pins"]:
            declared=pins[str(pin["number"])]
            name=declared["net"]
            if (not isinstance(name,str) or not name or name.strip()!=name or not name.isprintable()
                    or pin["nc"] is not declared.get("nc",name=="NC")
                    or (name=="NC" and not pin["nc"])):
                return reject("invalid_net_or_nc",ref=ref,pin=str(pin["number"]))
    return True


def tasks(placed,plan,part_room,data,*,diagnostics=None):
    def reject(code,**detail):
        return _note(diagnostics,"nets",code,**detail)
    groups=defaultdict(list)
    nets=Counter()
    power=set(plan.get("powerNets",[]))
    returns=set(plan["returns"])
    mode=plan.get("labelPlacement","auto")
    font=plan.get("netFontSize",15)
    if mode not in ("auto","ends") or type(font)!=int or not 9<=font<=18:
        return reject("invalid_label_policy")
    if "powerNets" not in plan:
        power.update(c["net"] for c in data["components"] if c["type"]=="netflag" and c.get("net"))
        power-=returns
    if power & returns:
        return reject("power_return_overlap")
    exports=plan.get("netPorts",{})
    distributed=set(plan.get("distributedPower",[]))
    if not distributed<=power or not isinstance(exports,dict) or set(exports.values())-{"IN","OUT"}:
        return reject("invalid_power_or_port_policy")
    # Keep each mandatory local path intact when a supply is displayed at
    # multiple points. A local bypass capacitor must share an actual wire.
    anchored=set()
    for ref,rule in plan["rc"].items():
        path=[ref,*rule.get("via",[]),rule["ic"]]
        anchored.add((rule["ic"],rule["pin"]))
        if rule.get("terminal"):
            anchored.add((ref,rule["terminal"]))
        else:
            anchored.update((ref,n) for n in plan["parts"][ref]["pinMap"])
        for part in path[1:-1]:
            anchored.update((part,n) for n in plan["parts"][part]["pinMap"])
    for ref,rule in plan.get("localLinks",{}).items():
        anchored.update(((ref,rule["pin"]),(rule["to"],rule["toPin"])))
    directions={}
    seen=set()
    port_index=defaultdict(list)
    for port in placed["ports"]:
        ref=port["ref"]
        port_index[ref].append(port)
        net=plan["parts"][ref]["pinMap"][port["pin"]]["net"]
        nets[net]+=1
        # Each return gets its own local symbol; returns cannot create peers.
        key=ref+":"+port["pin"]
        protected=(ref,port["pin"]) in anchored
        isolate=port["id"] if net in returns else None
        if net in distributed and not protected:
            # Tie adjacent pins of the same part together before adding a flag.
            isolate=("supply",ref)
        if key in exports:
            if protected or net in power|returns:
                return reject("reserved_port_pin",ref=ref,pin=port["pin"])
            seen.add(key)
            isolate=port["id"]
            directions[isolate]=exports[key]
        groups[part_room[ref],net,isolate].append(port)
    if seen!=set(exports):
        return reject("port_pin_missing",key=sorted(set(exports)-seen)[0])
    by_room=defaultdict(list)
    required=defaultdict(list)
    bounds=rc_review.limits(plan)
    for ref,rule in plan["rc"].items():
        peer=(rule.get("via") or [rule["ic"]])[0]
        pair=terminal_pair(ref,port_index[ref],port_index[peer],plan,part_room)
        if not pair:
            return reject("rc_pair_missing",ref=ref)
        a,b=pair
        anchor=plan["parts"][ref]["pinMap"][b["pin"]]["net"]
        allowance=min(bounds["maxRcWire"],rc_review.distance(a["tip"],b["tip"])+bounds["maxRcDetour"])
        required[part_room[ref],anchor].append((a["tip"],b["tip"],allowance))
    for (room,net,isolate),ports in groups.items():
        if isolate in directions:
            if nets[net]<2 and net not in plan.get("externalNets",[]):
                return reject("undeclared_external_port",net=net)
            kind=directions[isolate]
        elif net in returns:
            kind="Ground"
        elif net in power:
            kind="Power"
        elif nets[net]>=2 or net in plan.get("externalNets",[]):
            kind="label"
        else:
            return reject("unpaired_net",net=net,ref=ports[0]["ref"],pin=ports[0]["pin"])
        pairs=required[room,net] if not isolate else []
        by_room[room].append(dict(net=net,kind=kind,ports=ports,allowInline=mode=="auto",font=font,rcPairs=pairs))
    # Preserve local RC priority. Within each routing class keep an explicitly
    # declared pair together, irrespective of its lexical net name order.
    if "boardReview" in plan:
        pair_order={}
        for record in plan["boardReview"].get("differentialPairs",()):
            p,n=record["positive"],record["negative"]
            pair_order[p]=(min(p,n),0)
            pair_order[n]=(min(p,n),1)
        for tasks_in_room in by_room.values():
            for g in tasks_in_room:
                if g["net"] in pair_order:
                    g["pairOrder"]=pair_order[g["net"]]
    if set(by_room)!=set(part_room.values()):
        return reject("module_without_routes")
    return by_room


def project(data,plan,placed,trees):
    """Conservative preview used only to reject candidates, never as native evidence."""
    wires=[]
    markers=[]
    flags=[]
    # arrange() already detached every placed part and item from the original.
    items=list(placed["items"])
    parts=[{k:v for k,v in part.items() if k!="native"} for part in placed["parts"].values()]
    incidence=Counter()
    for index,tree in enumerate(trees,1):
        w=dict(id="draft-wire-"+str(index),net=tree["net"],segments=[],segmentIds=[],widths=[],labels=[])
        for line in tree["lines"]:
            for a,b in pairwise(line):
                incidence[a]+=1
                incidence[b]+=1
                w["segments"].append([*a,*b])
                w["segmentIds"].append(w["id"]+"-"+str(len(w["segments"])))
                w["widths"].append(1)
        marker=tree["marker"]
        uid="draft-end-"+str(index)
        position={key:marker[key] for key in ("x","y","net")}
        if marker["kind"]=="label":
            w["labels"].append(dict(position,rotation=marker.get("rotation",0)))
            items.append(dict(kind="text",id=uid,owner=None,content=marker["net"],box=marker["box"]))
        else:
            kind="netport" if marker["kind"] in ("IN","OUT") else "netflag"
            flags.append(dict(type=kind,id=uid,pins=[],rotation=180 if marker["kind"]=="OUT" else 0,**position))
            items.append(dict(kind="symbol",id=uid,owner=uid,ref=marker["net"],box=marker["box"]))
        command=dict(**position,kind=marker["kind"])
        if marker.get("inline"):
            command["inline"]=marker["inline"]
        if marker.get("rotation"):
            command["rotation"]=marker["rotation"]
        if any(marker.get("textOffset",[])):
            command["textOffset"]=marker["textOffset"]
        if marker["kind"]=="label":
            command["fontSize"]=plan.get("netFontSize",15)
        markers.append(command)
        wires.append(w)
    terminal_tips={p["tip"] for p in placed["ports"]}
    symbols={xy(f) for f in flags}
    dots=[dict(x=p[0],y=p[1],id="draft-dot-"+str(i),radius=3 if n>=3 else 1.5)
          for i,(p,n) in enumerate(incidence.items()) if n>=3 or
          (n==1 and p not in terminal_tips and p not in symbols)]
    scene=dict(schema="sch-snapshot/1",target=data["target"],components=parts+flags,wires=wires,
               unmodeled={},rectangles=data["rectangles"],texts=data["texts"],
               visual=dict(items=items,junctions=dots,method="projected-bounds-only"))
    scene["previewMarkers"]=markers
    return scene,markers


def conflicts(scene,plan,evidence=None):
    items=scene["visual"]["items"]
    yield from geometry_review.review(scene)["findings"]
    page=rc_review.Page(scene)
    yield from physical_review.review(scene,plan,page=page)
    yield from rc_review.review(scene,plan,evidence,page=page)
    yield from layout_review.collisions(items)
    yield from physical_review.wire_obstacles(scene,items)
    yield from layout_review.wire_text_findings(scene,items,plan.get("wireTextClearance",1),
                                                own_pin=plan.get("ownPinClearance"))


def font_plan(data,plan):
    """One page-wide font for signal labels. Never replace an explicit integer size."""
    if plan.get("netFontSize","auto")!="auto":
        return plan
    if len(plan["rc"])<7:
        return dict(plan,netFontSize=15)
    parts={c["designator"]:c["pins"] for c in data["components"] if c["type"]=="part"}
    pins={(ref,str(q["number"])):q for ref,rows in parts.items() for q in rows}
    lanes=defaultdict(set)
    for ref,rule in plan["rc"].items():
        if rule.get("via"):
            continue
        a=pins.get((rule["ic"],rule["pin"]))
        b=pins.get((ref,rule["terminal"]))
        if not a or not b or a.get("side") not in ("left","right") or b.get("side") not in ("top","bottom"):
            continue
        lanes[rule["ic"],a["side"]].add(a["y"])
    for ys in lanes.values():
        run=0
        for y,v in pairwise(sorted(ys)):
            run=run+1 if v-y<65 else 0
            if run>=6:
                return dict(plan,netFontSize=12)
    return dict(plan,netFontSize=15)


def _inputs(data,plan,diagnostics):
    """Validate once for this call. No object survives a change of snapshot."""
    if not valid_inputs(data,plan,diagnostics=diagnostics):
        return None
    plan=font_plan(data,plan)
    def report(stage,**context):
        if diagnostics is not None:
            return lambda code,**detail:_note(diagnostics,stage,code,**context,**detail)
    rooms=modules(data,plan,report=report("frame"))
    membership={r:m["title"] for m in plan["modules"] for r in m["members"]}
    if not rooms:
        return None
    return plan,rooms,membership,report,{}


def compile_candidate(data,plan,variant=0,*,diagnostics=None,seen=None):
    """Return a detached draft and its simulated scene, or no commands."""
    prepared=_inputs(data,plan,diagnostics)
    if prepared is not None:
        return _variant(data,prepared,variant,diagnostics,seen)


def _variant(data,prepared,variant,diagnostics,seen):
    plan,rooms,membership,report,page=prepared
    placed=arrange(data,plan,rooms,membership,variant,report=report("placement"),_page=page)
    if not placed:
        return None
    if seen is not None:
        # Routing does not depend on the placement variant once all moves and
        # attribute deltas are fixed. Do not route identical drawings twice.
        key=(tuple((m["id"],*m["end"]) for m in placed["moves"]),
             tuple((m["id"],m["dx"],m["dy"]) for m in placed["attrs"]))
        if key in seen:
            return None
        seen.add(key)
    groups=tasks(placed,plan,membership,data,diagnostics=diagnostics)
    if not groups:
        return None
    minimum=positive(plan.get("minPowerLead",MIN_LEAD),"minPowerLead")
    clearance=max(2,plan.get("wireTextClearance",1)+.5)
    trees=[]
    for title,rect in rooms.items():
        blocks=[pad(i["box"],clearance) for i in placed["items"] if touch(rect,i["box"])]
        routes=route_room(rect,blocks,groups[title],minimum,report=report("routing",module=title))
        if not routes:
            return None
        trees.extend(routes)
    scene,markers=project(data,plan,placed,trees)
    proof=[]
    issue=next(conflicts(scene,plan,proof),None)
    if issue:
        fields=("ref","designator","pin","ic","length","gap","limit","clearance","required")
        return _note(diagnostics,"verification",issue["code"],**{k:issue[k] for k in fields if k in issue})
    if {p["ref"] for p in proof}!=set(plan["rc"]):
        return _note(diagnostics,"verification","incomplete_rc_paths")
    # Do not issue a mixed editing batch. A mover must stop, remeasure, and
    # replan on a detached, unwired drawing before it can obtain routes.
    move=bool(placed["moves"] or placed["attrs"])
    paths=[] if move else [dict(net=t["net"],line=[n for pt in line for n in pt])
                           for t in trees for line in t["lines"]]
    batch=dict(phase="place" if move else "wire",
               moves=placed["moves"],attributes=placed["attrs"],
               wires=paths,markers=[] if move else markers,
               rcPaths=proof,rcLimits=rc_review.limits(plan),
               netFontSize=plan.get("netFontSize",15),minPowerLead=minimum,quality=layout_quality.measure(trees,placed["parts"],proof),
               verification="recapture" if move else "wire endpoints before symbols, then native capture")
    return batch,scene


def _deferred(base,diagnostics):
    result=dict(base,status="deferred",phase="hold",moves=[],attributes=[],wires=[],markers=[])
    if diagnostics is not None:
        result["diagnostics"]=diagnostics
    return result


def choose(data,plan,*,diagnose=False):
    """Normal operation stays silent. Never emit a partial route or a guessed net."""
    if not isinstance(data,dict):
        data={}
    base=dict(schema="sch-draft/1",target=data.get("target",{}),bodySHA256=data.get("bodySHA256"),
              written=False,scope="isolated-unwired-copy-only")
    # Record only a few distinct failures. Input and frame errors cannot
    # improve with a new placement variant, so stop before retrying those.
    rows=[]
    try:
        mode=plan.get("layoutMode","balanced") if isinstance(plan,dict) else "balanced"
        best=None
        accepted=0
        seen=set()
        prepared=_inputs(data,plan,rows)
        if prepared is None:
            return _deferred(base,rows if diagnose else None),None
        for variant in range(4):
            built=_variant(data,prepared,variant,rows,seen)
            if built:
                accepted+=1
                if best is None or layout_quality.rank(built[0])<layout_quality.rank(best[0]):
                    best=built
                if mode=="fast" or (mode=="balanced" and (layout_quality.clean(best[0]) or accepted>=2)):
                    break
            if rows and rows[-1]["stage"] in ("input","frame","nets"):
                break
            # No alternative can improve a completely fixed placement.
            # Variant zero has the least restrictive component clearance.
            if built and set(plan.get("fixedRefs",()))==plan["parts"].keys():
                break
        if best is not None:
            batch,scene=best
            return dict(base,status="planned",layoutMode=mode,verifiedCandidates=accepted,**batch),scene
    except KeyError as exc:
        _note(rows,"input","missing_key",key=str(exc.args[0])[:120])
    except (TypeError,ValueError,IndexError,AttributeError,OverflowError) as exc:
        _note(rows,"validation","invalid_data",error=type(exc).__name__,detail=str(exc)[:160])
    return _deferred(base,rows if diagnose else None),None


def prepare(data,plan,*,diagnose=False):
    return choose(data,plan,diagnose=diagnose)[0]


def prepare_files(snapshot,plan,*,diagnose=False,preview=None):
    sources=[]
    for field,path in (("snapshot",snapshot),("plan",plan)):
        try:
            sources.append(load(path))
        except (OSError,ValueError) as exc:
            rows=[] if diagnose else None
            if isinstance(exc,OSError):
                _note(rows,"input","unreadable_file",field=field,error=type(exc).__name__)
            elif isinstance(exc,json.JSONDecodeError):
                _note(rows,"input","invalid_json",field=field,line=exc.lineno,column=exc.colno)
            else:
                _note(rows,"input","invalid_json",field=field,detail=str(exc)[:160])
            result=prepare({}, {})
            if rows is not None:
                result["diagnostics"]=rows
            return result
    result,scene=choose(*sources,diagnose=diagnose)
    if preview is not None and scene is not None:
        from draft_preview import render
        drawing=render(scene)
        with external_output(preview).open("x",encoding="utf8",newline="\n") as handle:
            handle.write(drawing)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("plan",type=Path)
    parser.add_argument("--output",type=Path)
    parser.add_argument("--preview",type=Path,help="New simplified offline SVG, only for a complete draft")
    parser.add_argument("--diagnose",action="store_true",
                        help="On hold include up to four distinct, structured diagnostic entries")
    parser.add_argument("--strict-exit",action="store_true",
                        help="Return 1 on hold. A planned offline draft returns 0, not proof of a write.")
    a=parser.parse_args()
    check_outputs(parser,a.output,a.preview)
    if a.preview and (a.preview.suffix.lower()!=".svg" or a.preview.exists()
                      or not a.preview.parent.is_dir()
                      or (a.output and a.preview.resolve()==a.output.resolve())):
        parser.error("Use a distinct new .svg preview in an existing directory")
    if a.output and (a.output.exists() or not a.output.parent.is_dir()):
        parser.error("Use a new draft path in an existing directory")
    try:
        result=prepare_files(a.snapshot,a.plan,diagnose=a.diagnose,preview=a.preview)
        if a.output:
            dump(a.output,result)
        else:
            print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    except (OSError,ValueError) as exc:
        parser.error(str(exc))
    return int(a.strict_exit and result["status"]!="planned")


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
