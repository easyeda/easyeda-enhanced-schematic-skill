"""Cross-check the explicit boardReview declarations against the local pin map.

python -B scripts/board_review.py plan.json
No editor, device database, inferred pin functions, wiring or approval.
"""
import argparse
from collections import Counter
import json
import re
import sys

from physical_review import is_return
from schematic import load


FIELDS = {
    "i2c": ({"scl","sda","address7"},{"reservedReason"}),
    "differentialPairs": ({"positive","negative","endpoints"},set()),
    "pinMux": ({"pin","net","function","domain","supply","rail"},{"checkId","source"}),
}


def _text(v):
    return (isinstance(v,str) and v and v.isprintable() and v==v.strip()
            and v.casefold() not in ("?","-","tbd","todo","待定","待确认","unknown"))


def _require(condition, code, message):
    if not condition:
        raise ValueError(code+" "+message)


def _check(plan, report):
    config=plan.get("boardReview")
    _require(isinstance(config,dict) and config and set(config)<=FIELDS.keys(),
             "board_schema","Use i2c, differentialPairs or pinMux arrays")
    parts=plan["parts"]
    power=set(plan.get("powerNets",[]))
    returns={s.upper() for s in plan.get("returns",[])}
    devices={}
    used_pairs=set()
    used_pads={}
    domains={}
    roles={}

    def contact(label, *, supply=False):
        _require(_text(label) and label.count(":")==1,"pin_reference","Expected REF:pin")
        ref,n=label.split(":")
        part=parts.get(ref,{})
        p=part.get("pinMap",{}).get(n)
        _require(ref and n and isinstance(p,dict),"unknown_pin",label)
        net=p.get("net")
        _require(_text(net) and p.get("nc",False) is False and net.upper()!="NC"
                 and not is_return(net,returns),"inactive_pin",label)
        _require((net in power)==supply,"power_class",label+" "+net)
        return ref,n,net

    def role(net,name):
        _require(roles.setdefault(net,name)==name,"signal_role_conflict",net)

    def bus(row):
        first,_,scl=contact(row["scl"])
        second,_,sda=contact(row["sda"])
        _require(first==second and scl!=sda,"i2c_pins","Use two distinct nets on one target")
        role(scl,"SCL")
        role(sda,"SDA")
        raw=row["address7"]
        if isinstance(raw,str) and re.fullmatch(r"0[xX][a-fA-F0-9]{1,2}",raw):
            raw=int(raw,16)
        _require(type(raw) is int and 0<=raw<128,"i2c_address7","Use 7 bits without the R/W bit")
        key=scl,sda,raw
        msg=f"{scl}/{sda} 0x{raw:02X} {first}"
        _require(key not in devices,"i2c_address_conflict",msg+" "+devices.get(key,""))
        if raw<8 or raw>=120:
            _require(_text(row.get("reservedReason")),"i2c_reserved",msg+" requires manual justification")
            report["notes"].append("Review reserved address use for "+msg)
        devices[key]=first

    def differential(row):
        pos,neg,contacts=row["positive"],row["negative"],row["endpoints"]
        _require(_text(pos) and _text(neg) and pos!=neg,"pair_names","Use distinct P and N nets")
        _require(not used_pairs.intersection((pos,neg)),"pair_reuse",pos+" "+neg)
        _require(isinstance(contacts,list) and len(contacts)>=2,
                 "pair_endpoints","Declare both ends of one continuous segment")
        pins=set()
        for pair in contacts:
            _require(isinstance(pair,list) and len(pair)==2,"pair_endpoint","Expected [P pin, N pin]")
            for label,want in zip(pair,(pos,neg)):
                _,_,net=contact(label)
                _require(net==want,"pair_polarity",f"{label} expected {want}, got {net}")
                _require(label not in pins,"pair_duplicate_pin",label)
                pins.add(label)
        role(pos,"P")
        role(neg,"N")
        used_pairs.update((pos,neg))

    def mux(row):
        _require(("checkId" in row) != ("source" in row) and all(_text(v) for v in row.values()),
                 "mux_fields","Use a pin selection and one local check ID")
        if "checkId" in row:
            _require(re.fullmatch(r"[\w.-]{1,96}",row["checkId"]),"mux_fields","Invalid check ID")
        ref,num,net=contact(row["pin"])
        owner,_,rail=contact(row["supply"],supply=True)
        _require(ref==owner and rail==row["rail"] and net==row["net"],
                 "mux_assignment",f'{row["pin"]} {net} / {row["supply"]} {rail}')
        pad=parts[ref]["pinMap"][num].get("pad")
        _require(_text(pad),"mux_pad",row["pin"])
        key=ref,pad
        _require(key not in used_pads,"mux_pad_conflict",row["pin"]+" "+used_pads.get(key,""))
        domain=ref,row["domain"]
        _require(domains.setdefault(domain,rail)==rail,"domain_conflict",ref+" "+row["domain"])
        used_pads[key]=row["pin"]

    for key,check in (("i2c",bus),("differentialPairs",differential),("pinMux",mux)):
        if key not in config:
            continue
        rows=config[key]
        _require(isinstance(rows,list) and rows,"empty_section",key)
        required,optional=FIELDS[key]
        report["declared"][key]=len(rows)
        for idx,row in enumerate(rows):
            try:
                _require(isinstance(row,dict) and required<=row.keys()<=required|optional,
                         "invalid_row","Expected "+", ".join(sorted(required)))
                check(row)
            except ValueError as exc:
                code,_,msg=str(exc).partition(" ")
                report["findings"].append(dict(code=code,section=key,index=idx,detail=msg))


def review(plan):
    result=dict(schema="sch-board-review/1",status="undeclared",declared={},findings=[],notes=[],
                written=False,approvedForProduction=False)
    if isinstance(plan,dict) and "boardReview" not in plan:
        return result
    try:
        _check(plan,result)
    except (TypeError,KeyError,AttributeError,ValueError,IndexError) as exc:
        fault=str(exc) if isinstance(exc,ValueError) else "board_input "+str(exc)
        code,_,detail=fault.partition(" ")
        result["findings"].append(dict(code=code,detail=detail))
    result["status"]="conflict" if result["findings"] else "declared_consistent"
    result["byCode"]=dict(Counter(f["code"] for f in result["findings"]))
    return result


def require_consistent(plan):
    report=review(plan)
    if report["findings"]:
        first=report["findings"][0]
        raise ValueError(first["code"]+" "+first["detail"])
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("plan")
    args=p.parse_args()
    try:
        data=review(load(args.plan))
    except (OSError,ValueError) as exc:
        p.error(str(exc))
    print(json.dumps(data,indent=2,ensure_ascii=False))
    return {"declared_consistent":0,"conflict":1,"undeclared":2}[data["status"]]


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
