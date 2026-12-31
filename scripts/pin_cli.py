"""Build independent single-page drafts and inspect fresh offline copies."""

import argparse
import base64
import json
import shutil
import sys
from pathlib import Path

from cli_snapshot import call, probe, read
from pin_library import Inventory
from pin_native import Sheet, out, require
from pin_sheet import build
from pin_verify import verify
from preflight import observe
from schematic import external_output, load, normalize

OPEN_PAGE = """
const {pid}=__CLI__.args;
const project=await eda.dmt_Project.getCurrentProjectInfo();
if(!project||!await eda.dmt_Project.waitForReady(project.uuid,16000))throw Error('Project not ready');
const info=await eda.dmt_Schematic.getAllSchematicsInfo();
if(info.length!==1||info[0].page.length!==1||info[0].page[0].uuid!==pid)throw Error('Unexpected project');
const ec=eda.dmt_EditorControl;
const tab=await ec.openDocument(pid);
if(!tab||!await ec.activateDocument(tab)||!await ec.waitForDocumentReady(tab,15000))
    throw Error('Cannot activate the new page');
const barrier=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:16000});
const page=await eda.dmt_SelectControl.getCurrentDocumentInfo();
return !!barrier.ok&&page?.uuid===pid&&page?.tabId===tab;
"""


READ_PAGE = """
const {pid}=__CLI__.args;
const check=async()=>{const doc=await eda.dmt_SelectControl.getCurrentDocumentInfo();
 if(doc?.uuid!==pid)throw Error('Page changed');};
await check();
const ready=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:16000});
if(!ready.ok)throw Error('Document pending');
const drc=await eda.sch_Drc.check(true,false,true);
const net=await eda.sch_ManufactureData.getNetlistFile('Design','JLCEDA');
const b=await eda.sch_ManufactureData.getBomFile('Design','csv');
if(!net||!b||!Array.isArray(drc))throw Error('Missing DRC, BOM or netlist');
let bytes='';
const buf=new Uint8Array(await b.arrayBuffer());
for(let i=0;i<buf.length;i+=8192)bytes+=String.fromCharCode(...buf.subarray(i,i+8192));
await check();
return {drc,net:await net.text(),bom:btoa(bytes)};
"""


def own(exe, sid, path):
    rows = call(exe, "session", "list")
    occupants = [r for r in rows if r.get("path") and Path(r["path"]).resolve() == path]
    require(len(occupants) == 1, "Offline copy has no unique owner")
    r = occupants[0]
    require(
        r["sessionId"] == sid
        and r["headless"] is True
        and r["mode"] == "OFFLINE"
        and r["origin"] == "cli"
        and r["status"] == "alive",
        "Unexpected session",
    )


def binary(p, text, magic=None):
    data = base64.b64decode(text, validate=True)
    require(data and (not magic or data.startswith(magic)), "Missing or invalid export")
    with external_output(p).open("xb") as f:
        f.write(data)


def inspect_copy(exe, project, destination, pid):
    destination = external_output(destination)
    path = (destination / "review" / project.name / (project.name + ".eprj3")).resolve()
    require(path.is_relative_to(destination.resolve()), "Review path escaped output")
    shutil.copytree(project, path.parent)
    opened = call(exe, "open", "--path", str(path), "--headless", "true", "--mode", "offline")
    sid = opened["sessionId"]
    require(
        opened["headless"] and opened["mode"] == "OFFLINE" and Path(opened["path"]).resolve() == path,
        "Unexpected project session",
    )
    try:
        own(exe, sid, path)
        require(probe(exe, sid)["mode"] == "OFFLINE", "Offline review required")

        def run(js):
            return call(
                exe,
                "invoke",
                "--session",
                sid,
                "--timeout",
                "75000",
                "--args",
                json.dumps(dict(pid=pid)),
                "--code-file",
                "-",
                code=js,
            )

        for attempt in range(6):
            try:
                require(run(OPEN_PAGE) is True, "Active document is not the expected new page")
                break
            except RuntimeError as err:
                if attempt == 5 or "Project not ready" not in str(err):
                    raise
                own(exe, sid, path)
        target = read(exe, sid)
        require(target["page"] == pid and target["pages"] == 1, "Native page identity changed")
        result = run(READ_PAGE)
        capture = read(exe, sid, target, png=True, readers=4)
        page = normalize(capture, target)
        binary(destination / "native.png", capture["png"], b"\x89PNG\r\n\x1a\n")
        binary(destination / "bom.csv", result["bom"])
        out(destination / "drc.json", result["drc"])
        out(destination / "net.json", result["net"])
        out(destination / "snapshot.json", page)
        out(destination / "observation.json", observe(page))
    finally:
        own(exe, sid, path)
        call(exe, "session", "close", "--session", sid)


def render(cli, work, job, destination, project_name="Schematic"):
    destination = external_output(destination)
    require(destination.parent.is_dir() and not destination.exists(), "Choose a fresh output directory")
    health = call(cli, "doctor")
    require(health.get("connected") and health.get("versionMatch"), "Check client compatibility")
    inv = Inventory(work)
    destination.mkdir()
    drawing = destination / "sheet.json"
    summary = build(job, drawing, inv.parts)
    doc = load(drawing)
    for cid in {p[1] for p in doc["parts"]}:
        require(inv.geometry(cid) == load(inv.parts / (cid + ".json")), "Changed cached geometry " + cid)
    sheet = Sheet(inv, destination, project_name, edit_version=health["bridgeVersion"])
    project = sheet.build(doc)
    for name in ("Main.ecfg", "P1.esch2"):
        path = project / "sch" / "Main" / name
        fmt = call(cli, "format", "validate", "--file", str(path.resolve()), "--max-problems", "24")
        require(fmt.get("ok") is True, "Native format rejected " + name + " " + str(fmt["summary"]))
    inspect_copy(cli, project, destination, sheet.id)
    check = verify(summary["intent"], destination, True)
    out(destination / "verification.json", check)
    return dict(
        project=str(project / (project.name + ".eprj3")),
        png=str(destination / "native.png"),
        **{k: v for k, v in check.items() if k != "proofs"},
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--work", type=Path, required=True)
    sub = p.add_subparsers(dest="action", required=True)
    for name in ("search", "get"):
        q = sub.add_parser(name)
        q.add_argument("--session", required=True)
        q.add_argument("terms", nargs="+")
        if name == "search":
            q.add_argument("--limit", type=int, default=4)
    q = sub.add_parser("render")
    q.add_argument("job", type=Path)
    q.add_argument("output", type=Path)
    q.add_argument("--name", default="Schematic")
    args = p.parse_args()
    if not args.cli.is_absolute() or not args.cli.is_file():
        p.error("Use the absolute desktop CLI path")
    if not args.work.is_dir():
        p.error("Use an existing independent workspace")
    if args.action == "render":
        result = render(args.cli, args.work, args.job, args.output, args.name)
    else:
        inv = Inventory(args.work, args.cli, args.session)
        result = inv.search(args.terms, args.limit) if args.action == "search" else inv.lookup(args.terms)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    if args.action == "render" and not result["clean"]:
        return 1
    if args.action == "get" and any("error" in row for row in result.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    raise SystemExit(main())
