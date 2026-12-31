"""Reserve measured part, pin, text and exit space before drawing any wiring."""
from collections import Counter, defaultdict
from math import ceil

from spatial import bounds
import layout_review
from layout_review import collisions, valid, pin_clearance
from rc_review import distance, envelope_gap, limits
from physical_review import OUT, body_box, box_gap, positive, line_box, spacing, xy
from part_roles import is_connector
from route_grid import GRID, add, inside, pad, shift, touch, marker_box


def modules(snapshot,plan,*,report=None):
    def reject(code, **detail):
        if report:
            report(code, **detail)
        return {}
    style=plan.get("frameStyle","reference")
    if style not in ("reference","custom"):
        return reject("unknown_frame_style")
    result={}
    for rect in snapshot["rectangles"]:
        if rect["line"]!="SHORT_DASH":
            continue
        heading=[t for t in snapshot["texts"] if abs(t["x"]-rect["x"]-10)<.01
                 and abs(t["y"]-rect["top"]+10)<.01]
        if len(heading)!=1 or rect.get("rotation") or rect.get("textRotation"):
            return reject("module_heading",frame=rect["id"])
        title=heading[0]["value"]
        if not layout_review.module_style_ok(rect,heading[0],style):
            return reject("module_style",frame=rect["id"],title=title,frameStyle=style)
        b=bounds(rect)
        if not valid(b) or title in result or any(touch(b,x) for x in result.values()):
            return reject("module_bounds_or_duplicate",title=title)
        result[title]=b
    if set(result)!={m["title"] for m in plan["modules"]} or len(result)!=len(plan["modules"]):
        return reject("module_inventory",expected=len(plan["modules"]),actual=len(result))
    return {m["title"]:pad(result[m["title"]],-5) for m in plan["modules"]}


def offsets(limit,step=GRID):
    """Zero first, then a Manhattan spiral, preferring short axial translations."""
    yield 0,0
    for n in range(step,limit+1,step):
        for x in range(0,n+1,step):
            y=n-x
            for sign_x in ((1,-1) if x else (1,)):
                for sign_y in ((-1,1) if y else (1,)):
                    yield x*sign_x,y*sign_y


def exits(part,step=10):
    result=[]
    for pin in part["pins"]:
        if pin["nc"] is True:
            continue
        if pin["nc"] is not False or pin.get("side") not in OUT:
            return None
        tip=xy(pin)
        start=add(tip,OUT[pin["side"]],step)
        result.append(dict(ref=part["designator"],pin=str(pin["number"]),
                           side=pin["side"],tip=tip,start=start,id=pin["id"]))
    return result


