"""Deterministic vector preview of validated offline layout coordinates.

This is an approximation for checking readability. The editor owns symbol
artwork and glyphs. Never feed this SVG back into an electrical workflow.
"""
from xml.etree import ElementTree as ET
from spatial import bounds
from svg_output import canvas, serialize


def _num(v):
    return f"{v:.6f}".rstrip("0").rstrip(".") or "0"


def render(scene):
    if scene.get("visual",{}).get("method")!="projected-bounds-only":
        raise ValueError("Use the native SVG for an editor snapshot")
    frames=[bounds(r) for r in scene["rectangles"]]
    boxes=frames+[item["box"] for item in scene["visual"]["items"]]
    x0=min(b[0] for b in boxes)-12
    y0=-max(b[3] for b in boxes)-12
    width=max(b[2] for b in boxes)-x0+12
    height=-min(b[1] for b in boxes)-y0+12
    svg=canvas(role="img",
                   viewBox=" ".join(map(_num,(x0,y0,width,height+24))),
                   width=_num(width),height=_num(height+24))
    ET.SubElement(svg,"title").text="离线排版预览 · 仅供查看位置与走线"
    ET.SubElement(svg,"desc").text="简化符号和字形。器件方向、极性、网络和连接须在 EDA 中独立复核。"
    ET.SubElement(svg,"style").text=("""
      .paper {fill:#fff} .frame {stroke:#8aa3bd;fill:none;stroke-width:1}
      .body {fill:#f3f7fc;stroke:#244d72;stroke-width:1.4}
      .wire,.ground,.pin,.cap,.port {fill:none;stroke-linecap:round;stroke-linejoin:round;stroke-width:1.5}
      .wire,.ground {stroke:#087766} .node {fill:#087766}
      .pin,.cap {stroke:#244d72} .cap {stroke-width:2.3}
      .port {stroke:#215fb8} .nc {stroke:#bd4e20;fill:none;stroke-width:1.4}
      text {font-family:Arial,'Microsoft YaHei',sans-serif;fill:#243a51}
      .part-id,.heading {font-weight:bold;fill:#1e4365}
      .value,.terminal,.legend {fill:#52677d} .signal {fill:#205dac;font-weight:600}
    """)
    def box(b,cls,**attrs):
        a,c,d,e=b
        return ET.SubElement(svg,"rect",{"x":_num(a),"y":_num(-e),"width":_num(d-a),
                       "height":_num(e-c),"class":cls,**attrs})
    def stroke(cls,pts,**attrs):
        points=" ".join(f"{_num(x)},{_num(-y)}" for x,y in pts)
        return ET.SubElement(svg,"polyline",{"class":cls,"points":points,**attrs})
    def line(cls,x,y,u,v,**attrs):
        return stroke(cls,[(x,y),(u,v)],**attrs)
    def label(cls,x,y,value,size,angle=0,anchor="middle",limit=None):
        if not value:
            return
        attrs={"class":cls,"x":_num(x),"y":_num(-y),"font-size":_num(size),
               "text-anchor":anchor,"dominant-baseline":"central"}
        if angle:
            attrs["transform"]=f"rotate({-angle} {_num(x)} {_num(-y)})"
        # CJK sheet annotations need a full em. Counting them as Latin
        # characters can push an otherwise valid note through its frame.
        if limit and size*sum(1.02 if ord(ch)>127 else .58 for ch in str(value))>limit:
            attrs.update(textLength=_num(limit),lengthAdjust="spacingAndGlyphs")
        ET.SubElement(svg,"text",attrs).text=str(value)
    box((x0,-y0-height-24,x0+width,-y0),"paper")
    for rect,b in zip(scene["rectangles"],frames):
        style={"stroke-dasharray":"6 5"} if rect["line"]=="SHORT_DASH" else {}
        box(b,"frame",rx=_num(rect.get("radiusX") or 0),**style)
    for w in scene["wires"]:
        for a,b,c,d in w["segments"]:
            line("wire",a,b,c,d,**{"data-net":w.get("net","")})
    for node in scene["visual"]["junctions"]:
        if node["radius"]>=3:
            ET.SubElement(svg,"circle",{"cx":_num(node["x"]),"cy":_num(-node["y"]),"r":"2.6","class":"node"})
    markers={f"draft-end-{i}":m for i,m in enumerate(scene["previewMarkers"],1)}
    for marker in markers.values():
        x,y,kind,net=(marker[k] for k in ("x","y","kind","net"))
        if kind=="Ground":
            line("ground",x,y,x,y-5)
            for k in range(3):
                half=8-k*3
                line("ground",x-half,y-5-3*k,x+half,y-5-3*k)
            if net!="GND":
                label("terminal",x,y-17,net,8,limit=22)
        elif kind=="Power":
            line("ground",x,y,x,y+6)
            line("ground",x-6,y+6,x+6,y+6)
            label("signal",x,y+15,net,10)
        elif kind in ("IN","OUT"):
            length=32+8*len(net)
            a,b=x-length,x
            shape=[(a,y-8),(b-8,y-8),(b,y),(b-8,y+8),(a,y+8),(a,y-8)]
            if kind=="OUT":
                shape=[(a+b-u,v) for u,v in shape]
            stroke("port",shape)
            label("signal",x-length/2,y,net,10)
    visible={}
    for part in scene["components"]:
        if part["type"]!="part":
            continue
        for row in part.get("visible",[]):
            if "id" in row:
                visible[row["id"]]=row
        body=part["body"]
        l,b,r,t=(body[k] for k in ("minX","minY","maxX","maxY"))
        ref=part["designator"]
        pins=part["pins"]
        # Library symbols are not reconstructed from a designator. Only
        # the explicit synthetic demonstration capacitor has known plates.
        cap=bool(part.get("previewCapacitor") and len(pins)==2 and pins[0]["x"]==pins[1]["x"])
        if cap:
            mid=(t+b)/2
            for y in (mid+2.5,mid-2.5):
                line("cap",l,y,r,y)
        else:
            box((l,b,r,t),"body",**{"data-ref":ref})
        for p in pins:
            x,y=p["x"],p["y"]
            end={"left":(l,y),"right":(r,y),"top":(x,t),"bottom":(x,b)}.get(p["side"])
            if cap:
                end=(x,mid+(2.5 if y>mid else -2.5))
            if end:
                line("pin",x,y,*end)
            if p["nc"]:
                line("nc",x-2,y-2,x+2,y+2)
                line("nc",x-2,y+2,x+2,y-2)
    annotations={t["id"]:t for t in scene["texts"]}
    for item in scene["visual"]["items"]:
        if item["kind"] not in ("text","pinText"):
            continue
        l,b,r,t=item["box"]
        uid=item["id"]
        src=annotations.get(uid,{})
        attr=visible.get(uid,{})
        marker=markers.get(uid,{})
        value=item.get("content") or attr.get("value") or src.get("value")
        if not value:
            continue
        angle=marker.get("rotation",src.get("rotation",0)) or 0
        vertical=angle%180==90
        size=min(18,(r-l if vertical else t-b)*1.12)
        limit=t-b if vertical else r-l
        cls=("signal" if marker else "heading" if src and src.get("fontWeight") else
             "terminal" if item["kind"]=="pinText" else "part-id" if attr.get("key")=="Designator" else "value")
        left_aligned=not angle and src.get("align")=="LEFT_TOP"
        label(cls,l if left_aligned else (l+r)/2,(b+t)/2,value,size,angle,
              anchor="start" if left_aligned else "middle",limit=limit)
    label("legend",x0+12,-(y0+height+8),"离线排版预览    /    简化符号，需在 EDA 中回读复核",10,anchor="start",limit=width-24)
    return serialize(svg)
