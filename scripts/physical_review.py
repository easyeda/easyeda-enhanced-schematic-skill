"""Physical drawing constraints shared by preflight and the quiet draft planner.

Only materialized, non-zero wire segments supply a lead. Labels, marker anchors,
symbol pin graphics, and equal network names never create local connectivity.
"""
from collections import defaultdict
from itertools import combinations
from math import hypot, isfinite
import re

from rc_review import Page, xy
from spatial import selector
from part_roles import is_connector

DEFAULT_LEAD = 20
MIN_LEAD = 10
OUT = {"left":(-1,0), "right":(1,0), "top":(0,1), "bottom":(0,-1)}


def positive(value, field):
    if type(value) not in (int,float) or not isfinite(value) or value<=0:
        raise ValueError(field+" must be a positive finite length")
    return value


def is_return(net, returns):
    if not net:
        return False
    name = net.strip().upper()
    return name in returns or bool(re.fullmatch(r"(?:[A-Z]*GND|[A-Z]*VSS|0V)(?:[_-][A-Z0-9_]+|\d+)?", name))


def box_gap(a,b):
    """Exact distance for two filled axis-aligned boxes or orthogonal line segments."""
    return hypot(max(0, a[0]-b[2], b[0]-a[2]), max(0, a[1]-b[3], b[1]-a[3]))


def spacing(a,b):
    """Shortest rectilinear distance between two component envelopes."""
    return max(0,a[0]-b[2],b[0]-a[2])+max(0,a[1]-b[3],b[1]-a[3])


def line_box(a,b):
    return (min(a[0],b[0]),min(a[1],b[1]),max(a[0],b[0]),max(a[1],b[1]))


def body_box(part):
    b = part["body"]
    return (b["minX"]-.5,b["minY"]-.5,b["maxX"]+.5,b["maxY"]+.5)


def outside(pin, toward, box=None):
    """At an exact joint only, permit the outward direction or a perpendicular turn."""
    x,y=xy(pin)
    dx,dy=toward[0]-x,toward[1]-y
    side=OUT.get(pin.get("side"))
    if side:
        return dx*side[0]+dy*side[1]>=0
    if box:
        # For a marker the anchor is at the outer edge of its pin, not the
        # origin of the symbol body. The lead may turn perpendicular there.
        a,b,c,d=box
        return (dx*(a+c-2*x)+dy*(b+d-2*y)) <= 0
    return False


def wire_obstacles(data, items):
    """Check real strokes, round caps and rendered junction discs against non-text ink."""
    objects=[o for o in items if o["kind"] in ("pin","body","nc","symbol")]
    nearby=selector(objects,len(data["wires"]))
    parts={p["id"]:p for p in data["components"]}
    pins={(p["id"],t["id"]):t for p in data["components"] for t in p.get("pins",[])}
    dots={(q["x"],q["y"]):q["radius"] for q in (data.get("visual") or {}).get("junctions") or []
          if isinstance(q,dict) and all(type(q.get(k)) in (float,int) and isfinite(q[k]) for k in ("x","y","radius"))
          and q["radius"]>0}
    for w in data["wires"]:
        widths=w.get("widths",[])
        for n,seg in enumerate(w["segments"]):
            x,y,u,v=seg
            if (x!=u and y!=v) or (x,y)==(u,v):
                continue
            a,b=(x,y),(u,v)
            bounds=line_box(a,b)
            width=widths[n] if n<len(widths) else 1
            if type(width) not in (float,int) or not isfinite(width) or width<=0:
                continue  # ink_gaps / wire_text_findings already blocks this capture.
            r=width/2
            nodes=[(p,dots[p]) for p in (a,b) if p in dots and dots[p]>r]
            margin=max([r]+[j for _,j in nodes]) if nodes else r
            x0,y0,x1,y1=bounds[0]-margin,bounds[1]-margin,bounds[2]+margin,bounds[3]+margin
            for obj in nearby(x0,y0,x1,y1) if nearby else objects:
                box=obj["box"]
                if box[2]<x0 or box[0]>x1 or box[3]<y0 or box[1]>y1:
                    continue
                if box_gap(bounds,box)>r and not any(box_gap((*p,*p),box)<=t for p,t in nodes):
                    continue
                owner=obj.get("owner")
                kind=obj["kind"]
                ref=obj.get("ref")
                tip=None
                if kind=="pin":
                    tip=pins.get((owner,obj["id"]))
                elif kind=="symbol":
                    tip=parts.get(owner)
                if tip and xy(tip) in (a,b) and not tip.get("nc"):
                    if outside(tip,b if xy(tip)==a else a,box):
                        continue
                code={"body":"wire_through_body","pin":"wire_over_pin",
                      "symbol":"wire_over_symbol","nc":"wire_over_nc"}[kind]
                yield dict(code=code,severity="error",wire=w["id"],segment=n,coords=seg,
                           ref=ref,item=obj["id"],kind=kind,box=box,width=width)