def clear_attributes(part,items,ports,clearance=1,own_pin=None,hints=None):
    """Translate only external name/designator glyphs, never hide pin text or NC marks."""
    # draw_stage.js may only modify a visible Designator or Name attribute.
    # Other text (e.g. a custom library field) must remain an obstacle.
    movable={row["id"] for row in part.get("visible",[])
             if row.get("id") and row.get("key") in ("Name","Designator")}
    # Synthetic / legacy snapshots can lack IDs. Only a unique, unambiguous
    # name/designator with one matching text item can use that fallback.
    rows=part.get("visible",[])
    if len(rows)==1 and not rows[0].get("id") and rows[0].get("key") in ("Name","Designator"):
        ids={i["id"] for i in items if i["kind"]=="text"}
        if len(ids)==1:
            movable.update(ids)
    main=[i for i in items if i["kind"]!="text" or i["id"] not in movable]
    axes=[line_box(p["tip"],p["start"]) for p in ports]
    bars=[pad(axis,1.5) for axis in axes]
    own_limit=pin_clearance(clearance,own_pin)
    if any(collisions(main)):
        return None
    if len(ports)>=20:
        from spatial import selector
        nearby=selector(main,len(ports))
    else:
        nearby=None
    for p,b,axis in zip(ports,bars,axes):
        # Most glyphs are for distant pins. A padded bounding rectangle is
        # a conservative filter, followed by the original Euclidean test.
        vicinity=b if clearance<=1 else pad(axis,clearance+.5)
        for item in nearby(*vicinity) if nearby else main:
            if not touch(vicinity,item["box"]):
                continue
            if item["kind"]=="pinText":
                gap=box_gap(axis,item["box"])-.5
                own=(item.get("owner")==part["id"] and item.get("content")==p["pin"])
                if gap<=0 or gap<(own_limit if own else clearance):
                    return None
                continue
            if item["id"]!=p["id"] and touch(b,item["box"]):
                return None
    fixed=bars+[i["box"] for i in main]
    changes=[]
    labels=defaultdict(list)
    for item in items:
        if item["kind"]=="text" and item["id"] in movable:
            labels[item["id"]].append(item)
    for identity,lines in labels.items():
        # Optional template offsets are measured relative to the body origin.
        # Reapplying a hint after a native recapture must be idempotent.
        def choices():
            for row in part.get("visible",[]):
                key=row["key"]
                if (row.get("id")==identity and key in ("Name","Designator") and key in (hints or {})):
                    u,v=hints[key]
                    if type(u)==type(v)==int:
                        yield part["x"]+u-row["x"],part["y"]+v-row["y"]
            yield from offsets(60)
        for dx,dy in choices():
            moved=[shift(t["box"],dx,dy) for t in lines]
            if any(touch(test,f) for b in moved for test in (pad(b,.5),) for f in fixed):
                continue
            if dx or dy:
                changes.append(dict(ref=part["designator"],owner=part["id"],id=identity,dx=dx,dy=dy))
                for t,b in zip(lines,moved):
                    t["box"]=b
            fixed.extend(moved)
            break
        else:
            return None
    return changes


def translate(part,items,ports,dx,dy):
    for obj in [part,*part["pins"],*(v for v in part.get("visible",[]) if "x" in v and "y" in v)]:
        obj["x"]+=dx
        obj["y"]+=dy
    for field in ("min","max"):
        part["body"][field+"X"]+=dx
        part["body"][field+"Y"]+=dy
    for item in items:
        item["box"]=shift(item["box"],dx,dy)
    for port in ports:
        for k in ("tip","start"):
            u,v=port[k]
            port[k]=(u+dx,v+dy)


def nearby(ref,ports,placed,plan,part_room,extent=None):
    """Align an explicitly linked device beside its target's branch.

    For paired switches keep the two external devices on opposite sides.
    Absolute positions depend on the anchors, so a recapture is stable.
    """
    rules=plan.get("localLinks",{})
    if ref not in rules:
        return
    rule=rules[ref]
    active={(p["ref"],p["pin"]):p for p in placed if part_room[p["ref"]]==part_room[ref]}
    target=active.get((rule["to"],rule["toPin"]))
    source=next((p for p in ports if p["pin"]==rule["pin"]),None)
    if not target or not source:
        return
    d=OUT[target["side"]]
    if OUT[source["side"]]!=(-d[0],-d[1]):
        return
    across=int(bool(d[0]))
    neighbours=[active.get((r["to"],r["toPin"])) for r in rules.values()]
    coords=[q["tip"][across] for q in neighbours if q and q["side"]==target["side"]]
    sign=-1 if target["tip"][across]*len(coords)<sum(coords) else 1
    # Centre the branch between opposed same-net exits where available.
    net=plan["parts"][target["ref"]]["pinMap"][target["pin"]]["net"]
    gaps=[(q["tip"][1-across]-target["tip"][1-across])*d[1-across]
          for q in active.values() if q["side"]==source["side"] and
          q["tip"][across]==target["tip"][across] and
          plan["parts"][q["ref"]]["pinMap"][q["pin"]]["net"]==net]
    stem=min((gap/2 for gap in gaps if 30<=gap<=140),default=30)
    for side in (sign,-sign):
        gap0=85
        if extent:
            # Keep the space in front of a neighbouring control pin free,
            # including its label and the text facing it on the new device.
            inner=side*(source["start"][across]-extent[across+(2 if side<0 else 0)])
            for q in active.values():
                if OUT[q["side"]][across]!=side:
                    continue
                a=side*(q["tip"][across]-target["tip"][across])
                b=d[1-across]*(q["tip"][1-across]-target["tip"][1-across])
                if 0<=a<=40 and stem<=b<=stem+80:
                    gap0=max(gap0,GRID*ceil((a+50+inner+6)/GRID))
        for gap in dict.fromkeys((gap0,85,70,100,55,115,130)):
            offset=list(add(target["tip"],d,stem))
            offset[across]+=side*gap
            yield tuple(GRID*round((v-s)/GRID) for v,s in zip(offset,source["start"]))


