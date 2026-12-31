"""Deterministic orthogonal wiring inside one functional block. No editor access."""
from collections import Counter, defaultdict
from functools import lru_cache
from heapq import heappush, heappop
from itertools import pairwise
from math import ceil, floor

from physical_review import DEFAULT_LEAD, MIN_LEAD, OUT, box_gap, line_box

GRID = 5
DEFAULT_GAP = 2
BEND_COST = 30


def add(p,d,n):
    return p[0]+n*d[0], p[1]+n*d[1]


def dist(p,q):
    return abs(q[0]-p[0])+abs(q[1]-p[1])


def pad(b,m):
    return b[0]-m,b[1]-m,b[2]+m,b[3]+m


def shift(b,x,y):
    return b[0]+x,b[1]+y,b[2]+x,b[3]+y


def inside(room,b):
    return room[0]<=b[0]<=b[2]<=room[2] and room[1]<=b[1]<=b[3]<=room[3]


def touch(a,b):
    return a[0]<=b[2] and a[1]<=b[3] and a[2]>=b[0] and a[3]>=b[1]


def thin(points):
    out=[]
    for p in points:
        if out and out[-1]==p:
            continue
        if len(out)>=2:
            x,y=out[-2]
            u,v=out[-1]
            if ((x==u==p[0] and (y<=v<=p[1] or p[1]<=v<=y)) or
                    (y==v==p[1] and (x<=u<=p[0] or p[0]<=u<=x))):
                out.pop()
        out.append(p)
    return out


def spans(points):
    return [line_box(a,b) for a,b in pairwise(points)]


def unbranched(graph):
    """Do not emit two overlapping stubs. Every tree edge belongs to exactly one run."""
    if len(graph)==2 and all(len(ns)==1 for ns in graph.values()):
        a,b=sorted(graph)
        if b in graph[a] and a in graph[b]:
            yield [a,b]
            return
    edges=set()
    for p,neighbours in sorted(graph.items()):
        if len(neighbours)==2:
            continue
        for q in sorted(neighbours):
            if (p,q) in edges:
                continue
            chain=[p,q]
            seen={p,q}
            while len(graph[chain[-1]])==2:
                a,b=graph[chain[-1]]
                other=a if b==chain[-2] else b
                if other in seen:
                    raise ValueError("Loop in candidate")
                seen.add(other)
                chain.append(other)
            for a,b in pairwise(chain):
                edges.add((a,b))
                edges.add((b,a))
            yield thin(chain)
    if len(edges)!=sum(map(len,graph.values())):
        raise ValueError("Not a tree")


def join(graph,points):
    for a,b in pairwise(points):
        if a==b or (a[0]!=b[0] and a[1]!=b[1]):
            raise ValueError("Non-orthogonal step")
        graph[a].add(b)
        graph[b].add(a)


class Walls:
    """One per room. Keep static obstacles, roll back only tentative routes.

    A net may use its own breakout corridor, excluding the short section at
    each pin. Inline labels are checked directly against that net's strokes.
    """
    def __init__(self, room, blocks, exits=()):
        self.room=room
        self.buckets=defaultdict(list)
        self.owner=None
        self.changes=[]
        self._undo=[]
        self.entries=[]
        for b in blocks:
            self.put(b)
        for owner,short,full in exits:
            self.put(full,owner,short)
        self.changes.clear()
        self._undo.clear()
        self.static_count=len(self.entries)

    @staticmethod
    def buckets_in(b):
        x0,y0,x1,y1=floor(b[0]/40),floor(b[1]/40),floor(b[2]/40),floor(b[3]/40)
        if (1+x1-x0)*(1+y1-y0)>100000:
            raise ValueError("Invalid routing extent")
        for x in range(x0,x1+1):
            for y in range(y0,y1+1):
                yield x,y

    def put(self,b,owner=None,short=None):
        entry=owner,b,short
        self.entries.append(entry)
        # Record the bucket slice for a whole rectangle, not just its last cell.
        self.changes.append(len(self._undo))
        for cell in self.buckets_in(b):
            bucket=self.buckets[cell]
            bucket.append(entry)
            self._undo.append(bucket)

    def rollback(self,checkpoint=0):
        if len(self.changes)>checkpoint:
            end=self.changes[checkpoint]
            while len(self._undo)>end:
                self._undo.pop().pop()
            del self.changes[checkpoint:]
            del self.entries[self.static_count+checkpoint:]

    def free(self,b,*,ink=False):
        x,y,u,v=b
        left,bottom,right,top=self.room
        if not (left<=x<=u<=right and bottom<=y<=v<=top):
            return False
        x0,y0,x1,y1=floor(x/40),floor(y/40),floor(u/40),floor(v/40)
        if (1+x1-x0)*(1+y1-y0)>100000:
            raise ValueError("Invalid routing extent")
        current=self.owner
        cells=self.buckets
        for col in range(x0,x1+1):
            for row in range(y0,y1+1):
                for owner,full,short in cells.get((col,row),()):
                    if owner is not None and owner==current:
                        if ink or short is None:
                            continue
                        full=short
                    if x<=full[2] and y<=full[3] and u>=full[0] and v>=full[1]:
                        return False
        return True


