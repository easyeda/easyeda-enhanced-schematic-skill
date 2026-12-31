"""Offline evidence and consent checks. Never generates consent or writes to EDA."""
import argparse
import hashlib
import json
import math
import operator
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from part_roles import is_passive, is_connector, is_rc, connector_exceptions
from rc_review import limits
from schematic import decode


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(v):
    return (isinstance(v, str) and v.strip() == v and bool(v)
            and v.casefold() not in {"?", "-", "tbd", "todo", "unknown", "待定", "待确认", "未定"})


def fields(obj, keys, where):
    for k in keys.split():
        require(text(obj.get(k)), f"{where}.{k} missing or undecided")


def strings(seq):
    return isinstance(seq, list) and all(map(text, seq)) and len(set(seq)) == len(seq)


def checked_bytes(base, name, expected):
    path = (base / name).resolve()
    require(not Path(name).is_absolute() and path.is_relative_to(base.resolve()),
            "Evidence must use a relative path inside its work directory")
    require(path.is_file(), f"Missing file: {path}")
    data = path.read_bytes()
    require(data and hashlib.sha256(data).hexdigest() == expected.lower(), f"Check SHA256: {path}")
    return data


def pages(base, key, doc, notes):
    fields(doc, "manufacturer revision file sha256", key)
    # Check legacy metadata only when provided. Evidence is always local.
    if "source" in doc:
        fields(doc, "source", key)
        link = urlsplit(doc["source"])
        require(link.scheme in ("http", "https") and link.hostname, f"{key}: invalid legacy field")
    data = checked_bytes(base, doc["file"], doc["sha256"])
    require(data.startswith(b"%PDF-") and b"%%EOF" in data[-2048:], f"{key}: expected PDF")
    try:
        import pymupdf
    except ImportError:
        notes.append(f"{key}: verify PDF page count manually, PyMuPDF unavailable")
        return None
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            require(not pdf.needs_pass and pdf.page_count > 0, f"{key}: unreadable PDF")
            return pdf.page_count
    except Exception as exc:
        raise ValueError(f"{key}: cannot read PDF: {exc}") from exc


def check_path(ref, rule, parts, owner, returns):
    """Reverse the ordered path from the approved IC pin to the chosen RC terminal."""
    ic, pin = rule["ic"], rule["pin"]
    anchor = parts[ic]["pinMap"][pin]

    def no_connect(contact):
        return contact.get("nc", False) is not False or any(
            re.fullmatch(r"(?:N\.?C\.?|NO[ _-]?CONNECT)(?:[_-][A-Z0-9_]+|\d+)?", s.upper())
            for s in (contact["name"], contact["net"]))

    def ground(s):
        return s in returns or re.fullmatch(r"(?:[A-Z]*GND|[A-Z]*VSS|0V)(?:[_-][A-Z0-9_]+|\d+)?", s)

    require(not no_connect(anchor) and not ground(anchor["name"].upper()),
            f"{ref}: {ic}:{pin} is a return or NC pin")
    current = anchor["net"].upper()
    seen = set()
    for member in [*reversed(rule.get("via", [])), ref]:
        pair = parts[member]["pinMap"]
        require(owner[member] == owner[ic] and len(pair) == 2,
                f"{ref}: {member} must be a two-terminal device in the module of {ic}")
        require(not any(map(no_connect, pair.values())), f"{ref}: {member} has an NC terminal")
        nets = {p["net"].upper(): k for k, p in pair.items()}
        require(len(nets) == 2 and len({p["pad"].upper() for p in pair.values()}) == 2,
                f"{ref}: {member} shorted terminals")
        require(not ground(current) and current not in seen, f"{ref}: return or loop via {current}")
        require(current in nets, f"{ref}: {member} does not reach {ic}:{pin} via {current}")
        if member == ref:
            require(nets[current] == rule["terminal"], f"{ref}: wrong terminal for {current}")
        seen.add(current)
        current, = nets.keys() - {current}
    require(current not in seen, f"{ref}: loop to {current}")


