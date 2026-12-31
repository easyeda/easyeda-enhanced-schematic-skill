// Async function body for lceda-pro invoke. Read-only. No tab or project controls.
async function current() {
  const d = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  const p = await eda.dmt_Project.getCurrentProjectInfo();
  if (!p?.uuid || d?.documentType !== 1 || d.parentProjectUuid !== p.uuid || !d.tabId)
    throw Error("Focus a schematic page in the selected session");
  const ss = await eda.dmt_Schematic.getAllSchematicsInfo();
  const found = ss.flatMap(s => (s.page || []).filter(q => q.uuid === d.uuid).map(q => [s,q]));
  if (found.length !== 1) throw Error("Missing or ambiguous active page");
  const [[s,q]] = found;
  if (!s.uuid || !s.name || !q.name || ss.filter(t => t.name === s.name).length !== 1 ||
      s.page.filter(t => t.name === q.name).length !== 1)
    throw Error("Ambiguous Source identity");
  return {project:p.uuid, projectName:p.friendlyName || p.name, schematic:s.uuid,
          schematicName:s.name, page:d.uuid, pageName:q.name, tab:d.tabId, pages:s.page.length};
}
const target = await current();
const args = __CLI__.args;
if (!args?.expected) return target;
function bind(t) {
  for (const [k,v] of Object.entries(t))
    if (args.expected[k] !== v) throw Error("Target changed: " + k);
}
bind(target);
const wait = await eda.sch_Document.waitForAllDocsConsistent();
if (!wait?.ok) throw Error("Page is not consistent");
bind(await current());
const before = await eda.sys_FileManager.getDocumentSource();
if (!before) throw Error("Empty source");
const components = [];
const netGaps = [];
const address = {projectId:target.project, schematicName:target.schematicName, pageName:target.pageName};
// The electrical type belongs to the port symbol's own pin. A component's
// rotation, mirror state, display name or the connected IC pin cannot prove it.
async function readPort(row) {
  const sources = [];
  let ambiguous = false;
  function collect(pins, field, origin) {
    if (!Array.isArray(pins) || !pins.length) return;
    const p = pins[0];
    if (pins.length !== 1 || !p || p.x !== row.x || p.y !== row.y ||
        p.noConnected === true) {
      ambiguous = true;
      return;
    }
    const value = p[field];
    if (value != null && value !== "" && value !== "Undefined")
      sources.push({origin, value});
  }
  // The two read-only APIs may have different coverage for library symbols.
  try {
    collect(await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(row.id),
            "pinType", "componentPin");
  } catch { /* source geometry may still provide the type */ }
  try {
    const g = await eda.sch_SourcePin.getGeometry({...address, primitiveId:row.id});
    if (g?.ok === true) collect(g.value, "direction", "sourcePin");
  } catch { /* rely on a measured component pin if available */ }
  const values = new Set(sources.map(s => s.value));
  const direction = sources[0]?.value;
  row.direction = !ambiguous && values.size === 1 && ["IN","OUT","BI"].includes(direction)
                  ? direction : null;
  row.directionEvidence = {sources, ambiguous};
}
async function readComponent(c) {
  const gaps=[];
  const id = c.primitiveId;
  const row = {id, type:c.componentType, x:c.x, y:c.y, rotation:c.rotation, mirror:c.mirror,
               designator:c.designator ?? null, net:c.net ?? null, pins:[]};
  if (row.type === "netport") {
    await readPort(row);
  } else if (row.type === "part") {
    row.uniqueId = c.uniqueId;
    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
    const geo = await eda.sch_SourcePin.getGeometry({...address, primitiveId:id});
    if (geo?.ok !== true) throw Error("Pin geometry: " + id + " " + geo?.error?.message);
    if (!Array.isArray(pins) || !Array.isArray(geo.value)) throw Error("Missing pins " + id);
    const index = new Map(geo.value.map(g => [g.pinId,g]));
    if (index.size !== geo.value.length || index.size !== pins.length ||
        pins.some(pin => !index.has(pin.primitiveId)))
      gaps.push("Canvas/source pin inventory differs: " + id);
    for (const pin of pins) {
      const g = index.get(pin.primitiveId);
      if (g && (g.x !== pin.x || g.y !== pin.y || String(g.pinNumber) !== String(pin.pinNumber)))
        throw Error("Pin geometry changed " + pin.primitiveId);
      row.pins.push({id:pin.primitiveId, number:String(pin.pinNumber), x:pin.x, y:pin.y,
                     pinName:pin.pinName, nc:pin.noConnected ?? null, side:g?.side ?? "unknown"});
    }
    row.body = geo.value[0]?.bodyBBox ?? null;
  }
  return {row,gaps};
}
// Keep read-only workers busy even if one library symbol is slow. Preserve
// inventory order, stop dispatch on failure and drain before any export.
const readers=args.readers??1;
if (![1,2,4].includes(readers)) throw Error("Invalid read concurrency");
const inventory=await eda.sch_PrimitiveComponent.getAll(undefined, false);
if (!Array.isArray(inventory)) throw Error("Missing component inventory");
const records=new Array(inventory.length);
let next=0, failure=null;
async function readNext() {
  while (!failure && next < inventory.length) {
    const i=next++;
    try {
      records[i]=await readComponent(inventory[i]);
    } catch (error) {
      if (!failure || i<failure.index) failure={index:i,error};
      return;
    }
  }
}
if (readers===1) {
  await readNext();
} else {
  const jobs=Array.from({length:Math.min(inventory.length,readers)},readNext);
  for (const item of await Promise.allSettled(jobs))
    if (item.status==="rejected") throw item.reason;
}
if (failure) throw failure.error;
for (const record of records) {
  components.push(record.row);
  netGaps.push(...record.gaps);
}
let png, visual;
try {
  visual = await measurePage(target, components);
} catch (err) {
  visual = {items:[], gaps:[String(err)]};
}
if (args.png) {
  if (target.pages !== 1) throw Error("PNG capture requires a single-page schematic");
  const file = await eda.sch_ManufactureData.getPngFile("review", {width:2800});
  if (!file) throw Error("PNG export unavailable");
  png = await new Promise((resolve,reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(fr.result.split(",")[1]);
    fr.onerror = () => reject(fr.error);
    fr.readAsDataURL(file);
  });
}
// Keep only the current page's part identity and pin-to-net assignments.
try {
  const f=await eda.sch_ManufactureData.getNetlistFile("review","JLCEDA");
  if (!f) throw Error("Native netlist unavailable");
  const n=JSON.parse(await f.text());
  if (n.projectId!==target.project || !n.components) throw Error("Netlist binding mismatch");
  const ids = new Set();
  for (const c of components.filter(c=>c.type==="part")) {
    if (!c.uniqueId || ids.has(c.uniqueId) || !Object.hasOwn(n.components,c.uniqueId)) {
      netGaps.push("Missing or duplicate native part identity: " + c.id);
      continue;
    }
    ids.add(c.uniqueId);
    const entry=n.components[c.uniqueId], attrs=entry?.props;
    if (!entry?.pinInfoMap || !attrs || attrs.Designator!==c.designator ||
        attrs["Unique ID"]!==c.uniqueId) {
      netGaps.push(c.id);
      continue;
    }
    c.native={mpn:attrs["Manufacturer Part"],device:attrs.Device,symbol:attrs.Symbol,
      footprint:attrs.Footprint,pins:Object.values(entry.pinInfoMap).map(p=>({
        number:String(p.number),name:p.name,net:p.net
      }))};
  }
} catch(err) { netGaps.push(String(err)); }
const after = await eda.sys_FileManager.getDocumentSource();
bind(await current());
// The client regenerates DOCHEAD.client and updateTime even on consecutive reads.
if (!after || before.slice(before.indexOf("\n")) !== after.slice(after.indexOf("\n")))
  throw Error("Page geometry changed during capture");
return {target, source:before, lastHeader:after.split("\n",1)[0], components, png, visual, netGaps};
