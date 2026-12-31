"""Read-only online device lookup. Cache geometry in a task-owned directory."""

import json
import re
from collections import defaultdict

from cli_snapshot import call, probe
from pin_native import require
from schematic import external_output
from schematic import load as read


def cache(path, obj):
    path = external_output(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Invalid cache file")
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if path.is_file():
        require(path.read_text(encoding="utf8") == text, "Cache changed. Use a new working directory")
    else:
        with path.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)


def cname(s):
    if not re.fullmatch(r"C[0-9]{1,13}", str(s)):
        raise ValueError("invalid LCSC code " + str(s)[:30])
    return str(s)


def usable(row):
    a = row.get("attributes") or {}
    return bool(row.get("symbol") and row.get("footprint") and row.get("uuid") and a.get("Supplier Part"))


def summary(row):
    a = row.get("attributes") or {}
    return {
        "id": a.get("Supplier Part"),
        "mpn": a.get("Manufacturer Part") or row.get("displayTitle"),
        "brand": a.get("Manufacturer"),
        "package": a.get("Supplier Footprint"),
        "value": a.get("Value"),
        "spec": row.get("description", "")[:200],
        "symbol": (row.get("symbol") or {}).get("displayTitle"),
        "footprint": (row.get("footprint") or {}).get("displayTitle"),
    }