def shared_rc(ref,ports,placed,plan,part_room):
    """When the original site is blocked, align a shared divider/filter tap."""
    rule=plan["rc"][ref]
    if rule.get("via") or not rule.get("terminal"):
        return
    origin=next((p for p in ports if p["pin"]==rule["terminal"]),None)
    if origin is None:
        return
    d=OUT[origin["side"]]
    net=plan["parts"][ref]["pinMap"][origin["pin"]]["net"]
    for peer in placed:
        other=plan["rc"].get(peer["ref"])
        if (not other or other.get("via") or peer["pin"]!=other.get("terminal")
                or part_room[peer["ref"]]!=part_room[ref] or other["ic"]!=rule["ic"]
                or other["pin"]!=rule["pin"] or OUT[peer["side"]]==d
                or plan["parts"][peer["ref"]]["pinMap"][peer["pin"]]["net"]!=net):
            continue
        for gap in (10,20,30,45):
            dest=add(peer["start"],d,-gap)
            yield tuple(GRID*round((a-b)/GRID) for a,b in zip(dest,origin["start"]))


def chain_offsets(ref,ports,placed,plan,part_room,extent):
    """Fan dense opposing RC pins to opposite sides and follow a series part."""
    rule=plan["rc"][ref]
    source=next((p for p in ports if p["pin"]==rule.get("terminal")),None)
    if not source:
        return
    path=rule.get("via") or []
    if not path:
        # Use the actual IC pin number, never an adjacent pin with a similar name.
        targets=[p for p in placed if p["ref"]==rule["ic"] and p["pin"]==rule["pin"]]
        if len(targets)!=1 or targets[0]["tip"]!=source["tip"]:
            return
        pairs={r:dict(pin=q["terminal"],to=q["ic"],toPin=q["pin"])
               for r,q in plan["rc"].items() if q.get("terminal") and not q.get("via")
               and q["ic"]==rule["ic"] and part_room[r]==part_room[ref]}
        yield from nearby(ref,ports,placed,dict(plan,localLinks=pairs),part_room,extent)
        return
    name=plan["parts"][ref]["pinMap"][source["pin"]]["net"]
    targets=[p for p in placed if p["ref"]==path[0] and part_room[p["ref"]]==part_room[ref] and
             plan["parts"][p["ref"]]["pinMap"][p["pin"]]["net"]==name]
    if len(targets)!=1:
        return
    peer=targets[0]
    a,b=OUT[peer["side"]],OUT[source["side"]]
    if a==b:
        return
    # Use one bend if the pins are perpendicular, a straight run otherwise.
    for along in (40,55,30,75):
        for across in (30,50,65):
            dest=add(add(peer["tip"],a,along),b,-across)
            yield tuple(GRID*round((x-y)/GRID) for x,y in zip(dest,source["tip"]))


