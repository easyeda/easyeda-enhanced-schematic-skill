"""Summarize placement and annotation style without exporting names, nets or IDs."""
import argparse
from collections import Counter
from functools import reduce
from math import gcd
import json
from schematic import load


def measure(data):
    if data.get("schema") != "sch-snapshot/1":
        raise ValueError("Expected a normalized active-page snapshot")
    parts = [c for c in data["components"] if c["type"]=="part"]
    pins = [p for c in parts for p in c["pins"]]
    segments = [seg for w in data["wires"] for seg in w["segments"]]
    coords = [v for p in data["components"]+pins for v in (p["x"],p["y"])]
    coords.extend(v for s in segments for v in s)
    grid = reduce(gcd, map(int,coords), 0) if all(float(v).is_integer() for v in coords) else None
    lengths, aligned, named = Counter(), 0, 0
    for w in data["wires"]:
        if w["net"] and len(w["segments"])==1:
            x,y,u,v=w["segments"][0]
            lengths[abs(u-x)+abs(v-y)]+=1
        ends={tuple(xy) for s in w["segments"] for xy in (s[:2],s[2:])}
        for label in w["labels"]:
            aligned += (label["x"],label["y"]) in ends
            named += 1
    # Carry over style classes only. Never export a reusable coordinate
    # table, even when the user supplied the entire measured drawing.
    frames=Counter()
    for r in data["rectangles"]:
        x,y,w,h=r["x"],r["top"],r["width"],r["height"]
        count=sum(x<p["x"]<x+w and y-h<p["y"]<y for p in parts)
        shape="wide" if w>1.5*h else "tall" if h>1.5*w else "balanced"
        frames[r["line"],r["weight"],shape,count]+=1
    keys = ("fontFamily","fontSize","fontWeight","color","align")
    styles = Counter(tuple(t[k] for k in keys) for t in data["texts"])
    return dict(schema="sch-style/2",unit="0.01 inch",axis="Y up",observedGrid=grid,
                components=dict(Counter(c["type"] for c in data["components"])),
                pins=len(pins),nc=sum(p.get("nc") is True for p in pins),
                wireGroups=len(data["wires"]),segments=len(segments),
                zeroLength=sum((x,y)==(u,v) for x,y,u,v in segments),
                diagonal=sum(x!=u and y!=v for x,y,u,v in segments),
                singleNamedLengths=dict(sorted(lengths.items())),visibleLabels=named,
                labelAtVertex=aligned,
                rectangles=[dict(line=line,weight=weight,shape=shape,anchorsInside=count,count=n)
                            for (line,weight,shape,count),n in frames.most_common()],
                typography=[dict(zip(keys,style),count=count) for style,count in styles.most_common()],
                unmodeled=sum((data.get("unmodeled") or {}).values()))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot")
    print(json.dumps(measure(load(p.parse_args().snapshot)),indent=2,allow_nan=False))