def tracks(walls,start,goals):
    """Keep exact endpoints and the first legal grid line past each obstacle.

    Crossing an empty strip requires one step, regardless of its width. Mark
    horizontal and vertical edges hit by closed rectangles, including thin
    obstructions lying strictly between two tracks. Use the same short
    breakout exclusion as Walls.free() for the current group.
    """
    from bisect import bisect_left, bisect_right
    x0,y0,x1,y1=walls.room
    xs={start[0],ceil(x0/GRID)*GRID,floor(x1/GRID)*GRID}
    ys={start[1],ceil(y0/GRID)*GRID,floor(y1/GRID)*GRID}
    for x,y in goals:
        xs.add(x)
        ys.add(y)
    blocks=set()
    for owner,box,short in walls.entries:
        if owner is not None and owner==walls.owner:
            box=short
        if box is None or not touch(walls.room,box):
            continue
        l,b,r,t=box
        blocks.add((l,b,r,t))
        xs.add((ceil(l/GRID)-1)*GRID)
        xs.add((floor(r/GRID)+1)*GRID)
        ys.add((ceil(b/GRID)-1)*GRID)
        ys.add((floor(t/GRID)+1)*GRID)
    xs=sorted(x for x in xs if x0<=x<=x1)
    ys=sorted(y for y in ys if y0<=y<=y1)
    # Cache only rows and columns visited by the search. A blocked span
    # [lo,hi] masks every edge [i,i+1] with i+1>=lo and i<=hi.
    def lanes(values,axis):
        by_line={}
        def neighbours(i,line):
            if line not in by_line:
                closed=set()
                for box in blocks:
                    if box[1-axis]<=line<=box[3-axis]:
                        left=bisect_left(values,box[axis])-1
                        right=bisect_right(values,box[axis+2])
                        closed.update(range(left,right))
                by_line[line]=closed
            closed=by_line[line]
            if i and i-1 not in closed:
                yield i-1
            if i+1<len(values) and i not in closed:
                yield i+1
        return neighbours
    return xs,ys,lanes(xs,0),lanes(ys,1)


def grid_steps(points):
    """Preserve intermediate branch sites even on the straight-line fast path."""
    result=[points[0]]
    for a,b in pairwise(points):
        axis=int(a[0]==b[0])
        lo,hi=sorted((a[axis],b[axis]))
        values=range((floor(lo/GRID)+1)*GRID,ceil(hi/GRID)*GRID,GRID)
        if a[axis]>b[axis]:
            values=reversed(values)
        result.extend((a[0],u) if axis else (u,a[1]) for u in values)
        result.append(b)
    return result


