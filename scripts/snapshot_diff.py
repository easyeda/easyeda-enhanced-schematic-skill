"""Read-only snapshot diff or explicit native netlist comparison. Never proves a reopen."""
import argparse
import json
from pathlib import Path
import sys

from schematic import load


def index(data):
    if data.get("schema")!="sch-snapshot/1" or not data.get("bodySHA256"):
        raise ValueError("Need a normalized snapshot with its body digest")
    if data.get("netGaps")!=[] or data.get("unmodeled") or data.get("synthetic"):
        raise ValueError("Missing native nets or incomplete source coverage")
    visual=data.get("visual") or {}
    if visual.get("method")!="native-svg-canvas/1" or visual.get("gaps")!=[] or not visual.get("items"):
        raise ValueError("Incomplete visual coverage")
    target=data["target"]
    identity=tuple(target.get(k) for k in ("project","schematic","page"))
    if not all(identity) or target.get("pages",1)!=1:
        raise ValueError("Need an unambiguous single schematic page")
    out={k:{} for k in ("parts","pins","markers","wires","labels","annotations","frames")}
    def add(group,key,value):
        if not key or key in out[group]:
            raise ValueError("Ambiguous "+group+" identifier: "+str(key))
        out[group][key]=value
    def fields(c,keys):
        return {k:c.get(k) for k in keys.split()}
    unique=set()
    for c in data["components"]:
        if c["type"]!="part":
            add("markers",c["id"],fields(c,"type net direction x y rotation mirror visible"))
            continue
        ref=c["designator"]
        native=c.get("native") or {}
        if not c.get("uniqueId") or not all(native.get(k) for k in ("mpn","device","symbol","footprint")):
            raise ValueError("Missing identity for "+ref)
        if c["uniqueId"] in unique:
            raise ValueError("Duplicate component Unique ID: "+ref)
        unique.add(c["uniqueId"])
        add("parts",ref,dict(**fields(c,"id uniqueId x y rotation mirror visible"),
                            **fields(native,"device symbol footprint mpn")))
        nets={row["number"]:row.get("net") for row in native["pins"]}
        if not nets or len(nets)!=len(native["pins"]) or sorted(nets)!=sorted(q["number"] for q in c["pins"]):
            raise ValueError("Pin inventory mismatch: "+ref)
        for q in c["pins"]:
            key=ref+":"+q["number"]
            value=nets[q["number"]]
            if type(q.get("nc")) is not bool or q["nc"]==bool(value):
                raise ValueError("Incomplete pin net or inconsistent NC at "+key)
            add("pins",key,dict(net=value,**fields(q,"nc x y side pinName")))
    for w in data["wires"]:
        if not w["segments"] or len(w["segments"])!=len(w["widths"]):
            raise ValueError("Incomplete wire "+w["id"])
        lines=[]
        for (x,y,u,v),width in zip(w["segments"],w["widths"]):
            a,b=sorted(((x,y),(u,v)))
            lines.append([*a,*b,width])
        add("wires",w["id"],dict(net=w.get("net"),segments=sorted(lines)))
        if w.get("labels"):
            add("labels",w["id"],sorted(w["labels"],key=lambda z:(z["x"],z["y"],z["net"])))
    for group,field in (("annotations","texts"),("frames","rectangles")):
        for row in data[field]:
            add(group,row["id"],row)
    return identity,out


def compare(before,after):
    identity,a=index(before)
    other,b=index(after)
    if identity!=other:
        raise ValueError("Snapshots are from different pages")
    changes={}
    for group,left in a.items():
        right=b[group]
        rows=[dict(key=key,before=left.get(key),after=right.get(key))
              for key in sorted(left.keys() | right.keys()) if left.get(key)!=right.get(key)]
        if rows:
            changes[group]=rows
    def net_key(row):
        if row is not None:
            return row["net"],row["nc"]
    electrical=[row["key"] for row in changes.get("pins",[])
                if net_key(row["before"])!=net_key(row["after"])]
    body=before["bodySHA256"]!=after["bodySHA256"]
    return dict(schema="sch-diff/1",page=identity[2],status="changed" if changes or body else "unchanged",
                bodyChanged=body,pinNetOrNcChanges=electrical,changes=changes,written=False,
                unchecked=["reopen process","DRC","actual glyph bounds","independent electrical review"])


