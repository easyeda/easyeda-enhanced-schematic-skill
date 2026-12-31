"""Offline, page-local RC attachment gate. Both errors and gaps block acceptance.

Each policy.rc entry names an IC, its pin, the RC terminal and an
ordered list of two-terminal parts from the RC towards the IC. Net names can
disqualify a path but never create one. Confirm pin roles and native nets too.
"""
from collections import defaultdict
from heapq import heappop, heappush
from math import isfinite
import re

from part_roles import is_rc, is_passive, is_connector
from geometry_review import net, point, records


# In schematic units. A drawing plan may tighten but cannot relax these limits.
MAX_BODY_GAP = 100
MAX_WIRE = 120
MAX_DETOUR = 40


def limits(plan):
    result = {}
    for field, cap in (("maxRcGap", MAX_BODY_GAP), ("maxRcWire", MAX_WIRE),
                       ("maxRcDetour", MAX_DETOUR)):
        value = plan.get(field, cap)
        if type(value) not in (int, float) or not isfinite(value) or value <= 0:
            raise ValueError(field + " must be a positive finite number")
        result[field] = min(value, cap)
    return result


def distance(a,b):
    return abs(a[0]-b[0])+abs(a[1]-b[1])


def envelope_gap(a,b):
    return (max(0, a["minX"]-b["maxX"], b["minX"]-a["maxX"]) +
            max(0, a["minY"]-b["maxY"], b["minY"]-a["maxY"]))