def terminal_pair(ref,ports,placed,plan,part_room):
    """Match the next real endpoint by pin number, even when a part is far away."""
    rule=plan["rc"][ref]
    chain=rule.get("via",[])
    peer=chain[0] if chain else rule["ic"]
    if part_room[peer]!=part_room[ref]:
        return None
    def name(p):
        return plan["parts"][p["ref"]]["pinMap"][p["pin"]]["net"]
    pairs=[(q,p) for q in placed if q["ref"]==peer and (chain or q["pin"]==rule["pin"])
           for p in ports if p["pin"]==rule.get("terminal",p["pin"]) and name(q)==name(p)]
    return pairs[0] if len(pairs)==1 else None


def dock(pair,variant,input_supply,dense_return=False):
    """Try short, measured terminal-to-terminal routes around the owning IC."""
    peer,source=pair
    a,b=OUT[peer["side"]],OUT[source["side"]]
    cross=(-a[1],a[0])
    ordered=(45,60,35,75,25,85,95)
    if variant%2:
        ordered=(65,40,80,50,30,90)
    elif dense_return:
        # A power, return, signal bank needs room for the ground stem between
        # its two perpendicular passives, including the unused pin end caps.
        ordered=(35,45,60,75,25,85,95)
    def offset(p):
        return tuple(GRID*round((u-v)/GRID) for u,v in zip(p,source["tip"]))
    if a[0]*b[0]+a[1]*b[1]==0:
        # A decoupler at the end of a dense pin bank can sit beyond its
        # outermost pin, leaving the next signal a straight exit lane.
        if (variant<2)==input_supply:
            for run,rise in ((75,25),(65,20),(55,25)):
                yield offset(add(add(peer["tip"],a,run),b,rise))
        for lateral in (20,35,45,15,60):
            for along in ordered:
                yield offset(add(add(peer["tip"],a,along),b,-lateral))
    else:
        for lateral in ([0,35,-35,50,-50,20,-20,65,-65] if a!=b else [40,-40,55,-55,70,-70]):
            for along in ordered:
                yield offset(add(add(peer["tip"],a,along),cross,lateral))


def dense_lanes(plan,devices,by_anchor,group_run):
    """Reserve monotonically shorter lanes when adjacent vertical parts would overlap.

    Use the measured terminal span and actual pin order. Only identical,
    perpendicular, directly attached two-pin banks are eligible. A part on
    the opposite side mirrors the fan. Fixed positions and hints win.
    """
    rows=defaultdict(list)
    by_number={}
    for ref,rule in plan["rc"].items():
        ic,num=rule["ic"],rule["pin"]
        if rule.get("via") or by_anchor[ic,num]!=1:
            continue
        pins=devices[ref]["pins"]
        if len(pins)!=2:
            continue
        if ic not in by_number:
            by_number[ic]={str(q["number"]):q for q in reversed(devices[ic]["pins"])}
        pin=by_number[ic].get(num)
        a,b=pins
        if str(b["number"])==rule["terminal"]:
            a,b=b,a
        if (not pin or pin.get("side") not in ("left","right") or a.get("side") not in ("top","bottom")
                or b.get("side") not in ("top","bottom") or b["side"]==a["side"] or b["x"]!=a["x"]):
            continue
        side=1 if a["side"]=="top" else -1
        span=side*(a["y"]-b["y"])
        if span>0:
            rows[ic,pin["side"],side,span].append((side*pin["y"],ref))
    preferred={}
    for (ic,_,_,span),bank in rows.items():
        group=[]
        def reserve():
            if len(group)<2:
                return
            # Keep labels readable at the narrow end and respect the RC cap
            # at the wide end. The usual constrained search is the fallback.
            n=len(group)
            last=max(50,group_run[ic]+5)
            if last+GRID*(n-1)>110:
                return
            step=10 if n<=3 and last+10*(n-1)<=90 else GRID
            first=min(90,last+step*(n-1))
            for i,(_,ref) in enumerate(group):
                preferred[ref]=first-step*i
        for at,ref in sorted(bank,reverse=True):
            if group and group[-1][0]-at>=span+25:
                reserve()
                group=[]
            group.append((at,ref))
        reserve()
    return preferred