def validate_options(p, notes=None):
    """Reject inconsistent constraints before a plan is sent for confirmation."""
    parts = p["parts"]
    if "boardReview" in p:
        from board_review import require_consistent
        report = require_consistent(p)
        if notes is not None:
            notes.extend(report["notes"])
    require(p.get("layoutMode", "balanced") in ("fast", "balanced", "quality"), "Unknown layoutMode")
    require(p.get("frameStyle", "reference") in ("reference", "custom"), "Unknown frameStyle")
    require(p.get("labelPlacement", "auto") in ("auto", "ends"), "Unknown labelPlacement")
    font = p.get("netFontSize", "auto")
    require(font == "auto" or (type(font) is int and 9 <= font <= 18),
            "netFontSize must be auto or an integer from 9 to 18")
    for key in ("powerNets", "distributedPower", "externalNets", "fixedRefs"):
        require(strings(p.get(key, [])), f"Invalid {key}")
    require(set(p.get("fixedRefs", [])) <= parts.keys(), "Unknown fixedRefs member")
    power = set(p.get("powerNets", []))
    require(not power.intersection(p["returns"]), "powerNets and returns overlap")
    require(set(p.get("distributedPower", [])) <= power, "distributedPower requires powerNets")
    for k in ("maxLocalGap", "minPowerLead", "wireTextClearance", "ownPinClearance"):
        if k in p:
            n = p[k]
            require(type(n) in (int, float) and math.isfinite(n) and
                    (n >= .25 if k == "ownPinClearance" else n >= 0 if k == "wireTextClearance" else n > 0),
                    f"Invalid {k}")
    for k, bound in limits(p).items():
        require(p.get(k, bound) <= bound, f"{k} exceeds maximum {bound}")
    def pair(value):
        return isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)
    for key in ("positionHints", "labelHints", "localLinks"):
        options = p.get(key, {})
        require(isinstance(options, dict) and options.keys() <= parts.keys(), f"Unknown {key} member")
        for ref, option in options.items():
            if key == "positionHints":
                require(pair(option), "Invalid position hint for " + ref)
            elif key == "labelHints":
                require(isinstance(option, dict) and option and option.keys() <= {"Name","Designator"}
                        and all(pair(v) for v in option.values()), "Invalid label hint for " + ref)
            else:
                require(isinstance(option, dict) and set(option) == {"pin","to","toPin"}
                        and all(map(text, option.values())), "Invalid local link for " + ref)
                peer = option["to"]
                left = parts[ref]["pinMap"].get(option["pin"])
                right = parts.get(peer, {}).get("pinMap", {}).get(option["toPin"])
                require(ref != peer and left and right and left["net"] == right["net"]
                        and not left.get("nc") and not right.get("nc")
                        and left["net"] not in set(p["returns"]) | {"NC"}
                        and any({ref,peer} <= set(m["members"]) for m in p["modules"]),
                        "Invalid local link endpoints for " + ref)
    ports = p.get("netPorts", {})
    require(isinstance(ports, dict), "netPorts must be an object")
    for label, direction in ports.items():
        ref, _, number = label.partition(":")
        pin = parts.get(ref, {}).get("pinMap", {}).get(number, {})
        require(direction in ("IN", "OUT") and pin and not pin.get("nc")
                and pin["net"] not in power | set(p["returns"]) | {"NC"},
                f"Invalid signal port {label}")
    if "execution" in p:
        execution = p["execution"]
        fields(execution, "copyPath", "execution")
        target = Path(execution["copyPath"])
        require(target.is_absolute() and target.suffix.lower() == ".eprj3",
                "execution.copyPath must be an absolute .eprj3 path")
        scopes = execution["scopes"]
        require(strings(scopes) and "draw-copy" in scopes and set(scopes) <= {"draw-copy", "save-copy"},
                "Use draw-copy and optionally save-copy")