def text(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def strings(values):
    return isinstance(values, list) and all(map(text, values)) and len(set(values)) == len(values)


def xy(obj):
    return point(obj["x"], obj["y"])


class Page:
    """Connectivity index. Only positive, orthogonal line edges count as paths."""
    def __init__(self, data):
        self.parents = {}
        self.parts = defaultdict(list)
        self.contacts = defaultdict(set)
        self.markers = set()
        self.names = defaultdict(set)
        self.links = defaultdict(set)
        self.terminations = defaultdict(set)
        assignments = []
        for _, wire in records(data["wires"], "wire"):
            name = None
            for x, y, u, v in wire["segments"]:
                a, b = point(x, y), point(u, v)
                if a == b or (x != u and y != v):
                    continue
                self.links[a].add(b)
                self.links[b].add(a)
                self.parents[self.root(a)] = self.root(b)
                if name is None:
                    name = net(wire)
                if name:
                    assignments.append((a, name))
        for at, name in assignments:
            self.names[self.root(at)].add(name.strip().upper())
        for uid, obj in records(data["components"], "component"):
            if obj["type"] == "part":
                ref = obj.get("designator")
                if not text(ref):
                    raise ValueError(f"Missing or ambiguous designator at {uid}")
                self.parts[ref].append(obj)
                observed = defaultdict(set)
                for entry in obj.get("native", {}).get("pins", []):
                    name = net(entry)
                    if name:
                        observed[entry["number"]].add(name.strip().upper())
                for _, pin in records(obj["pins"], ref):
                    if pin.get("nc") is False:
                        at = xy(pin)
                        node = self.root(at)
                        self.contacts[node].add(ref)
                        self.terminations[node].add((ref,at))
                        self.names[node].update(observed.get(pin["number"], ()))
            elif obj["type"] in ("netflag", "netport") and net(obj):
                at = xy(obj)
                node = self.root(at)
                self.markers.add(node)
                self.terminations[node].add((None,at))
                self.names[node].add(net(obj).strip().upper())

    def route(self, start, goal):
        """Shortest visible path. Text, equal net names and pin bars add no edges."""
        if start==goal or start not in self.links or goal not in self.links:
            return None
        if goal in self.links[start]:
            # No orthogonal walk is shorter than this single edge.
            return distance(start,goal),[start,goal]
        queue=[(0,start)]
        cost={start:0}
        parent={}
        while queue:
            length,p=heappop(queue)
            if length!=cost[p]:
                continue
            if p==goal:
                path=[p]
                while p in parent:
                    p=parent[p]
                    path.append(p)
                return length,path[::-1]
            for q in sorted(self.links[p]):
                candidate=length+distance(p,q)
                if candidate<cost.get(q,float("inf")):
                    cost[q]=candidate
                    parent[q]=p
                    heappush(queue,(candidate,q))
        return None

    def root(self, at):
        self.parents.setdefault(at, at)
        while self.parents[at] != at:
            self.parents[at] = self.parents[self.parents[at]]
            at = self.parents[at]
        return at

    def node(self, obj):
        return self.root(xy(obj))

    def pins(self, ref):
        matches = self.parts.get(ref, [])
        return matches[0]["pins"] if len(matches) == 1 else []


def review(data, policy, evidence=None, *, page=None):
    """Return a list of blocking findings for a normalized sch-snapshot/1."""
    try:
        if data["schema"] != "sch-snapshot/1" or data.get("unmodeled"):
            raise ValueError("Incomplete or unsupported page")
        page = page or Page(data)
        if not page.parts:
            raise ValueError("No parts on page")
        mappings, ics = policy["rc"], policy["ics"]
        excluded = policy.get("excludePins", [])
        if not (isinstance(mappings, dict) and all(map(text, mappings)) and
                strings(ics) and strings(policy["returns"]) and strings(excluded)):
            raise ValueError("Invalid rc, ics, returns or excludePins")
        traces=[]
        result=_check(page, mappings, ics, {s.upper() for s in policy["returns"]}, excluded,
                      limits(policy),traces,policy)
        if not result and evidence is not None:
            evidence.extend(traces)
        return result
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
        return [dict(severity="gap", code="rc_invalid_input", reason=str(exc))]


def _check(page, mappings, ics, returns, excluded, bounds, traces, policy):
    findings = []

    def report(ref, code, severity="gap", **context):
        findings.append(dict(designator=ref, code="rc_" + code, severity=severity, **context))

    def is_return(name):
        return name in returns or re.fullmatch(
            r"(?:[A-Z]*GND|[A-Z]*VSS|0V)(?:[_-][A-Z0-9_]+|\d+)?", name)

    all_refs = set(page.parts) | set(policy.get("parts", {})) | set(mappings)
    required = {ref for ref in all_refs if is_passive(ref, policy)}
    groups=defaultdict(list)
    for group in policy.get("modules",[]):
        for ref in group["members"]:
            groups[ref].append(group["title"])
    ic_pins=defaultdict(list)
    for ic in ics:
        for pin in page.pins(ic):
            ic_pins[ic,pin["number"]].append(pin)
        if ic in required or is_connector(ic, policy) or not page.pins(ic) or re.fullmatch(r"(?:J|P|CONN?|TP|HDR|PORT|Q|D|L)\d+[A-Z]?",ic,re.I):
            report(ic, "invalid_ic")
    for item in excluded:
        ic, _, num = item.partition(":")
        if ic not in ics or not num or len(ic_pins[ic,num]) != 1:
            report(ic, "invalid_exclusion", pin=num)

    def two_pins(ref, device):
        pins = page.pins(device)
        if len(pins) != 2 or len({p["number"] for p in pins if text(p["number"])}) != 2:
            report(ref, "need_two_pins", device=device, count=len(pins))
            return []
        for pin in pins:
            if pin.get("nc") is not False:
                report(ref, "nc" if pin.get("nc") is True else "unknown_nc",
                       "error" if pin.get("nc") is True else "gap",
                       device=device, pin=pin["number"], at=xy(pin))
                return []
        a, b = map(page.node, pins)
        if a == b or page.names[a] & page.names[b]:
            report(ref, "short", "error", device=device, at=list(map(xy, pins)))
            return []
        for pin in pins:
            if len(page.names[page.node(pin)]) > 1:
                report(ref, "conflicting_nets", "error", device=device, at=xy(pin))
                return []
        return pins

    def trace(ref, pins, rule):
        if (not isinstance(rule, dict) or set(rule) - {"ic", "pin", "via", "terminal"} or
                rule.get("ic") not in ics or not text(rule.get("pin")) or
                not strings(rule.get("via", [])) or
                rule.get("terminal") not in [p["number"] for p in pins]):
            report(ref, "invalid_mapping")
            return
        ic, number, via = rule["ic"], rule["pin"], rule.get("via", [])
        if "modules" in policy and (len(groups[ic])!=1 or any(
                groups[device]!=groups[ic] for device in [ref,*via])):
            report(ref, "outside_ic_module", "error", ic=ic)
            return
        targets = ic_pins[ic,number]
        if len(targets) != 1 or ref in via or set(via) & set(ics):
            report(ref, "ambiguous_path", ic=ic, pin=number, via=via)
            return
        target = targets[0]
        if target.get("nc") is not False:
            report(ref, "ic_nc", "error" if target.get("nc") is True else "gap",
                   ic=ic, pin=number, at=xy(target))
            return
        if (f"{ic}:{number}" in excluded or
                is_return(str(target.get("pinName") or target.get("name") or "").upper())):
            report(ref, "excluded_anchor", "error", ic=ic, pin=number)
            return
        # Walk backwards from the exact IC pin. Cross a component only when
        # its entry pin is unique and its two nodes are different.
        current = page.node(target)
        origin,from_pin=ic,target
        path=[]
        seen = set()
        for step in [*reversed(via), ref]:
            context = dict(ic=ic, pin=number, device=step, at=current)
            if current in seen or any(is_return(n) for n in page.names[current]):
                report(ref, "return_or_loop", "error", nets=sorted(page.names[current]), **context)
                return
            seen.add(current)
            pair = pins if step == ref else two_pins(ref, step)
            if not pair:
                return
            hits = [p for p in pair if page.node(p) == current]
            if len(hits) != 1:
                report(ref, "no_physical_path", "error", terminals=list(map(xy, pair)), **context)
                return
            if step == ref and rule["terminal"] != hits[0]["number"]:
                report(ref, "wrong_terminal", "error", terminal=hits[0]["number"], **context)
                return
            end=hits[0]
            start_pt,end_pt=xy(from_pin),xy(end)
            wire=page.route(start_pt,end_pt)
            if not wire:
                report(ref,"no_physical_path","error",terminals=[start_pt,end_pt],**context)
                return
            length,points=wire
            detour=length-distance(start_pt,end_pt)
            a,b=page.parts[origin][0],page.parts[step][0]
            gap=None
            if a.get("body") and b.get("body"):
                gap=envelope_gap(a["body"],b["body"])
            elif "modules" in policy:
                report(ref,"missing_bounds",**context)
                return
            if (length>bounds["maxRcWire"] or detour>bounds["maxRcDetour"]
                    or gap is not None and gap>bounds["maxRcGap"]):
                report(ref,"route_too_far","error",length=length,detour=detour,gap=gap,**context)
                return
            path.append(dict(start=[origin,from_pin["number"]],end=[step,end["number"]],
                             points=points,length=length,detour=detour,gap=gap))
            origin,from_pin=step,pair[1] if end is pair[0] else pair[0]
            current=page.node(from_pin)
        traces.append(dict(ref=ref,ic=ic,pin=number,terminal=end["number"],hops=path,
                           length=sum(h["length"] for h in path)))

    for ref in sorted(required):
        pins = two_pins(ref, ref)
        for pin in pins:
            at = xy(pin)
            node = page.root(at)
            if at not in page.links or not any(other!=ref and other_pt!=at
                    for other,other_pt in page.terminations[node]):
                report(ref, "floating", "error", pin=pin["number"], at=at)
        if ref not in mappings:
            report(ref, "missing_mapping")
        elif pins:
            trace(ref, pins, mappings[ref])
    return findings