def nodes_for(data):
    edges=defaultdict(list)
    for w in data["wires"]:
        for i,(x,y,u,v) in enumerate(w["segments"]):
            if (x==u)==(y==v):
                continue
            a,b=(x,y),(u,v)
            edges[a].append((b,w["id"],i))
            edges[b].append((a,w["id"],i))
    return edges


def leads(data, minimum=MIN_LEAD, *, edges=None):
    """Require a finite straight stem before each power/ground marker."""
    positive(minimum,"minPowerLead")
    if edges is None:
        edges=nodes_for(data)
    terminals=defaultdict(list)
    for p in data["components"]:
        if p["type"]=="part":
            for pin in p["pins"]:
                terminals[xy(pin)].append([p.get("designator"),pin["number"]])
    flags={xy(p) for p in data["components"] if p["type"] in ("netflag","netport")}
    for p in data["components"]:
        if p["type"]!="netflag":
            continue
        a=xy(p)
        detail=dict(marker=p["id"],at=a,net=p.get("net"),pins=terminals.get(a,[]))
        if a in terminals or len(edges.get(a,()))!=1:
            yield dict(code="power_needs_lead",severity="error",**detail)
            continue
        prev,cur=a,edges[a][0][0]
        # Count collinear splits only up to the first pin, branch or bend.
        while cur not in terminals and cur not in flags and len(edges.get(cur,()))==2:
            other=[t for t,_,_ in edges[cur] if t!=prev]
            if len(other)!=1:
                break
            nxt=other[0]
            if (cur[0]-prev[0])*(nxt[0]-cur[0])+(cur[1]-prev[1])*(nxt[1]-cur[1])<=0:
                break
            prev,cur=cur,nxt
        length=hypot(a[0]-cur[0],a[1]-cur[1])
        if length<minimum:
            yield dict(code="power_short_lead",severity="error",lead=length,required=minimum,**detail)


def tail_contacts(data, *, edges=None):
    """Detect stub endpoints grazing other ends and runs before exact coordinates coincide."""
    ends=edges if edges is not None else nodes_for(data)
    pins={xy(t) for c in data["components"] for t in c.get("pins",[])}
    anchors=pins|{xy(c) for c in data["components"] if c["type"] in ("netflag","netport")}
    tails=sorted(pt for pt,links in ends.items() if len(links)==1 and pt not in anchors)
    if not tails:
        return
    radii={}
    for q in (data.get("visual") or {}).get("junctions") or []:
        if isinstance(q,dict) and all(type(q.get(k)) in (float,int) and isfinite(q[k])
                                      for k in ("x","y","radius")) and q["radius"]>0:
            radii[xy(q)]=q["radius"]
    lines=[]
    for w in data["wires"]:
        for i,(x,y,u,v) in enumerate(w["segments"]):
            widths=w.get("widths",[])
            width=widths[i] if i<len(widths) else 1
            if type(width) not in (int,float) or not isfinite(width) or width<=0:
                continue
            for at in ((x,y),(u,v)):
                radii[at]=max(radii.get(at,0),width/2)
            a,b=(x,y),(u,v)
            lines.append((a,b,width/2,w["id"],i,line_box(a,b)))
    reach=max(radii.get(pt,.5) for pt in tails)
    # On a large page, inspect only nearby tips and strokes. Extra padding
    # is for candidate selection only. The actual circular test is unchanged.
    tip_index=line_index=None
    if 96<=len(tails)<=16384:
        tip_index=selector([dict(box=(*pt,*pt),point=pt) for pt in tails],len(tails))
    if len(tails)>=24 and 64<=len(lines)<=16384:
        line_index=selector([dict(box=line[-1],record=line) for line in lines],len(tails))
        widest=max(line[2] for line in lines)
    for index,p in enumerate(tails):
        x,y=p
        rp=radii.get(p,.5)
        if tip_index:
            m=rp+reach+1
            candidates=(t["point"] for t in tip_index(x-1,y-m,x+m,y+m) if t["point"]>p)
        else:
            candidates=(tails[k] for k in range(index+1,len(tails)))
        for q in candidates:
            if q[0]-x>rp+reach:
                break
            if hypot(x-q[0],y-q[1])<=rp+radii.get(q,.5):
                yield dict(code="stub_tip_overlap",severity="error",at=p,other=q)
    for p in tails:
        xp,yp=p
        rp=radii.get(p,.5)
        strokes=lines
        if line_index:
            m=rp+widest+1
            strokes=(entry["record"] for entry in line_index(xp-m,yp-m,xp+m,yp+m))
        for a,b,r,uid,i,box in strokes:
            reach=r+rp
            if (box[0]-xp>reach or xp-box[2]>reach or box[1]-yp>reach or yp-box[3]>reach
                    or p==a or p==b):
                continue
            if box_gap((xp,yp,xp,yp),box)<=reach:
                yield dict(code="stub_on_wire",severity="error",at=p,wire=uid,segment=i)