def path(start,goals,walls,first_axis=0):
    """Route from an exact pin exit to the nearest reachable point of a tree."""
    if not goals:
        return []
    if start in goals:
        return [start]
    left,low,right,high=walls.room
    if max(right-left,high-low)>GRID*4096:
        raise ValueError("Routing room exceeds the supported coordinate range")
    if len(goals)==1:
        goal=next(iter(goals))
        # Exact direct and one-bend Manhattan paths are already optimal.
        # Test the whole strokes, never just their endpoints.
        if start[0]==goal[0] or start[1]==goal[1]:
            if walls.free(line_box(start,goal)):
                return grid_steps([start,goal])
        else:
            corners=[(goal[0],start[1]),(start[0],goal[1])]
            if first_axis==2:
                corners.reverse()
            for elbow in corners:
                if walls.free(line_box(start,elbow)) and walls.free(line_box(elbow,goal)):
                    return grid_steps([start,elbow,goal])
    if not inside(walls.room,(*start,*start)):
        return []
    xs,ys,horizontal,vertical=tracks(walls,start,goals)
    gx,gy=zip(*goals)
    x0,y0,x1,y1=min(gx),min(gy),max(gx),max(gy)
    # Distances to the goal envelope separate by axis. After a horizontal
    # move, only a nonzero remaining Y distance forces an extra bend.
    dx=[max(0,x0-x,x-x1) for x in xs]
    dy=[max(0,y0-y,y-y1) for y in ys]
    initial=xs.index(start[0]),ys.index(start[1]),0
    ax,ay=dx[initial[0]],dy[initial[1]]
    q=[(ax+ay+(BEND_COST if ax and ay else 0),0,initial)]
    costs={initial:0}
    prev={}
    while q:
        if len(costs)>160000:
            return []
        _,neg,state=heappop(q)
        if -neg!=costs.get(state):
            continue
        i,j,d=state
        x,y=xs[i],ys[j]
        if (x,y) in goals:
            points=[(x,y)]
            while state in prev:
                state=prev[state]
                points.append((xs[state[0]],ys[state[1]]))
            return grid_steps(thin(reversed(points)))
        base=-neg+(BEND_COST if d==2 else 0)
        turn=BEND_COST if dy[j] else 0
        for u in horizontal(i,y):
            pos=u,j,1
            alt=base+abs(x-xs[u])
            if alt<costs.get(pos,1e30):
                costs[pos]=alt
                prev[pos]=state
                heappush(q,(alt+(dx[u]+dy[j]+turn),-alt,pos))
        base=-neg+(BEND_COST if d==1 else 0)
        turn=BEND_COST if dx[i] else 0
        for v in vertical(j,x):
            pos=i,v,2
            alt=base+abs(y-ys[v])
            if alt<costs.get(pos,1e30):
                costs[pos]=alt
                prev[pos]=state
                heappush(q,(alt+(dx[i]+dy[v]+turn),-alt,pos))
    return []


def marker_box(kind,name,p,font=15):
    x,y=p
    if kind in ("IN","OUT"):
        return x-50-10*len(name),y-10,x+.5,y+10
    if kind=="Ground":
        return x-11,y-21,x+11,y+.5
    if kind=="Power":
        w=max(8,4.8*len(name)+3)
        return x-w,y-.5,x+w,y+21
    # Reserve room for the native 15-unit net label; remeasure after rendering.
    width=4+sum(font if ord(ch)>127 else font*.77 for ch in name)
    return x-1,y+font/6,x+width,y+font


def branch_variants(p,kind,minimum):
    """Anchor the marker at the far end. The last leg is always a real lead."""
    if kind in ("IN","OUT"):
        for dy in (0,25,-25,45,-45,70,-70):
            for length in (30,20,50):
                a=(p[0],p[1]+dy)
                yield [p]+([a] if dy else [])+[(a[0]-length,a[1])]
    elif kind=="label":
        for dx in [40,-40,25,-25,60,-60]:
            yield [p,(p[0]+dx,p[1])]
        for dy in [-25,25,-45,45,-70,70,-95,95]:
            for dx in [40,-40,25,-25]:
                a=(p[0],p[1]+dy)
                yield [p,a,(a[0]+dx,a[1])]
        for dx in [15,-15,25,-25,35,-35,50,-50,75,-75,105,-105]:
            for dy in [-30,30,-50,50,-75,75]:
                a=(p[0]+dx,p[1])
                b=(a[0],a[1]+dy)
                yield [p,a,b,(b[0]+(40 if dx>0 else -40),b[1])]
    else:
        sign=-1 if kind=="Ground" else 1
        first=max(DEFAULT_LEAD,minimum)
        for length in dict.fromkeys([first,minimum,first+15,first+30]):
            yield [p, (p[0],p[1]+sign*length)]
        for dx in [50,-50,35,-35,20,-20,70,-70,90,-90,120,-120,155,-155,190,-190]:
            for length in dict.fromkeys([first,minimum,first+20]):
                a=(p[0]+dx,p[1])
                yield [p,a,(a[0],a[1]+sign*length)]
        # Bottom-row supply pins and top-row returns may be trapped by a
        # neighbour. Exit along the pin first, then go around the other stem.
        for drop in [45,65,90]:
            for across in [45,-45,80,-80,120,-120]:
                a=(p[0],p[1]-sign*drop)
                b=(a[0]+across,a[1])
                yield [p,a,b,(b[0],b[1]+sign*first)]
        for dx in [20,-20,35,-35,55,-55,75,-75,110,-110]:
            for drop in [40,60,85]:
                for further in [40,80,125]:
                    a=(p[0]+dx,p[1])
                    b=(a[0],a[1]-sign*drop)
                    c=(b[0]+(further if dx>0 else -further),b[1])
                    yield [p,a,b,c,(c[0],c[1]+sign*first)]


