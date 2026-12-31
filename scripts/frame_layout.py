"""Deterministic landscape A3/A4 module packing in reading order, before library measurement."""
from math import ceil, isfinite, log

STEP = 5
GUTTER = 15
# Landscape extents in 0.01-inch drawing units, rounded to the nearest grid.
PAPER = {"A3":(1655,1170),"A4":(1170,825)}
LEFT = 35


def sheet_size(plan):
    sheet=plan.get("sheet",{})
    if not isinstance(sheet,dict) or sheet.get("paper","A3") not in ("A3","A4"):
        raise ValueError("sheet.paper must be A3 or A4")
    paper=sheet.get("paper","A3")
    return paper,*PAPER[paper]


def _value(n, key):
    if type(n) not in (float,int) or not isfinite(n) or n<=0:
        raise ValueError("Expected a positive number for "+key)
    return n


def _width(text, size):
    # Conservative allocation only. Final typography comes from the native SVG.
    return ceil(size * sum(1.05 if ord(c)>127 else .76 for c in text))


def _split(total, weights, minima):
    """Allocate by weight while respecting minimums, then distribute grid remainders."""
    lengths=[ceil(n/STEP) for n in minima]
    available=(total-GUTTER*(len(weights)-1))//STEP
    if sum(lengths)>available:
        return []
    active=set(range(len(weights)))
    while active:
        amount=sum(weights[i] for i in active)
        proposed={i:available*weights[i]/amount for i in active}
        small={i for i in active if proposed[i]<lengths[i]}
        if small:
            available-=sum(lengths[i] for i in small)
            active-=small
            continue
        for i in active:
            lengths[i]=int(proposed[i])
        missing=available-sum(lengths[i] for i in active)
        order=sorted(active,key=lambda i:(lengths[i]-proposed[i],i))
        for i in order[:missing]:
            lengths[i]+=1
        break
    return [n*STEP for n in lengths]


def _partitions(count, rows=4):
    if count==0:
        yield ()
    elif rows:
        for n in range(max(1,count-5*(rows-1)),min(5,count)+1):
            for tail in _partitions(count-n,rows-1):
                yield (n,*tail)


def pack(plan):
    paper,w,h=sheet_size(plan)
    width,height,top=w-2*LEFT,h-125,h-30
    modules=plan["modules"]
    if not isinstance(modules,list) or not 1<=len(modules)<=20:
        raise ValueError(f"{paper} auto layout supports 1 to 20 modules. Split larger pages.")
    if len({m["title"] for m in modules})!=len(modules):
        raise ValueError("Each module needs a unique title")
    style=plan.get("frameStyle","reference")
    if style not in ("reference","custom"):
        raise ValueError("Unsupported frameStyle")
    parts=plan.get("parts",{})
    members=[ref for m in modules for ref in m["members"]]
    if (any(not m["members"] for m in modules) or len(set(members))!=len(members)
            or (parts and set(parts)!=set(members))):
        raise ValueError("Every device must belong to one non-empty module")
    weights,minimum_width,minimum_height=[],[],[]
    for m in modules:
        if not isinstance(m["title"],str) or not m["title"].strip():
            raise ValueError("Missing a module heading")
        note=m.get("note","")
        if not isinstance(note,str) or (note and (not note.strip() or not note.isprintable())):
            raise ValueError("Use one short, printable module note")
        # Area tracks both occupied bodies and the routing space for fanout.
        pins=sum(len(parts.get(r,{}).get("pinMap",{})) for r in m["members"])
        estimated=(6+len(m["members"])*2+pins)**.75
        weights.append(_value(m.get("areaWeight",estimated),"areaWeight"))
        minimum_width.append(max(_width(note,10)+35,_value(m.get("minWidth",220),"minWidth"),
                                 _width(m["title"],14 if style=="custom" else 11)+35))
        minimum_height.append(max(55 if note else 35,_value(m.get("minHeight",180),"minHeight")))
    total_weight=sum(weights)
    # Row splits recur in many partitions. Cache just the local allocations,
    # and keep the arithmetic order of the original per-module score.
    row_cache={}
    best=None
    for cuts in _partitions(len(modules)):
        rows=[]
        pos=0
        for size in cuts:
            key=pos,size
            row=row_cache.get(key)
            if row is None:
                end=pos+size
                group=weights[pos:end]
                spans=_split(width,group,minimum_width[pos:end])
                row=spans,group,sum(group),max(minimum_height[pos:end])
                row_cache[key]=row
            if not row[0]:
                break
            rows.append(row)
            pos+=size
        if len(rows)!=len(cuts):
            continue
        masses=[r[2] for r in rows]
        baseline=sum(masses)/len(rows)
        height_mins=[r[3] for r in rows]
        penalty=.04*sum(abs(a-b) for a,b in zip(cuts,cuts[1:]))
        # Each score term is nonnegative. Once it cannot beat the incumbent
        # the remainder of this height assignment cannot change the winner.
        seen=set()
        for blend in (1,.5,0):
            needs=[(1-blend)*baseline+blend*n for n in masses]
            heights=tuple(_split(height,needs,height_mins))
            if not heights or heights in seen:
                continue
            seen.add(heights)
            cost=0
            for (spans,group,_,_),h in zip(rows,heights):
                for w,weight in zip(spans,group):
                    cost+=log((w/h)/1.35)**2 + 1.5*log((w*h*total_weight)/(width*height*weight))**2
                if best is not None and cost>=best[0]:
                    break
            else:
                cost+=penalty
                if best is None or cost<best[0]:
                    best=cost,rows,heights
    if best is None:
        raise ValueError(f"No {paper} layout fits module dimensions and text. Repartition or choose a larger sheet.")
    # Materialize geometry only for the winning partition.
    rects=[]
    y=top
    for row,h in zip(best[1],best[2]):
        x=LEFT
        for w in row[0]:
            rects.append(dict(x=x,top=y,width=w,height=h))
            x+=w+GUTTER
        y-=h+GUTTER
    return rects


