"""Offline check of a candidate or a fresh readback. Never writes to a project."""
import argparse
import re
from collections import Counter
import json
import sys
from pathlib import Path
import design_review
import geometry_review
import connectivity_review
import wire_text_review
import layout_review
import physical_review
import rc_review
from folder_sources import map_copies
from schematic import load


def counts(issues):
    n=Counter(row["severity"] for row in issues)
    return dict(errors=n["error"], review=n["review"], gaps=n["gap"])


def summary(geometry, issues):
    """Retain geometry dimensions but count evidence from every check."""
    groups={}
    for row in issues:
        groups.setdefault(row["check"], []).append(row)
    return dict(coverage={**geometry, **counts(issues)}, geometryCoverage=dict(geometry),
                byCheck={key:counts(rows) for key,rows in groups.items()},
                byCode=dict(Counter(i["code"] for i in issues)))


def compact(report):
    """One locator per distinct failure type. Preserve full counts and verdicts."""
    priorities={"error":0,"gap":1,"review":2}
    examples={}
    for row in report["findings"]:
        key=(row["check"],row["code"],row["severity"])
        if key in examples:
            examples[key]["count"]+=1
            continue
        loc={k:row[k] for k in ("ref","pin","at","wire","segment","coords","net","nets","terminals","field",
                                "clearance","required","component") if k in row}
        for field in ("text","first","second","item"):
            item=row.get(field)
            if isinstance(item,dict):
                loc[field]={k:item[k] for k in ("ref","content","box","id") if k in item}
        examples[key]=dict(check=key[0],code=key[1],severity=key[2],count=1,example=loc)
    result={k:report[k] for k in ("coverage","byCode","byCheck","readyForNativeReview","written",
                                 "bodySHA256","unchecked") if k in report}
    if "design" in report:
        result["design"]={k:report["design"][k] for k in ("status","issues") if k in report["design"]}
    result.update(schema="sch-preflight-summary/1", sourceSchema=report["schema"],
                  findingCount=len(report["findings"]),
                  groups=sorted(examples.values(),
                                key=lambda x:(priorities.get(x["severity"],3),-x["count"],x["code"])))
    return result


def page_checks(data, plan, traces):
    """Share only this snapshot's physical connectivity graph, never across captures."""
    geometry = geometry_review.review(data)
    try:
        page = rc_review.Page(data)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        # Let each checker report its own coverage gaps on incomplete input.
        page = None
    sections = {"geometry":geometry["findings"], "rc":rc_review.review(data,plan,traces,page=page),
                "connectivity":connectivity_review.review(data,plan,page=page),
                "physical":physical_review.review(data,plan,page=page),
                "layout":layout_review.review(data,plan)}
    if "boardReview" in plan:
        from board_review import review
        sections["board"] = [dict(row,severity="error") for row in review(plan)["findings"]]
    return geometry, sections


def inspect_page(data, plan, folder_page=None):
    traces=[]
    geometry, sections = page_checks(data,plan,traces)
    issues = [dict(i, check=section) for section, rows in sections.items() for i in rows]
    if not data.get("bodySHA256"):
        issues.append(dict(check="native", code="missing_snapshot_digest", severity="gap"))
    mapping = None
    if folder_page is not None:
        try:
            mapping = map_copies(data, plan, folder_page)
        except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            issues.append(dict(check="native", code="folder_source_mismatch",
                               severity="error", detail=str(exc)))
    target = plan.get("target") or {}
    for key in ("project","schematic","page"):
        if not target.get(key) and not target.get(key+"Name"):
            issues.append(dict(check="plan",code="missing_target",severity="gap",field=key))
        for field in (key,key+"Name"):
            if field in target and target[field] != data["target"].get(field):
                issues.append(dict(check="plan",code="target_mismatch",severity="error",
                                   field=field,expected=target[field],actual=data["target"].get(field)))
    if data.get("netGaps") != []:
        issues.append(dict(check="native",code="incomplete_netlist",severity="gap",
                           details=data.get("netGaps")))
    for p in data["components"]:
        if p["type"] != "part" or "parts" not in plan:
            continue
        ref = p["designator"]
        specified = plan["parts"].get(ref, {})
        pins = specified.get("pinMap", {})
        actual = p.get("native") or {}
        for field in ("mpn","device","symbol","footprint"):
            if mapping is not None and field in mapping["parts"].get(ref, {}):
                continue  # map_copies verified the source, type, local ID and parent device.
            if not actual.get(field) or actual[field] != specified.get(field):
                issues.append(dict(check="native",code="part_mismatch",severity="error",ref=ref,
                                   field=field,expected=specified.get(field),actual=actual.get(field)))
        native = actual.get("pins", [])
        nets = {}
        for row in native:
            nets.setdefault(row["number"], []).append(row.get("net"))
        if sorted(pins) != sorted(pin["number"] for pin in native):
            issues.append(dict(check="native",code="netlist_inventory",severity="gap",ref=ref))
        if sorted(pins) != sorted(pin["number"] for pin in p["pins"]):
            issues.append(dict(check="plan",code="pin_inventory",severity="error",ref=ref))
        for pin in p["pins"]:
            entry = pins.get(pin["number"])
            if not entry:
                continue
            nc = entry.get("nc",entry["net"]=="NC")
            if nc != pin["nc"]:
                issues.append(dict(check="plan",code="nc_mismatch",severity="error",ref=ref,
                                   pin=pin["number"]))
            for observed in nets.get(pin["number"], ()):
                if (nc and observed) or (not nc and observed != entry["net"]):
                    issues.append(dict(check="native", code="net_mismatch", severity="error",ref=ref,
                                       pin=pin["number"],expected=entry["net"],actual=observed))
    return dict(target=data["target"], bodySHA256=data.get("bodySHA256"),
                **summary(geometry["summary"], issues),
                findings=issues, folderEvidence=mapping,rcPaths=traces)