@lru_cache(maxsize=32)
def _marker_options(kind,minimum,only=0):
    # Cache the relative geometry, not project names, pins or coordinates.
    if only:
        return tuple(row for row in _marker_options(kind,minimum) if row[0]==only)
    ranked=sorted(((len(pts)-2)*20 + extra + i,degree,tuple(pts))
                  for i,pts in enumerate(branch_variants((0,0),kind,minimum))
                  for degree,extra in ((1,0),(2,4)))
    return tuple((degree,pts,tuple(spans(pts))) for _,degree,pts in ranked)


def _stems(graph,tips,joints,kind,minimum,walls,origin):
    # A single exit has a single possible attachment point. Keep its
    # direction and shared leg tests outside the nested alternatives loop.
    if len(graph)==2 and len(tips)==1 and not joints:
        tip=next(iter(tips))
        if len(graph.get(tip,()))==1:
            start=next(iter(graph[tip]))
            if len(graph.get(start,()))==1 and tip in graph[start]:
                x,y=start
                dx,dy=tip[0]-x,tip[1]-y
                prefixes={}
                for _,steps,relative in _marker_options(kind,minimum,1):
                    first=steps[1]
                    leg=prefixes.get(first)
                    if leg is None:
                        leg=shift(relative[0],x,y)
                        if dx*first[0]+dy*first[1]>0 or not walls.free(leg):
                            leg=False
                        prefixes[first]=leg
                    if not leg:
                        continue
                    stem=[leg]
                    for bounds in relative[1:]:
                        line=shift(bounds,x,y)
                        if not walls.free(line):
                            break
                        stem.append(line)
                    else:
                        yield [(x+u,y+v) for u,v in steps],stem,None
                return
    available={1:[],2:[]}
    for p in sorted(graph):
        if p not in tips and len(graph[p]) in available and all(dist(j,p)>=10 for j in joints):
            available[len(graph[p])].append(p)
    # A shared supply reads best from above its bus and a return from
    # below. Prefer the middle of a long horizontal span over a stray elbow.
    if kind in ("Power","Ground") and len(tips)>1:
        sign=-1 if kind=="Power" else 1
        mid=(min(x for x,y in graph)+max(x for x,y in graph))/2
        for peers in available.values():
            peers.sort(key=lambda p:(p[1]*sign,abs(p[0]-mid)))
    if not available[1] and not available[2]:
        return
    # A stem cannot immediately run back along the tree. Compute legal
    # directions once, in the same ordered list of attachment points.
    peers={}
    for degree,points in available.items():
        if not points:
            continue
        permitted={1:[],-1:[],2:[],-2:[]}
        for x,y in points:
            left=right=above=below=False
            for a,b in graph[x,y]:
                left |= a<x
                right |= a>x
                above |= b>y
                below |= b<y
            entry=(x,y,{})
            if not left: permitted[-1].append(entry)
            if not right: permitted[1].append(entry)
            if not above: permitted[2].append(entry)
            if not below: permitted[-2].append(entry)
        peers[degree]=permitted
    # Different elbows can propose the same label. Query its actual ink
    # against the current fixed walls before constructing the elbow.
    labels={}
    only=1 if not available[2] else 2 if not available[1] else 0
    for degree,steps,relative in _marker_options(kind,minimum,only):
        first=steps[1]
        dx,dy=first
        direction=(1 if dx>0 else -1) if dx else (2 if dy>0 else -2)
        for x,y,prefixes in peers[degree][direction]:
            box=None
            if kind=="label":
                end=x+steps[-1][0],y+steps[-1][1]
                box=labels.get(end)
                if box is None:
                    box=shift(origin,*end)
                    if not walls.free(pad(box,1)):
                        box=False
                    labels[end]=box
                if not box:
                    continue
            leg=prefixes.get(first)
            if leg is None:
                leg=shift(relative[0],x,y)
                if not walls.free(leg):
                    leg=False
                prefixes[first]=leg
            if not leg:
                continue
            stem=[leg]
            for bounds in relative[1:]:
                line=shift(bounds,x,y)
                if not walls.free(line):
                    break
                stem.append(line)
            else:
                yield [(x+u,y+v) for u,v in steps],stem,box