def adaptive(plan):
    boxes=pack(plan)
    custom=plan.get("frameStyle")=="custom"
    border="#243F61" if custom else "#1A237E"
    accent="#5D81AB" if custom else "#4A90E2"
    ink="#134C78" if custom else "#1565C0"
    frame=dict(rectangles=[],texts=[])

    def rect(role,x,top,width,height,stroke,weight=1,**extra):
        radius=4 if role=="module" else 0
        frame["rectangles"].append(dict(role=role,x=x,top=top,width=width,height=height,stroke=stroke,
                weight=weight,radiusX=radius,radiusY=radius,fill="NONE",fillColor=None,
                line="SHORT_DASH" if radius else "SOLID",**extra))

    def label(role,content,x,y,size,bold,color,**extra):
        if content:
            frame["texts"].append(dict(role=role,value=content,x=x,y=y,fontFamily="Arial",
                    fontWeight=bold,fontSize=size,align="LEFT_TOP",color=color,**extra))

    paper,w,h=sheet_size(plan)
    rect("outer",0,h,w,h,border,2)
    rect("inner",15,h-15,w-30,h-30,border)
    rect("title",15,75,w-30,60,border)
    target=plan.get("target",{})
    sheet=plan.get("sheet",{})
    title=sheet.get("title",target.get("projectName",""))
    subtitle=sheet.get("subtitle",target.get("schematicName",""))
    page=sheet.get("page",target.get("pageName","P1"))
    revision=plan.get("version","")
    if target.get("pageName") and target["pageName"]!=page:
        raise ValueError("Sheet name does not match target")
    index=sheet.get("index")
    count=sheet.get("total")
    number=""
    if "index" in sheet or "total" in sheet:
        if type(index) is not int or type(count) is not int or not 1<=index<=count<=9999:
            raise ValueError("Use integer sheet.index and sheet.total with 1 <= index <= total <= 9999")
        number=f"{index} / {count}"

    def field(value,x,y,size,width,*,prefix="",bold=False):
        if not isinstance(value,str) or not value.isprintable() or (value and not value.strip()):
            raise ValueError("Use single-line title block text")
        if value:
            content=prefix+value
            if _width(content,size)>width:
                raise ValueError(f"Shorten title block text at ({x},{y})")
            label("title",content,x,y,size,bold,border)

    # Two baselines. Metadata is optional and always comes from the plan.
    # Never fabricate a person's name, signoff, date or a sheet count.
    people="author" in sheet or "reviewer" in sheet
    meta=w-555-(210 if people else 0)
    field(title,35,64,16,meta-55,bold=True)
    field(subtitle,35,38,11,meta-55)
    if people:
        field(sheet.get("author",""),meta,62,11,195,prefix="绘制  ")
        field(sheet.get("reviewer",""),meta,38,11,195,prefix="复核  ")
    field(revision,w-555,62,11,285,prefix="REV  ",bold=True)
    field(sheet.get("date",""),w-555,38,11,285)
    field(page,w-250,62,12,205,bold=True)
    field(paper,w-250,38,11,45,bold=True)
    field(number,w-185,38,11,150)
    for i,(module,box) in enumerate(zip(plan["modules"],boxes),1):
        rect("module",**box,stroke=accent,module=i)
        label("heading",module["title"],box["x"]+10,box["top"]-10,14 if custom else 11,
              True,ink,module=i)
        label("note",module.get("note",""),box["x"]+10,box["top"]-33,10,False,"#37474F",module=i)
    return frame