def _net_index(data):
    """Index manufacturer data and pins, independent of regenerated local UUIDs."""
    raw=data.get("components")
    if not isinstance(raw,dict) or not raw or data.get("version")!="2.0.0":
        raise ValueError("Expected a populated native JLCEDA 2.0.0 netlist")
    parts,pins={},{}
    def key(value):
        if not isinstance(value,str) or not value or value!=value.strip():
            raise ValueError("Ambiguous native netlist identifier")
        return value
    for item in raw.values():
        attrs=item["props"]
        ref=key(attrs["Designator"])
        if ref in parts:
            raise ValueError("Duplicate designator: "+ref)
        fields=("Supplier Part","Manufacturer","Manufacturer Part","Value","FootprintName")
        parts[ref]={k:attrs.get(k) for k in fields}
        if not any(parts[ref].get(k) for k in ("Supplier Part","Manufacturer Part")):
            raise ValueError("Missing part identity: "+ref)
        rows=item["pinInfoMap"]
        if not isinstance(rows,dict) or not rows:
            raise ValueError("Missing pin inventory: "+ref)
        for number,row in rows.items():
            pin=(ref,key(number))
            if key(row["number"])!=number or pin in pins:
                raise ValueError("Ambiguous pin at "+ref)
            value=row["net"]
            if value is not None and not isinstance(value,str):
                raise ValueError("Invalid net name at "+ref)
            if value and value!=value.strip():
                raise ValueError("Whitespace in net name at "+ref)
            pins[pin]=dict(name=row["name"],net=value or "")
    return parts,pins


def compare_nets(before,after):
    left,a=_net_index(before)
    right,b=_net_index(after)
    devices=[dict(ref=ref,before=left.get(ref),after=right.get(ref))
             for ref in sorted(left.keys()|right.keys()) if left.get(ref)!=right.get(ref)]
    changed=[]
    for pin in sorted(a.keys()|b.keys()):
        x,y=a.get(pin),b.get(pin)
        if x==y:
            continue
        kind=("removed" if y is None else "added" if x is None else
              "lost" if x["net"] and not y["net"] else "connected" if not x["net"] and y["net"] else
              "reassigned" if x["net"]!=y["net"] else "renamed")
        changed.append(dict(ref=pin[0],pin=pin[1],change=kind,before=x,after=y))
    return dict(schema="sch-net-diff/1",scope="native-netlist-only",written=False,
                status="changed" if devices or changed else "unchanged",
                partCounts=[len(left),len(right)],pinCounts=[len(a),len(b)],
                emptyNetCounts=[sum(not p["net"] for p in m.values()) for m in (a,b)],
                changedParts=devices,changedPins=changed,
                unchecked=["explicit NC vs open","physical wires","page identity","reopen","DRC",
                           "device internals","independent electrical review"])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("before",type=Path)
    p.add_argument("after",type=Path)
    p.add_argument("--netlists",action="store_true",
                   help="Compare two independently exported native netlists by reference and pin")
    args=p.parse_args()
    try:
        if args.before.samefile(args.after):
            raise ValueError("Use two independently exported netlists" if args.netlists else "Use two independently captured snapshot files")
        validator=compare_nets if args.netlists else compare
        result=validator(load(args.before),load(args.after))
        print(json.dumps(result,ensure_ascii=False,indent=None if args.netlists else 2,allow_nan=False))
    except (OSError,ValueError,TypeError,AttributeError,KeyError,IndexError,OverflowError) as exc:
        p.error(str(exc))
    return int(result["status"]!="unchanged")


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