def _horizontal(chains,runs,joints,net,walls,font):
    # Center first, then walk an equal distance to either side, left first.
    # This is the same stable order as sorting the whole list by distance.
    origin=marker_box("label",net,(0,0),font)
    for a,b in sorted((e for chain in chains for e in pairwise(chain)),key=lambda e:-dist(*e)):
        if a[1]!=b[1] or dist(a,b)<10:
            continue
        x,u=sorted((a[0],b[0]))
        middle=max(5,GRID*round((u-x-origin[2])/(2*GRID)))
        for step in range(0,ceil(u-x),5):
            for delta in ((middle-step,middle+step) if step else (middle,)):
                if delta<5 or delta>=ceil(u-x) or u-(x+delta)<3:
                    continue
                p=x+delta,a[1]
                box=shift(origin,*p)
                if (walls.free(pad(box,1),ink=True) and all(box_gap(box,s)>=1.5 for s in runs)
                        and all(box_gap(box,(*q,*q))>=4 for q in joints)):
                    return dict(x=p[0],y=p[1],kind="label",net=net,box=box,inline="segment")
    return None


def marker_branch(graph,tips,kind,net,walls,minimum,allow_inline=True,font=15,*,chains=None,tried_horizontal=False):
    # A straight pin escape already provides some or all of a vertical lead.
    # Measure from the terminal. Extending it a second time wastes a row of
    # space and can force a needless dogleg by the next channel.
    if kind in ("Ground","Power") and len(tips)==1 and len(graph)==2:
        tip=next(iter(tips))
        start=next(iter(graph[tip]))
        sign=-1 if kind=="Ground" else 1
        lead=sign*(start[1]-tip[1])
        if tip[0]==start[0] and lead>0:
            for n in dict.fromkeys((max(lead,minimum,DEFAULT_LEAD),max(lead,minimum))):
                end=(tip[0],tip[1]+sign*n)
                box=marker_box(kind,net,end,font)
                if walls.free(pad(box,1),ink=True) and (end==start or walls.free(line_box(start,end))):
                    if end!=start:
                        join(graph,[start,end])
                    return dict(x=end[0],y=end[1],kind=kind,net=net,box=box)
    if chains is None:
        chains=list(unbranched(graph))
    runs=[b for chain in chains for b in spans(chain)]
    joints=[p for p in graph if len(graph[p])>=3]
    # A real bend on a branched bus can carry its name without creating a
    # second junction and a redundant stub. Never credit two abutting tips.
    if kind=="label" and allow_inline and len(tips)>1:
        # Center two-terminal labels first. Preserve the compact bend fallback
        # on split buses, where an arbitrary segment may be ambiguous.
        for chain in chains if len(tips)>2 else ():
            for p in chain[1:-1]:
                if p in tips or len(graph[p])!=2:
                    continue
                box=marker_box(kind,net,p,font)
                if walls.free(pad(box,1),ink=True) and all(box_gap(box,b)>=1.5 for b in runs):
                    return dict(x=p[0],y=p[1],kind=kind,net=net,box=box,inline=True)
        # Native NET attributes can sit on the interior of an existing line.
        # This neither joins islands nor creates a junction or a loose tip.
        if not tried_horizontal:
            label=_horizontal(chains,runs,joints,net,walls,font)
            if label:
                return label
        if len(tips)==2:
            for chain in chains:
                for p in chain[1:-1]:
                    box=marker_box(kind,net,p,font)
                    if (p not in tips and len(graph[p])==2 and walls.free(pad(box,1),ink=True)
                            and all(box_gap(box,b)>=1.5 for b in runs)):
                        return dict(x=p[0],y=p[1],kind=kind,net=net,box=box,inline=True)
        # On dense IC banks use the long vertical leg before adding a stub.
        for a,b in sorted((e for chain in chains for e in pairwise(chain)),key=lambda e:-dist(*e)):
            if a[0]!=b[0] or dist(a,b)<15:
                continue
            y,v=sorted((a[1],b[1]))
            left,bottom,right,top=marker_box(kind,net,(0,0),font)
            reserve=2 if any(c in net for c in "_gjpqy") else 0
            for sign in (1,-1):
                for delta in range(5,ceil(v-y-2),5):
                    x=a[0]
                    mid=y+delta if sign==1 else v-delta
                    # A rotated underscore has descenders below the nominal
                    # baseline. Shift only the NET text, preserving its parent.
                    edge=reserve if reserve else bottom
                    box=((x-top-reserve,mid+left,x-edge,mid+right) if sign==1 else
                         (x+edge,mid-right,x+top+reserve,mid-left))
                    if (walls.free(pad(box,1),ink=True) and all(box_gap(box,s)>=1.5 for s in runs)
                            and all(box_gap(box,(*q,*q))>=4 for q in joints)):
                        return dict(x=x,y=mid,kind=kind,net=net,box=box,textOffset=[-sign*reserve,0],
                                    inline="segment",rotation=90 if sign==1 else 270)
    origin=marker_box(kind,net,(0,0),font) if kind=='label' else None
    for pts,stem,box in _stems(graph,tips,joints,kind,minimum,walls,origin):
        p,end=pts[0],pts[-1]
        if any(touch(b,u) and not (i==0 and inside(u,(*p,*p))) for i,b in enumerate(stem) for u in runs):
            continue
        if box is None:
            box=shift(origin,*end) if origin else marker_box(kind,net,end,font)
            if not walls.free(pad(box,1)):
                continue
        if any(box_gap(box,b)<1.5 for b in runs+stem[:-1]):
            continue
        join(graph,pts)
        return dict(x=end[0],y=end[1],kind=kind,net=net,box=box)
    return None