def validate(p, base, notes):
    fields(p, "version", "plan")
    target = p["target"]
    require(isinstance(target, dict), "Missing drawing target")
    keys = "project schematic page" if {"project", "schematic", "page"}.intersection(target) else \
           "projectName schematicName pageName"
    fields(target, keys, "target")
    if any(k in target for k in ("projectName", "schematicName", "pageName")):
        fields(target, "projectName schematicName pageName", "target")
    require(p["openIssues"] == [], "Resolve all openIssues first")
    reqs, docs, parts = p["requirements"], p["datasheets"], p["parts"]
    for name, obj in (("requirements", reqs), ("datasheets", docs), ("parts", parts)):
        require(isinstance(obj, dict) and obj and all(map(text, obj)), f"Invalid {name}")
    require(all(map(text, reqs.values())), "Incomplete requirement boundary")
    page_counts = {k: pages(base, k, d, notes) for k, d in docs.items()}
    for ref, part in parts.items():
        fields(part, "manufacturer mpn libraryUuid device symbol footprint package reason", ref)
        pins = part["pinMap"]
        require(isinstance(pins, dict) and pins and all(map(text, pins)), f"{ref}: pin map required")
        for num, pin in pins.items():
            fields(pin, "name pad net", f"{ref}:{num}")
            require(type(pin.get("nc", False)) is bool and
                    not (pin["net"] == "NC" and pin.get("nc") is False),
                    f"{ref}:{num} inconsistent NC")
        facts = part["evidence"]
        require(isinstance(facts, list) and facts, f"{ref}: missing datasheet evidence")
        for e in facts:
            fields(e, "doc section fact", ref)
            doc, page = e["doc"], e["page"]
            require(docs[doc]["manufacturer"] == part["manufacturer"], f"{ref}: manufacturer mismatch")
            require(type(page) is int and page > 0 and
                    (page_counts[doc] is None or page <= page_counts[doc]), f"{ref}: bad PDF page {page}")
    members, owner = [], {}
    require(isinstance(p["modules"], list), "modules must be an array")
    for index, m in enumerate(p["modules"]):
        fields(m, "title", "module")
        require(strings(m["members"]) and m["members"], "Missing module members")
        members.extend(m["members"])
        owner.update(dict.fromkeys(m["members"], index))
    require(strings([m["title"] for m in p["modules"]]), "Duplicate module title")
    require(strings(members) and set(members) == set(parts), "Module membership must cover parts once")
    ics, rc, exclude = p["ics"], p["rc"], p.get("excludePins", [])
    require(strings(ics) and set(ics) <= parts.keys() and strings(p["returns"]) and strings(exclude),
            "Check ics, returns and excludePins")
    require(isinstance(rc, dict), "rc must be an object")
    require({ref for ref in parts if is_passive(ref, p)} <= rc.keys(), "Missing RC mapping")
    exceptions = set(connector_exceptions(p))
    for ref, part in parts.items():
        if part.get("role") == "connector":
            require(ref not in rc and (not is_rc(ref) or ref in exceptions), f"{ref}: conflicting role")
    require(not any(is_connector(ref, p) or is_passive(ref, p) for ref in ics),
            "An IC cannot also be a connector or resistor/capacitor")
    validate_options(p, notes)
    returns = {n.upper() for n in p["returns"]}
    for label in exclude:
        ic, _, num = label.partition(":")
        require(ic in ics and num in parts[ic]["pinMap"], f"Invalid exclusion: {label}")
    for ref, rule in rc.items():
        ic, pin, via = rule["ic"], rule["pin"], rule.get("via", [])
        require(ref in parts and ref not in ics and ic in ics and pin in parts[ic]["pinMap"]
                and f"{ic}:{pin}" not in exclude and strings(via) and set(via) <= parts.keys()
                and ref not in via and not set(via).intersection(ics)
                and set(rule) <= {"ic", "pin", "terminal", "via"}
                and text(rule.get("terminal")) and rule["terminal"] in parts[ref]["pinMap"],
                f"{ref}: invalid RC assignment")
        check_path(ref, rule, parts, owner, returns)

    ops = {"<=": operator.le, "<": operator.lt, ">=": operator.ge, ">": operator.gt, "==": operator.eq}
    covered, evaluated = set(), set()
    require(isinstance(p["checks"], list), "checks must be an array")
    for i, c in enumerate(p["checks"]):
        fields(c, "requirement method op unit", f"checks[{i}]")
        refs, req, op = c["parts"], c["requirement"], c["op"]
        require(req in reqs and strings(refs) and refs and set(refs) <= parts.keys(),
                f"checks[{i}]: invalid requirement or parts")
        a, b = c["actual"], c["limit"]
        require(op in ops and all(type(n) in (int, float) and math.isfinite(n) for n in (a, b))
                and ops[op](a, b), f"checks[{i}]: {a} {op} {b} {c['unit']} failed")
        covered.add(req)
        evaluated.update(refs)
    require(covered == reqs.keys(), f"Unchecked requirements: {sorted(reqs.keys() - covered)}")
    require(evaluated == parts.keys(), f"Unevaluated parts: {sorted(parts.keys() - evaluated)}")
    require(isinstance(p["risks"], list) and p["risks"], "Record risks and mitigation")
    for risk in p["risks"]:
        fields(risk, "risk mitigation", "risks")