def local_rc(page):
    """Read-only evidence of real local runs. No target-IC inference without a plan."""
    # Index non-return terminals by connected wire island and reported net.
    by_node={}
    candidates=[]
    for ref,parts in page.parts.items():
        if len(parts)!=1:
            continue
        part=parts[0]
        rows=(part.get("native") or {}).get("pins") or []
        observed={}
        for row in rows:
            number=row.get("number")
            observed[number]=geometry_review.net(row) if number not in observed else None
        terminals=[]
        for pin in part["pins"]:
            name=observed.get(pin["number"])
            if not name or pin.get("nc") is not False or physical_review.is_return(name,set()):
                continue
            xy=rc_review.xy(pin)
            key=page.root(xy),name
            terminals.append((key,xy))
            if xy in page.links:
                by_node.setdefault(key,[]).append((ref,xy))
        if terminals and len(part["pins"])==2 and re.fullmatch(r"[RC][0-9]+",ref,re.I):
            candidates.append((ref,terminals))
    for ref,terminals in candidates:
        if not any(other!=ref and tip!=at for key,at in terminals
                   for other,tip in by_node.get(key,())):
            yield dict(code="rc_no_local_neighbor",severity="review",ref=ref,
                       at=terminals[0][1],nets=[key[1] for key,_ in terminals])


def observe(data):
    """Useful checks on an arbitrary existing page, without requiring a fictional plan."""
    geom = geometry_review.review(data)
    lettering = wire_text_review.review(data, check_pairs=True)
    edges = physical_review.nodes_for(data)
    try:
        page=rc_review.Page(data)
    except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
        page=None
    checks = {"geometry": geom["findings"], "wireText": lettering["findings"],
              "connectivity": connectivity_review.review(data, {}, page=page),
              "localRC": list(local_rc(page)) if page is not None else [],
              "physical": [*physical_review.leads(data,edges=edges), *physical_review.tail_contacts(data,edges=edges)]}
    issues = [dict(i, check=key) for key, rows in checks.items() for i in rows]
    if data.get("netGaps") != []:
        issues.append(dict(check="native", code="incomplete_netlist", severity="gap",
                           details=data.get("netGaps")))
    if not data.get("bodySHA256"):
        issues.append(dict(check="native", code="missing_snapshot_digest", severity="gap"))
    # Keep a representative of every code near the front of truncated tool views.
    first,rest={},[]
    for item in issues:
        key=item["severity"],item["check"],item["code"]
        if key in first:
            rest.append(item)
        else:
            first[key]=item
    priority={"error":0,"gap":1,"review":2}
    issues=sorted(first.values(),key=lambda x:priority.get(x["severity"],3))+rest
    return dict(schema="sch-observation/1", mode="read-only", target=data["target"],
                bodySHA256=data.get("bodySHA256"), **summary(geom["summary"], issues),
                readyForNativeReview=False, written=False, checksRun=list(checks),
                unchecked=["approved design and BOM", "expected pin map and port inventory",
                           "module membership and component layout", "RC endpoints against plan",
                           "cross-page scope", "native DRC", "reopen verification", "visual review"],
                nearest=lettering["nearest"],
                findings=issues)


def gate(snapshot, plan, approval=None, folder_page=None):
    evidence, parsed = design_review.review_loaded(plan, approval)
    if not isinstance(parsed, dict):
        raise ValueError("Invalid plan: " + ", ".join(evidence["issues"]))
    checks = inspect_page(load(snapshot), parsed, folder_page)
    ok = evidence["status"] == "approved" and not checks["findings"]
    return dict(schema="sch-preflight/1", design=evidence, readyForNativeReview=ok,
                written=False, **checks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot")
    p.add_argument("plan", nargs="?")
    p.add_argument("--observe", action="store_true", help="Partial read-only review without a plan")
    p.add_argument("--compact",action="store_true",help="Report grouped findings with one location per group")
    p.add_argument("--approval")
    p.add_argument("--folder-page", type=Path, help="Persisted eprj3 page with library source records")
    a = p.parse_args()
    if a.observe and (a.plan or a.approval or a.folder_page):
        p.error("--observe accepts only a snapshot")
    if not a.observe and not a.plan:
        p.error("Provide a plan or explicitly request --observe")
    try:
        report = observe(load(a.snapshot)) if a.observe else gate(a.snapshot, a.plan, a.approval, a.folder_page)
        if a.compact:
            print(json.dumps(compact(report), separators=(",",":"), ensure_ascii=False, allow_nan=False))
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, IndexError) as exc:
        p.error(str(exc))
    return int(bool(report["findings"]) if a.observe else not report["readyForNativeReview"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