def short_branches(graph,checks):
    """Reject a winding RC path inside the search so another order can be tried."""
    for start,end,budget in checks:
        todo=[(start,0)]
        visited=set()
        while todo:
            p,d=todo.pop()
            if p in visited or d>budget:
                continue
            if p==end:
                break
            visited.add(p)
            todo.extend((n,d+dist(n,p)) for n in graph.get(p,()) if n not in visited)
        else:
            return False
    return True


def core(group,walls,reverse=False):
    """Build a tree along pin exits. A node at a branch is split on both sides."""
    targets=group["ports"]
    if len(targets)==1 and not group.get("rcPairs"):
        p=targets[0]
        graph=defaultdict(set)
        join(graph,[p["tip"],p["start"]])
        return graph
    tips={p["tip"] for p in targets}
    graph=defaultdict(set)
    pending=sorted(targets,key=lambda p:(p["start"],p["ref"],p["pin"]),reverse=reverse)
    first=pending.pop(0)
    join(graph,[first["tip"],first["start"]])
    while pending:
        goals=set(graph)-tips
        if not goals:
            return None
        nxt=min(pending,key=lambda z:min(dist(z["start"],p) for p in goals))
        pending.remove(nxt)
        steps=path(nxt["start"],goals,walls,1 if nxt["side"] in ("left","right") else 2)
        if not steps:
            return None
        join(graph,[nxt["tip"],*steps])
    if not short_branches(graph,group.get("rcPairs",())):
        return None
    return graph


def _straight(group,walls):
    """Represent an unobstructed horizontal pair by its exact single run.

    Only facing, integral pin exits qualify. Every point on the run remains
    available to the general branch search if an inline marker does not fit.
    """
    ports=group["ports"]
    if len(ports)!=2 or group.get("kind")!="label" or not group.get("allowInline",True):
        return None
    a,b=ports
    if a["tip"]>b["tip"]:
        a,b=b,a
    p,u,v,q=a["tip"],a["start"],b["start"],b["tip"]
    if (not p[1]==u[1]==v[1]==q[1] or not p[0]<u[0]<=v[0]<q[0]
            or not all(type(t[0]) is int for t in (p,u,v,q))):
        return None
    if u!=v:
        x,y,w,h=walls.room
        if max(w-x,h-y)>GRID*4096 or not walls.free((u[0],u[1],v[0],v[1])):
            return None
    for start,end,budget in group.get("rcPairs",()):
        if (start,end) not in ((p,q),(q,p)) or q[0]-p[0]>budget:
            return None
    return [[p,q]]