def local_parts(data,plan,*,page=None,edges=None):
    """Require discrete devices to have a local, non-return physical peer.

    A standalone header or an IC alone in its own module may export named
    stubs. No exemption for TVS, clamp, driver, MOSFET or other discretes.
    """
    page=page or Page(data)
    ends=edges if edges is not None else nodes_for(data)
    returns={s.upper() for s in plan.get("returns",[])}
    modules={r:m["title"] for m in plan.get("modules",[]) for r in m["members"]}
    anchors=plan.get("localLinks",{})
    if not isinstance(anchors,dict):
        raise ValueError("localLinks must map designators to pin pairs")
    limit=positive(plan.get("maxLocalGap",180),"maxLocalGap")
    attached=defaultdict(list)
    for ref in page.parts:
        for p in page.pins(ref):
            if p.get("nc") is not False:
                continue
            at=xy(p)
            if at not in ends:
                continue
            node=page.root(at)
            if (any(is_return(n,returns) for n in page.names[node]) or
                    is_return(p.get("pinName"),returns)):
                continue
            attached[node].append((ref,str(p["number"]),at))
    peers=defaultdict(set)
    for entries in attached.values():
        for (a,i,u),(b,j,v) in combinations(entries,2):
            if a!=b and u!=v and modules.get(a)==modules.get(b):
                peers[a].add((i,b,j))
                peers[b].add((j,a,i))
    for ref in sorted(set(page.parts)|set(anchors)):
        if ref in anchors:
            rule=anchors[ref]
            if (not isinstance(rule,dict) or set(rule)!={"pin","to","toPin"} or
                    not all(isinstance(k,str) and k.strip() for k in rule.values()) or
                    (rule["pin"],rule["to"],rule["toPin"]) not in peers[ref]):
                yield dict(code="local_link_missing",severity="error",ref=ref,expected=rule)
            else:
                a,b=page.parts[ref][0],page.parts[rule["to"]][0]
                if a.get("body") and b.get("body"):
                    distance=spacing(body_box(a),body_box(b))
                    if distance>limit:
                        yield dict(code="local_link_distance",severity="error",ref=ref,
                                   target=rule["to"],distance=distance,limit=limit)
            continue
        if peers[ref]:
            continue
        if is_connector(ref, plan):
            continue
        if ref in plan.get("ics",[]) and not any(
                q!=ref and modules.get(q)==modules.get(ref) for q in page.parts):
            continue
        yield dict(code="part_isolated",severity="error",ref=ref,module=modules.get(ref),
                   pins=[dict(number=p["number"],at=xy(p)) for p in page.pins(ref)])


def review(data,plan,*,page=None):
    try:
        edges=nodes_for(data)
        return [*leads(data,plan.get("minPowerLead",MIN_LEAD),edges=edges),
                *tail_contacts(data,edges=edges), *local_parts(data,plan,page=page,edges=edges)]
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError) as exc:
        return [dict(code="physical_coverage",severity="gap",detail=str(exc))]