def aligned_offsets(pair,plan,repeated,group_run=0,lane=None):
    """Snap facing pins onto one axis. For a perpendicular pair use a single elbow.

    Leave a common label lane based on the measured pin exits. A single
    well-aligned part keeps its current position. Hard limits are still
    evaluated in arrange(), including both reserved leads and real body gap.
    """
    peer,source=pair
    a,b=OUT[peer["side"]],OUT[source["side"]]
    if a==b:
        return
    net=plan["parts"][source["ref"]]["pinMap"][source["pin"]]["net"]
    width=marker_box("label",net,(0,0),plan.get("netFontSize",15))[2]
    run=max(group_run,45,min(75,GRID*ceil((width+8)/GRID)))
    x,y=peer["tip"]
    u,v=source["tip"]
    gap=(u-x)*a[0]+(v-y)*a[1]
    perpendicular=a[0]*b[0]+a[1]*b[1]==0
    cross=abs((u-x)*a[1]-(v-y)*a[0])
    if not repeated and not perpendicular and not cross and gap>=run:
        yield 0,0
    # Preserve mirror symmetry. For a pair of vertical pins, place the
    # horizontal segment in front of the horizontal pin even on the right.
    for length in dict.fromkeys((lane or run,run,60,55,45,35,25,70)):
        if perpendicular:
            along,rise=(length,10) if a[0] else (10,length)
            goal=add(add((x,y),a,along),b,-rise)
        else:
            goal=add((x,y),a,length)
        yield tuple(GRID*round((v-u)/GRID) for u,v in zip(source["tip"],goal))


def candidates(ref,ports,placed,plan,part_room,radius,variant,extent,pair):
    if radius and ref not in plan["rc"] and variant<2:
        yield from nearby(ref,ports,placed,plan,part_room,extent)
    if radius and pair:
        if variant<2:
            yield 0,0
        yield from shared_rc(ref,ports,placed,plan,part_room)
        yield from chain_offsets(ref,ports,placed,plan,part_room,extent)
        pin=plan["parts"][pair[0]["ref"]]["pinMap"][pair[0]["pin"]]
        supply=str(pin.get("name","")).upper() in ("VIN","IN","VCC","AVCC","VDD","AVDD","V+","VDDIO")
        ic=pair[0]["ref"]
        bank=[q for q in placed if q["ref"]==ic and q["side"]==pair[0]["side"]]
        def is_return(q):
            return plan["parts"][ic]["pinMap"][q["pin"]]["net"] in plan["returns"]
        dense_return=(not supply and any(
            is_return(mid) and 0<distance(mid["tip"],pair[0]["tip"])<=15 and
            any(q is not mid and distance(q["tip"],mid["tip"])<=15 and
                distance(q["tip"],pair[0]["tip"])==distance(q["tip"],mid["tip"])+
                distance(mid["tip"],pair[0]["tip"]) and
                plan["parts"][ic]["pinMap"][q["pin"]]["net"] in plan.get("powerNets",[])
                for q in bank)
            for mid in bank))
        yield from dock(pair,variant,supply,dense_return)
        if variant>=2:
            yield 0,0
        # A remote group may start outside its IC's frame. Search around the
        # actual target, never stop at the first legal point on a remote edge.
        (x,y),(u,v)=pair[0]["tip"],pair[1]["tip"]
        for dx,dy in offsets(120):
            yield GRID*round((x-u)/GRID)+dx,GRID*round((y-v)/GRID)+dy
        return
    step=10 if radius>0 and variant>=2 else GRID
    for dx,dy in offsets(radius,step):
        yield (-dy,dx) if variant%2 else (dx,dy)