def finish_group(group,graph,walls,minimum,*,chains=None):
    compact=graph is None
    if compact:
        label=_horizontal(chains,spans(chains[0]),(),group["net"],walls,group.get("font",15))
        if label:
            return dict(net=group["net"],lines=chains,marker=label)
        a,b=group["ports"]
        graph=defaultdict(set)
        points=grid_steps([a["start"],b["start"]]) if a["start"]!=b["start"] else [a["start"]]
        join(graph,[a["tip"],*points,b["tip"]])
    tips={p["tip"] for p in group["ports"]}
    marker=None
    if group.get("kind"):
        marker=marker_branch(graph,tips,group["kind"],group["net"],walls,minimum,
                             group.get("allowInline",True),group.get("font",15),chains=chains,tried_horizontal=compact)
        if marker is None:
            return None
    if any(len(ns)==1 and p not in tips and (not marker or p!=(marker["x"],marker["y"]))
           for p,ns in graph.items()):
        return None
    # Inline text never modifies the trunk. Only regenerate after an edit.
    lines=chains if chains is not None and marker and marker.get("inline") else list(unbranched(graph))
    return dict(net=group["net"],lines=lines,marker=marker)


def even_leads(trees,owners,walls,minimum):
    """Match peer vertical stems by shortening only unobstructed single-pin leads."""
    rows=defaultdict(list)
    elbows=defaultdict(list)
    for tree,owner in zip(trees,owners):
        m=tree["marker"]
        if not m or m["kind"] not in ("Ground","Power") or len(tree["lines"])!=1:
            continue
        line=tree["lines"][0]
        tip=(m["x"],m["y"])
        sign=1 if m["kind"]=="Power" else -1
        if len(line)==4 and tip in (line[0],line[-1]):
            a,b,c,d=line if line[-1]==tip else line[::-1]
            if (a[0]==b[0] and b[1]==c[1] and c[0]==d[0] and (b[1]-a[1])*sign>0
                    and (d[1]-c[1])*sign>=minimum):
                key=(m["kind"],m["net"],sign,1 if c[0]>b[0] else -1)
                elbows[key].append((a,b,c,d,tree,owner))
            continue
        if len(line)!=2 or line[0][0]!=line[1][0] or tip not in line:
            continue
        anchor=line[1] if line[0]==tip else line[0]
        length=(tip[1]-anchor[1])*sign
        if length>=minimum:
            rows[m["kind"],m["net"],sign].append((length,anchor,tree,owner))
    for (kind,net,sign),group in rows.items():
        if len(group)<2:
            continue
        common=min(n for n,*_ in group)
        for length,(x,y),tree,owner in group:
            if length<=common:
                continue
            end=(x,y+sign*common)
            box=marker_box(kind,net,end)
            walls.owner=owner
            if not walls.free(pad(box,1),ink=True):
                continue
            tree["marker"].update(x=end[0],y=end[1],box=box)
            tree["lines"]=[[(x,y),end]]
            walls.put(pad(box,DEFAULT_GAP),owner)
    # Dense perpendicular banks often need a side escape. Snap neighboring
    # supply stems to a shared *column*, never electrically join them.
    for (kind,net,sign,side),group in elbows.items():
        if len(group)<2:
            continue
        for a,b,c,d,tree,owner in group:
            peers=[row for row in group if abs(row[1][0]-b[0])<=40]
            if len(peers)<2:
                continue
            x=side*max(side*row[2][0] for row in peers)
            tail=min(abs(row[3][1]-row[2][1]) for row in peers)
            if x==c[0] and abs(d[1]-c[1])==tail:
                continue
            if abs(x-c[0])>65:
                continue
            corner=(x,c[1])
            end=(x,c[1]+sign*tail)
            box=marker_box(kind,net,end)
            strokes=spans([b,corner,end])
            walls.owner=owner
            if (not all(walls.free(stroke,ink=True) for stroke in strokes)
                    or not walls.free(pad(box,1),ink=True)):
                continue
            tree["marker"].update(x=end[0],y=end[1],box=box)
            tree["lines"]=[[a,b,corner,end]]
            for stroke in strokes:
                walls.put(pad(stroke,DEFAULT_GAP),owner)
            walls.put(pad(box,DEFAULT_GAP),owner)
    return trees


def route_group(group,walls,minimum,reverse=False):
    chains=_straight(group,walls)
    if chains:
        return finish_group(group,None,walls,minimum,chains=chains)
    graph=core(group,walls,reverse)
    return finish_group(group,graph,walls,minimum) if graph else None


def reading_order(group):
    return group.get("pairOrder") or (group["net"],0)