class Inventory:
    def __init__(self, root, cli=None, session=None):
        self.cli = cli
        self.session = session
        self.root = external_output(root).resolve()
        self.cache = self.root / "library"
        self.parts = self.root / "parts"
        for f in (self.cache, self.parts):
            require(not f.is_symlink() and f.resolve().parent == self.root, "Use a dedicated workspace")
            f.mkdir(exist_ok=True)
        self.db = {}
        for f in self.cache.glob("C[0-9]*.json"):
            row = read(f)
            require(usable(row) and row["attributes"]["Supplier Part"] == f.stem, "Invalid library cache")
            self.db[cname(f.stem)] = row
        self.memo = {}
        if session is not None:
            require(
                probe(cli, session)["mode"] == "ONLINE", "An explicit online library session is required"
            )

    def run(self, code, **kwargs):
        require(self.cli and self.session, "Missing part in verified cache. Fetch it first")
        return call(
            self.cli,
            "invoke",
            "--session",
            self.session,
            "--timeout",
            "100000",
            "--args",
            json.dumps(kwargs, ensure_ascii=False),
            "--code-file",
            "-",
            code=code,
        )

    def search(self, queries, limit=5):
        if not (isinstance(queries, list) and 1 <= len(queries) <= 60 and 1 <= limit <= 24):
            raise ValueError("queries count 1..60, limit 1..24")
        if not all(isinstance(s, str) and 0 < len(s) <= 128 and "\n" not in s for s in queries):
            raise ValueError("invalid query")
        result = self.run(
            "return await eda.lib_Device.batchSearchDevices({uid:'lcsc',queries:__CLI__.args.queries});",
            queries=[dict(wd=q, limit=limit) for q in queries],
        )
        ans = []
        for group in result:
            ans.append(
                dict(
                    query=group["wd"], total=group["total"], results=[summary(d) for d in group["devices"]]
                )
            )
            for d in group["devices"]:
                if usable(d):
                    key = d["attributes"]["Supplier Part"]
                    if re.fullmatch(r"C[0-9]{1,13}", key):
                        if key not in self.db:
                            cache(self.cache / (key + ".json"), d)
                            self.db[key] = d
                        else:
                            old = self.db[key]
                            require(
                                all(old[k]["uuid"] == d[k]["uuid"] for k in ("symbol", "footprint"))
                                and old["uuid"] == d["uuid"],
                                "Device changed. Use a new working directory",
                            )
        return ans

    def source(self, key):
        if not re.fullmatch(r"[a-f0-9-]{12,64}", key, re.I):
            raise ValueError("non-library identifier")
        f = self.cache / key
        require(not f.is_symlink() and f.resolve().parent == self.cache, "Invalid cache path")
        return f

    def exact(self, ids):
        result = self.run(
            "return await eda.lib_Device.getByLcscIds(__CLI__.args.ids,undefined,true);", ids=ids
        )
        found = defaultdict(dict)
        for device in result or []:
            if not isinstance(device, dict):
                continue
            key = (device.get("otherProperty") or {}).get("Supplier Part")
            if key in ids and device.get("uuid") and device.get("symbol") and device.get("footprint"):
                found[key][device["uuid"]] = device
        chosen = {}
        for key, items in found.items():
            require(len(items) == 1, key + " matched multiple devices. Inspect candidates explicitly")
            chosen[key] = next(iter(items.values()))
        terms = list(dict.fromkeys(d["name"] for d in chosen.values() if d.get("name")))
        if terms:
            self.search(terms, 8)
        for key, d in chosen.items():
            if key in self.db:
                row = self.db[key]
                require(
                    row["uuid"] == d["uuid"]
                    and all(row[t]["uuid"] == d[t]["uuid"] for t in ("symbol", "footprint")),
                    key + " identity mismatch",
                )
                continue
            names = self.run(
                """
const {s,f}=__CLI__.args;
const sy=await eda.lib_Symbol.get(s);
const fp=await eda.lib_Footprint.get(f);
if(sy?.uuid!==s||fp?.uuid!==f)throw Error('Invalid symbol or footprint');
return {symbol:sy.name,footprint:fp.name};
""",
                s=d["symbol"]["uuid"],
                f=d["footprint"]["uuid"],
            )
            row = dict(
                uuid=d["uuid"],
                attributes=dict(d["otherProperty"], Description=d.get("description") or ""),
                description=d.get("description") or "",
                displayTitle=d["name"],
            )
            for k in ("symbol", "footprint"):
                require(names[k], "No " + k + " title")
                row[k] = dict(uuid=d[k]["uuid"], displayTitle=names[k])
            cache(self.cache / (key + ".json"), row)
            self.db[key] = row

    def fetch(self, cids):
        cids = list(dict.fromkeys(cname(s) for s in cids))
        missing = [s for s in cids if s not in self.db]
        if missing:
            self.exact(missing)
        needed = {}
        for cid in cids:
            d = self.db.get(cid)
            if not d:
                continue
            for t in ["symbol", "footprint", "device"]:
                k = d["uuid"] if t == "device" else d[t]["uuid"]
                if not self.source(k).is_file():
                    needed[k] = t
        jobs = [dict(uuid=k, kind=v) for k, v in needed.items()]
        for i in range(0, len(jobs), 15):
            res = self.run(
                """
const output=[],q=__CLI__.args.jobs;
async function worker(){
 while(q.length) {
 const {kind,uuid}=q.shift();
 try{
 const x=kind==='symbol'?await eda.lib_Symbol.getDocumentSource(uuid):kind==='footprint'?await eda.lib_Footprint.getDocumentSource(uuid):await eda.lib_Device.get(uuid);
 output.push({kind,uuid,x});}catch(e){output.push({kind,uuid,error:String(e)})}
 }}
await Promise.all(Array.from({length:4},worker));return output;
""",
                jobs=jobs[i : i + 15],
            )
            for item in res:
                k = item["uuid"]
                doc = item.get("x")
                if not doc:
                    continue
                if item["kind"] == "device":
                    require(doc["uuid"] == k, "Invalid device")
                else:
                    require("DOCHEAD" in doc[:100] and k in doc[:320], "Mismatched symbol or footprint")
                cache(self.source(k), doc)

    def doc(self, cid, kind):
        d = self.db[cid]
        k = d["uuid"] if kind == "device" else d[kind]["uuid"]
        if k not in self.memo:
            if kind == "device":
                val = read(self.source(k))
            else:
                content = self.source(k).read_text(encoding="utf8").strip().splitlines()
                val = [
                    tuple(map(json.loads, s.removesuffix("|").split("||", 1))) for s in content if s.strip()
                ]
            require((val if kind == "device" else val[0][1])["uuid"] == k, "Library document mismatch")
            self.memo[k] = val
        return self.memo[k]

    def geometry(self, cid):
        if cid not in self.db:
            raise ValueError(cid + " not found with symbol and footprint")
        try:
            row = self.db[cid]
            self.doc(cid, "device")
            sy = self.doc(cid, "symbol")
            fp = self.doc(cid, "footprint")
        except FileNotFoundError:
            raise ValueError(cid + ": source unavailable")
        fields = defaultdict(dict)
        for h, b in sy:
            if h["type"] == "ATTR":
                fields[b.get("parentId")][b.get("key")] = b.get("value")
        info = summary(row)
        info["parts"] = [{"part": h["id"], "bbox": b.get("BBOX")} for h, b in sy if h["type"] == "PART"]
        info["pins"] = []
        for h, b in sy:
            if h["type"] == "PIN":
                a = fields[h["id"]]
                info["pins"].append(
                    [
                        str(a.get("Pin Number", "")),
                        a.get("Pin Name"),
                        b["x"],
                        b["y"],
                        b["rotation"],
                        b["length"],
                        b.get("partId"),
                    ]
                )
        info["pads"] = [b.get("num", "") for h, b in fp if h["type"] == "PAD"]
        return info

    def lookup(self, ids):
        if not isinstance(ids, list) or not 1 <= len(ids) <= 60:
            raise ValueError("ids count 1..60")
        self.fetch(ids)
        rows = {}
        for cid in ids:
            try:
                g = self.geometry(cid)
                cache(self.parts / (cid + ".json"), g)
                single = len(g["parts"]) == 1
                rows[cid] = dict(g, pins=[p[:6] for p in g["pins"]] if single else g["pins"])
            except (ValueError, KeyError, IndexError) as e:
                rows[cid] = {"error": str(e)}
        return rows