def confirm(path, version, digest, execution=None):
    a = decode(path.read_bytes())
    fields(a, "record sha256", "approval")
    rec = decode(checked_bytes(path.parent, a["record"], a["sha256"]))
    for proof in (a, rec["proposal"]):
        require(proof["version"] == version and proof["digest"] == digest,
                "Confirmation does not match the reviewed version and digest")
    reply = rec["reply"]
    fields(reply, "id text", "reply")
    require(reply["role"] == "user" and a.get("decision") == "approved"
            and a["userText"] == reply["text"], "Verify user identity, original wording and decision")
    # A signed-off design does not itself grant permission to write. A
    # person must still verify the original exchange and its destination.
    requested = (execution or {}).get("scopes", [])
    granted = a.get("scopes", [])
    require(strings(granted) and set(granted) <= set(requested), "Approval exceeds reviewed scope")
    reply_text = reply["text"].strip()
    # Ignore only complete clauses that simply restate mandatory restrictions.
    # In particular a prohibition on saving cannot authorize a save.
    if "save-copy" not in granted:
        reply_text = re.sub(
            r"(?:^|[，,。；;\s])(?:但)?(?:先|暂时)?(?:不要|不许|不|别|禁止|不得|无需|勿)(?:保存|落盘|存盘)(?:副本)?"
            r"(?=$|[，,。；;！!\s])|(?:^|[,.;\s])(?:do not|don['’]t|no|without) sav(?:e|ing)\b",
            " ", reply_text, flags=re.I)
    reply_text = re.sub(
        r"(?:^|[，,。；;\s])(?:但)?(?:不要|别|不|禁止|不得|勿)(?:修改|改|动|碰)(?:原图|原工程|源文件)"
        r"(?=$|[，,。；;！!\s])", " ", reply_text)
    require(not re.search(
        r"[?？]|是否|能否|可否|能不能|行不行|可以不可以|吗|么[。！\s]*$|"
        r"(?:不|未|没|没有|尚未|并未|别|勿)(?:再|曾|明确|直接|继续|开始|允许|表示|要|用|去)*"
        r"(?:同意|批准|确认|允许|要|试绘|试画|画|绘|落图|写入|能|行|可以|通过|执行|动|改|授权)|"
        r"只(?:读|看|审|查|评|预览|做评审)|仅(?:查看|审|看|评|预览)|拒绝|取消|前提是|"
        r"如果|除非|暂缓|暂停|先别|等一下|暂不|先不|禁止|不得|不准|不许|不授权|"
        r"等我|等(?:待)?(?:审批|批准|通知|确定|确认)|另行|另说|稍后|再说|以后再|暂时不|"
        r"待我|待确认|仅同意|只同意|还没|尚未|尚不|再决定|再通知|缓一缓|考虑一下|"
        r"\b(?:no|not|never|disagree|reject\w*|decline\w*|stop|cancel\w*|don['’]t|if|unless|"
        r"later|wait|pending|hold|before approval|read[- ]only|review only|only review)\b",
        reply_text, re.I), "Check refusal, question, conditions or read-only scope in user reply")
    require(re.search(
        r"同意|批准|授权|确认(?:该|这个|此|上述|以上|当前)?(?:方案|版本|绘图|绘制|执行)|"
        r"(?:按|照|依)(?:这个|这|此|该|上面|上述|已确认的)?(?:方案|版本|版)?(?:开始)?(?:执行|实施|画|绘|做)|"
        r"(?:可以|开始|请|继续)(?:开始|继续)?(?:画|绘|试绘|执行|实施)|"
        r"\b(?:approved?|i agree|go ahead|proceed|please draw|yes)\b", reply_text, re.I),
        "No explicit assent to the proposed drawing")
    if granted:
        require("draw-copy" in granted, "Saving requires permission to draw the copy")
        require(rec["proposal"].get("scopes") == requested, "Check the presented action list")
        require(re.search(r"试绘|画图|绘图|绘制|画副本|开始画|可以画|请画|按.{0,8}画|"
                          r"\b(?:draw(?:ing)?|render)\b", reply_text, re.I),
                "No explicit permission to draw a copy")
        if "save-copy" in granted:
            require(re.search(r"保存|存盘|落盘|\bsave\b", reply_text, re.I)
                    and not re.search(r"不.{0,6}(?:存|落盘)|别.{0,6}存|无需|不用|不能|不要|"
                                      r"不必|免存|勿|只画|仅画|先画|再决定|先看|另存为原图|"
                                      r"without|avoid|do not|only draw", reply_text, re.I),
                    "Check separate permission to save the copy")
    return granted


def review_loaded(path, approval=None):
    """Read exactly once. A parsed but blocked plan can be inspected, never executed."""
    p = None
    result = dict(schema="sch-design-review/2", status="blocked", digest=None, issues=[], notes=[],
                  scopes=[], copyPath=None)
    try:
        path = Path(path)
        p = decode(path.read_bytes())
        validate(p, path.parent, result["notes"])
        data = json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        result["digest"] = hashlib.sha256(data.encode("utf8")).hexdigest()
        result["version"] = p["version"]
        if approval is None:
            result["status"] = "awaiting_confirmation"
        else:
            result["scopes"] = confirm(Path(approval), p["version"], result["digest"], p.get("execution"))
            if result["scopes"]:
                result["copyPath"] = p["execution"]["copyPath"]
            else:
                result["notes"].append("Plan assent only. No drawing or save permission.")
            result["status"] = "approved"
    except (OSError, AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        result["issues"].append(str(exc))
    return result, p


def review(path, approval=None):
    return review_loaded(path, approval)[0]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan")
    parser.add_argument("--approval")
    args = parser.parse_args()
    report = review(args.plan, args.approval)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit({"approved": 0, "awaiting_confirmation": 1, "blocked": 2}[report["status"]])