def wire_first(walls,queue,minimum):
    """Reserve all RC paths before any supply, label or port may use space."""
    # A mirrored bank should fan out in its own direction. Try each reflected
    # ordering as well as uniform ordering before giving up a dense room.
    # Reversing single-pin groups does not change a trunk or its order.
    multi=[g["ports"][0]["side"] in ("right","top") for g in queue if len(g["ports"])>1]
    orientations=set()
    for mirror,reverse in ((True,False),(True,True),(False,False),(False,True)):
        key=tuple(reverse!=(mirror and side) for side in multi)
        if key in orientations:
            continue
        orientations.add(key)
        walls.rollback()
        trunks={}
        for g in queue:
            reflected=mirror and g["ports"][0]["side"] in ("right","top")
            walls.owner=id(g)
            chains=_straight(g,walls)
            tree=None
            if not chains:
                tree=core(g,walls,reverse!=reflected)
                if not tree:
                    break
                chains=list(unbranched(tree))
            trunks[id(g)]=tree,chains
            for line in chains:
                for b in spans(line):
                    walls.put(pad(b,DEFAULT_GAP),id(g))
        if len(trunks)!=len(queue):
            continue
        order=sorted(queue,key=lambda g:(0 if len(g["ports"])>1 and g["kind"]=="label" else
                                      1 if len(g["ports"])>1 else 2,reading_order(g)))
        attempted=set()
        checkpoint=len(walls.changes)
        for _ in range(min(20,len(queue)*2)):
            state=tuple(map(id,order))
            if state in attempted:
                order=order[1:]+order[:1]
                continue
            attempted.add(state)
            result=[]
            walls.rollback(checkpoint)
            for g in order:
                trunk,chains=trunks[id(g)]
                graph=None if trunk is None else defaultdict(set,{k:set(v) for k,v in trunk.items()})
                walls.owner=id(g)
                obj=finish_group(g,graph,walls,minimum,chains=chains)
                if not obj:
                    order=[g]+[v for v in order if v is not g]
                    break
                if not obj["marker"].get("inline"):
                    for line in obj["lines"]:
                        for b in spans(line):
                            walls.put(pad(b,DEFAULT_GAP),id(g))
                walls.put(pad(obj["marker"]["box"],DEFAULT_GAP),id(g))
                result.append(obj)
            else:
                return even_leads(result,map(id,order),walls,minimum)
            if not result:
                # This first marker failed with only fixed trunks present.
                # Placing more markers can only remove free space. A different
                # trunk geometry is required, not another marker permutation.
                break
    return None


def route_room(room,obstacles,groups,minimum=MIN_LEAD,*,report=None):
    """Reserve all pin escape corridors before routing any of the nets."""
    exits=[]
    for g in groups:
        for port in g["ports"]:
            p,q=port["tip"],port["start"]
            side=port["side"]
            exits.append((id(g),pad(line_box(p,add(q,OUT[side],-4)),1.95),
                          pad(line_box(p,q),DEFAULT_GAP)))
    def order(g):
        return (not bool(g.get("rcPairs")),len(g["ports"])<=1,-len(g["ports"]),reading_order(g))
    queue=sorted(groups,key=order)
    walls=Walls(room,obstacles,exits)
    if len(queue)>=12:
        # Short two-endpoint links have few detour options. Reserve them
        # before routing a distant trunk that could fence off the entire row.
        local=sorted(queue,key=lambda g:len(g["ports"])!=2)
        candidate=wire_first(walls,local,minimum)
        if not candidate and local!=queue:
            candidate=wire_first(walls,queue,minimum)
        if candidate:
            return candidate
    tried=set()
    blocked=Counter()
    for trial in range(max(4,min(len(groups)*2,16))):
        state=tuple(id(g) for g in queue),trial%2
        if state in tried:
            queue=queue[1:]+queue[:1]
            continue
        tried.add(state)
        result=[]
        walls.rollback()
        for g in queue:
            walls.owner=id(g)
            obj=route_group(g,walls,minimum,trial%2==1)
            if obj is None:
                blocked[g["net"]]+=1
                queue=[g]+[z for z in queue if z is not g]
                break
            for line in obj["lines"]:
                for b in spans(line):
                    walls.put(pad(b,DEFAULT_GAP+1),id(g))
            if obj["marker"]:
                walls.put(pad(obj["marker"]["box"],DEFAULT_GAP),id(g))
            result.append(obj)
        else:
            return even_leads(result,map(id,queue),walls,minimum)
    if report:
        report("route_exhausted",groups=len(groups),minPowerLead=minimum,
               failedNets=dict(blocked.most_common(4)))
    return None