def arrange(data,plan,rooms,part_room,variant=0,*,report=None,_page=None):
    """Reconstruct only the part layer; old routes will never be spliced into the new tree."""
    def reject(code, **detail):
        if report:
            report(code, **detail)
        return None
    # All variants of one snapshot share the measured, untranslated
    # shape. The caller discards this state before the next capture.
    if _page is None:
        _page={}
    if "shapes" not in _page:
        by_owner=defaultdict(list)
        annotations={t["id"] for t in data["texts"]}
        sheets={c["id"] for c in data["components"] if c["type"]=="sheet"}
        stationary=[]
        for item in data["visual"]["items"]:
            if not valid(item["box"]):
                return reject("invalid_bounds",item=item.get("id"))
            if item["id"] in annotations or item.get("owner") in sheets:
                stationary.append(dict(item,box=tuple(item["box"])))
            elif item.get("owner"):
                by_owner[item["owner"]].append(item)
        _page.update(shapes={},stationary=stationary,owned=by_owner)
    shapes,stationary,by_owner=_page["shapes"],_page["stationary"],_page["owned"]
    # Detach exactly the mutable geometry. Large native netlist and library
    # records are read-only and never appear in a projected scene.
    devices={}
    for c in data["components"]:
        if c["type"]=="part":
            clone=c.copy()
            if c.get("body"):
                clone["body"]=c["body"].copy()
            clone["pins"]=[p.copy() for p in c["pins"]]
            if "visible" in c:
                clone["visible"]=[v.copy() for v in c["visible"]]
            devices[c["designator"]]=clone
    if len(devices)!=sum(c["type"]=="part" for c in data["components"]) or set(devices)!=set(part_room):
        return reject("part_inventory",expected=len(part_room),actual=len(devices))
    locked=plan.get("fixedRefs",[])
    if not isinstance(locked,list) or any(not isinstance(ref,str) or ref not in devices for ref in locked):
        return reject("invalid_fixed_refs")
    fixed=set(locked)
    ic=set(plan.get("ics",[]))
    refs=set(plan.get("localLinks",{}))
    anchors={rule["to"] for rule in plan.get("localLinks",{}).values()}
    def priority(ref):
        # Reserve *all* locked parts before movable parts, including RC parts.
        # Pair constraints are checked when the second endpoint is positioned.
        rank=(0 if ref in fixed else 1 if ref in ic else 2 if ref in anchors and ref not in refs else
              3 if is_connector(ref,plan) else 4)
        return rank,len(plan["rc"].get(ref,{}).get("via",[])),-len(devices[ref]["pins"]),ref
    immovable=[i["box"] for i in stationary]
    # Rooms are disjoint and have a 5-unit inset. Index only the contents
    # of the current room, including annotations spanning its boundary.
    occupied_by_room={name:[b for b in immovable if touch(pad(room,4),b)]
                      for name,room in rooms.items()}
    moved=[]
    attrs=[]
    all_items=list(stationary)
    all_ports=[]
    ports_by_part={}
    bodies={}
    rc_limits=limits(plan)
    max_local=positive(plan.get("maxLocalGap",180),"maxLocalGap")
    rc_peer={ref:(r.get("via") or [r["ic"]])[0] for ref,r in plan["rc"].items()}
    by_anchor=Counter((r["ic"],r["pin"]) for r in plan["rc"].values() if not r.get("via"))
    groups=Counter(rc_peer.values())
    # A rail name and a signal name may have different widths. Give peer
    # channels one column where possible. Real distances are still checked
    # for every proposal, even when the preferred gap must be shortened.
    group_run=defaultdict(int)
    if variant==0:
        for ref,rule in plan["rc"].items():
            if not rule.get("via") and groups[rule["ic"]]>1:
                name=plan["parts"][ref]["pinMap"][rule["terminal"]]["net"]
                width=marker_box("label",name,(0,0),plan.get("netFontSize",15))[2]
                ic_ref=rule["ic"]
                group_run[ic_ref]=max(group_run[ic_ref],min(75,GRID*ceil((width+8)/GRID)))
    lanes=dense_lanes(plan,devices,by_anchor,group_run) if variant==0 else {}
    local_neighbours=defaultdict(set)
    for ref,link in plan.get("localLinks",{}).items():
        local_neighbours[ref].add(link["to"])
        local_neighbours[link["to"]].add(ref)
    reverse_links=defaultdict(list)
    for child,parent in rc_peer.items():
        reverse_links[parent].append(child)
    for ref in sorted(devices,key=priority):
        c=devices[ref]
        room=rooms[part_room[ref]]
        occupied=occupied_by_room[part_room[ref]]
        shape=shapes.get(ref)
        if shape is None:
            objects=[dict(o,box=tuple(o["box"])) for o in by_owner[c["id"]]]
            ports=exits(c)
            if (not c.get("body") or not c["pins"] or ports is None or
                    {p["id"] for p in c["pins"]}!={t["id"] for t in objects if t["kind"]=="pin"} or
                    sum(bool(p["nc"]) for p in c["pins"])!=sum(t["kind"]=="nc" for t in objects) or
                    len({t["id"] for t in objects if t["kind"]=="text"})<len(c.get("visible",[]))):
                return reject("incomplete_part_geometry",ref=ref)
            body=body_box(c)
            if not valid(body):
                return reject("invalid_body",ref=ref)
            objects.append(dict(kind="body",ref=ref,owner=c["id"],id=c["id"],box=body))
            changes=clear_attributes(c,objects,ports,plan.get("wireTextClearance",1),
                                     plan.get("ownPinClearance"),plan.get("labelHints",{}).get(ref))
            if changes is None:
                return reject("part_text_or_pin_conflict",ref=ref)
            for o in objects:
                o["ref"]=ref
            # Reserve the entire lead, including its round cap. Translations are
            # applied to the part, pins and attributes together.
            boxes=[o["box"] for o in objects]+[pad(line_box(p["tip"],p["start"]),1) for p in ports]
            extent=(min(b[0] for b in boxes),min(b[1] for b in boxes),
                    max(b[2] for b in boxes),max(b[3] for b in boxes))
            shapes[ref]=objects,ports,body,changes,boxes,extent
        else:
            objects,ports,body,changes,boxes,extent=shape
        attrs.extend(changes)
        if extent[2]-extent[0]>room[2]-room[0] or extent[3]-extent[1]>room[3]-room[1]:
            return reject("part_larger_than_module",ref=ref,module=part_room[ref])
        radius=0 if ref in fixed else min(500,ceil(room[2]-room[0]+room[3]-room[1]))
        neighbours=sorted(local_neighbours[ref] & bodies.keys())
        pair=None
        checks=[]
        if rc_peer.get(ref) in bodies:
            pair=terminal_pair(ref,ports,ports_by_part[rc_peer[ref]],plan,part_room)
            if pair is None:
                return reject("rc_pair_missing",ref=ref,peer=rc_peer[ref])
            checks.append(pair)
        for prior in sorted(k for k in reverse_links[ref] if k in bodies):
            previous=ports_by_part[prior]
            reverse=terminal_pair(prior,previous,ports,plan,part_room)
            if reverse is None:
                return reject("rc_pair_missing",ref=prior,peer=ref)
            checks.append(reverse[::-1])

        def constraint(dx,dy):
            if not checks:
                return None
            # Use original unpadded envelopes just as RC readback does.
            # Adding a constant to padded distance is wrong on overlapping axes.
            raw=c["body"]
            left,right=raw["minX"]+dx,raw["maxX"]+dx
            bottom,top=raw["minY"]+dy,raw["maxY"]+dy
            for a,b in checks:
                peer=a["ref"]
                other=devices[peer]["body"]
                gap=(max(0,left-other["maxX"],other["minX"]-right)+
                     max(0,bottom-other["maxY"],other["minY"]-top))
                if gap>rc_limits["maxRcGap"]:
                    return ("maxRcGap",peer,gap)
                # Reserve both ten-unit exits. Neither may fold back over a pin.
                run=distance(a["start"],(b["start"][0]+dx,b["start"][1]+dy))+20
                if run>rc_limits["maxRcWire"]:
                    return ("maxRcWire",peer,run)
            return None

        def trials():
            # A geometrically legal location can leave no way to route its
            # labels. On later attempts, let docking override a soft hint.
            if radius and variant<2 and ref in plan.get("positionHints",{}):
                x,y=plan["positionHints"][ref]
                if type(x)==type(y)==int:
                    yield x-c["x"],y-c["y"]
            # Align repeated channels before the more general spiral search.
            if (radius and pair and variant==0
                    and ref not in refs and not plan["rc"][ref].get("via")
                    and by_anchor[pair[0]["ref"],pair[0]["pin"]]==1):
                yield from aligned_offsets(pair,plan,groups[pair[0]["ref"]]>1,
                                           group_run[pair[0]["ref"]],lanes.get(ref))
            if radius and variant>=2 and checks and not pair:
                yield from dock(checks[0],variant,False)
            # For detached symbols initially staged in a distant holding
            # area, search in the destination frame. Preserve fixed symbols
            # and local/RC anchoring, and use exact measured extents.
            if radius and not checks and not touch(room,extent):
                if ref in refs:
                    yield from nearby(ref,ports,all_ports,plan,part_room,extent)
                x=GRID*round((room[0]+room[2]-extent[0]-extent[2])/(2*GRID))
                y=GRID*round((room[1]+room[3]-extent[1]-extent[3])/(2*GRID))
                for dx,dy in offsets(radius,10 if variant>=2 else GRID):
                    yield (x-dy,y+dx) if variant%2 else (x+dx,y+dy)
                return
            yield from candidates(ref,ports,all_ports,plan,part_room,radius,variant,extent,pair)
        blocked=Counter()
        nearest={}
        for dx,dy in trials():
            violation=constraint(dx,dy)
            if violation:
                key,peer,value=violation
                blocked[key]+=1
                if key not in nearest or value<nearest[key]["actual"]:
                    nearest[key]=dict(peer=peer,actual=value,limit=rc_limits[key])
                continue
            trial=shift(extent,dx,dy)
            if not inside(room,trial):
                blocked["module_bounds"]+=1
                continue
            if neighbours and any(spacing(shift(body,dx,dy),bodies[n])>max_local for n in neighbours):
                blocked["maxLocalGap"]+=1
                continue
            extra=2 if not variant else 4
            screen=pad(trial,extra)
            x0,y0,x1,y1=screen
            near=[b for b in occupied if x0<=b[2] and y0<=b[3] and x1>=b[0] and y1>=b[1]]
            block=[shift(b,dx,dy) for b in boxes] if dx or dy else boxes
            if near and any(touch(test,o) for b in block for test in (pad(b,extra),) for o in near):
                blocked["overlap"]+=1
                continue
            occupied.extend(block)
            if dx or dy:
                moved.append(dict(ref=ref,id=c["id"],start=list(xy(c)),end=[c["x"]+dx,c["y"]+dy]))
                # Reuse the exact translated boxes just checked by the placer.
                # Do not shift a cached pin or attribute during a later trial.
                objects=[dict(o,box=b) for o,b in zip(objects,block)]
                ports=[p.copy() for p in ports]
                translate(c,(),ports,dx,dy)
            ports_by_part[ref]=ports
            bodies[ref]=body_box(c) if dx or dy else body
            all_items.extend(objects)
            all_ports.extend(ports)
            break
        else:
            return reject("placement_exhausted",ref=ref,module=part_room[ref],fixed=ref in fixed,
                          rejected=dict(blocked),nearestRejected=nearest)
    if any(collisions(all_items)):
        return reject("placed_items_overlap")
    return dict(parts=devices,moves=moved,attrs=attrs,items=all_items,ports=all_ports)
