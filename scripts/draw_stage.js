// The Python runner binds input to a newly measured, headless project copy.
// No GUI interaction, save, delete, page switching, or edit of an existing net.
const stage=input.draft, tc=input.target;
const C=eda.sch_PrimitiveComponent,W=eda.sch_PrimitiveWire,A=eda.sch_PrimitiveAttribute;
let changed=0, attempted=false, step="guard";
const hold=reason=>({state:"hold",changed,reason,copyTouched:changed>0?true:attempted?"unknown":false});
async function modify(name, action) {
  step=name;
  attempted=true;
  const result=await action();
  if(result===false || result===null) return false;
  changed++;
  return true;
}
try {
async function guard() {
  const doc=await eda.dmt_SelectControl.getCurrentDocumentInfo();
  return doc?.documentType===1 && doc?.uuid===tc.page &&
    doc.parentProjectUuid===tc.project && doc.tabId===tc.tab;
}
async function stable() {
  return (await eda.sch_Document.waitForAllDocsConsistent())?.ok===true && await guard() &&
    (await eda.dmt_Project.getCurrentProjectInfo())?.uuid===tc.project;
}
const body=s=>s?.slice(s.indexOf("\n"));
if (stage.status!=="planned" || stage.scope!=="isolated-unwired-copy-only" ||
    !["place","wire"].includes(stage.phase) || !await stable()) return hold("unbound");
const components=await C.getAll(undefined,false);
const byId=new Map(components.map(c=>[c.primitiveId,c]));
const parts=components.filter(c=>c.componentType==="part");
const refs=new Set(parts.map(c=>c.designator));
const isRC=r=>/^(?:[RC][NAP]?|RES|CAP)[_-]?\d+(?:[._-]\d+)?(?:[._-]?[A-Z]\d*)?$/i.test(String(r).trim());
const declared=Object.keys(input.rc??{});
const connectors=new Set(input.connectors??[]);
if([...connectors].some(r=>!/^CN[_-]?\d+[A-Z]?$/i.test(r) || !refs.has(r) || declared.includes(r)))
  return hold("connector-inventory");
const paths=stage.rcPaths;
// A single failed attachment withholds the entire batch, even on visual trials.
if (!parts.length || refs.size!==parts.length || !Array.isArray(paths) ||
    paths.length!==declared.length || !Array.isArray(input.ics) || !Array.isArray(input.returns) ||
    parts.some(c=>!c.designator || (isRC(c.designator) && !connectors.has(c.designator) && !declared.includes(c.designator))) ||
    declared.some(ref=>!refs.has(ref) || paths.filter(p=>p.ref===ref).length!==1))
  return hold("rc-inventory");
if (components.some(c=>!["part","sheet"].includes(c.componentType)) ||
    (await W.getAll()).length!==0 || !await guard() ||
    body(await eda.sys_FileManager.getDocumentSource())!==input.body) return hold("changed");
if (stage.phase==="place") {
  if (stage.markers.length || stage.wires.length) return hold("order");
  // Resolve all identities before the first edit. A move is always followed
  // by a new capture, including a fresh measurement of attached text.
  const attrs=[];
  for (const m of stage.moves) {
    const part=byId.get(m.id);
    if (!part || part.designator!==m.ref || part.x!==m.start[0] || part.y!==m.start[1])
      return hold("placement");
  }
  if (!stage.moves.length) for (const a of stage.attributes) {
    if (byId.get(a.owner)?.designator!==a.ref) return hold("attribute-owner");
    const matches=(await A.getAll(a.owner)).filter(x=>x.getState_PrimitiveId()===a.id &&
      ["Designator","Name"].includes(x.getState_Key()));
    if (matches.length!==1) return hold("attribute");
    const [x,y]=[matches[0].getState_X(),matches[0].getState_Y()];
    if (![x,y,a.dx,a.dy].every(Number.isFinite)) return hold("text-bounds");
    attrs.push([a.id,{x:x+a.dx,y:y+a.dy}]);
  }
  for (const m of stage.moves) {
    if (!await guard()) return hold("binding");
    if(!await modify("move",()=>C.modify(m.id,{x:m.end[0],y:m.end[1]}))) return hold("move");
  }
  for (const [id,values] of attrs) {
    if (!await guard()) return hold("binding");
    if(!await modify("move-attribute",()=>A.modify(id,values))) return hold("move-attribute");
  }
  if (!await stable()) return hold("sync");
  return {state:"remeasure",changed};
}
if (stage.moves.length || stage.attributes.length || !stage.wires.length)
  return hold("order");
const expected=[],tips=new Map(),anchors=new Set(),turns=new Map(),runs=[];
const key=(x,y)=>x+","+y;
const lineKey=(x,y,u,v)=>[key(x,y),key(u,v)].sort().join("/");
const pinAt=new Map();
async function pinMap(){
  const result=new Map();
  for (const c of parts) {
    const pins=new Map();
    for (const p of await C.getAllPinsByPrimitiveId(c.primitiveId)) {
      const n=String(p.pinNumber);
      if (p.pinNumber==null || pins.has(n) || ![p.x,p.y].every(Number.isFinite)) return null;
      const at=key(p.x,p.y);
      pins.set(n,at);
      anchors.add(at);
      pinAt.set(at,c.designator);
    }
    result.set(c.designator,pins);
  }
  return result;
}
for (const w of stage.wires) {
  const a=w.line;
  if (!Array.isArray(a) || a.length<4 || a.length%2 || !a.every(Number.isFinite))
    return hold("line");
  for(let i=0;i<a.length-2;i+=2){
    const [x,y,u,v]=a.slice(i,i+4);
    if ((x===u)===(y===v))return hold("line");
    if (i>0 && (a[i-2]===x)!==(x===u)) turns.set(key(x,y),w.net);
    expected.push(lineKey(x,y,u,v));
    runs.push({x,y,u,v,net:w.net});
  }
}
function attached(pins,edges) {
  if (!pins) return false;
  const limits=stage.rcLimits??{};
  const lattice=new Map(),available=new Set(edges),nets=new Map();
  for (const {x,y,u,v,net} of runs) {
    const id=lineKey(x,y,u,v);
    if (!available.has(id)) return false;
    nets.set(id,net);
    for (const [a,b] of [[key(x,y),key(u,v)],[key(u,v),key(x,y)]]) {
      if (!lattice.has(a)) lattice.set(a,[]);
      lattice.get(a).push(b);
    }
  }
  const ports=new Set(stage.markers.filter(m=>["Ground","Power","IN","OUT"].includes(m.kind))
                      .map(m=>key(m.x,m.y)));
  function terminates(at,ref) {
    const stack=[at],seen=new Set();
    while (stack.length) {
      const p=stack.pop();
      if (seen.has(p)) continue;
      seen.add(p);
      if (p!==at && (ports.has(p) || (pinAt.has(p) && pinAt.get(p)!==ref))) return true;
      for (const q of lattice.get(p)??[]) stack.push(q);
    }
    return false;
  }
  for (const proof of paths) {
    const rule=input.rc[proof.ref],rc=pins.get(proof.ref);
    if (!rule || !input.ics.includes(rule.ic) || rule.ic!==proof.ic || rule.pin!==proof.pin ||
        (!rule.terminal || rule.terminal!==proof.terminal) || rc?.size!==2 ||
        ![...rc.values()].every(pt=>terminates(pt,proof.ref))) return false;
    const chain=[rule.ic,...[...(rule.via??[])].reverse(),proof.ref];
    if (new Set(chain).size!==chain.length || proof.hops?.length!==chain.length-1) return false;
    let entry=null;
    for (const [i,hop] of proof.hops.entries()) {
      const {start,end,points}=hop;
      if (start[0]!==chain[i] || end[0]!==chain[i+1] || pins.get(end[0])?.size!==2 ||
          (i===0 ? start[1]!==rule.pin : start[1]===entry) ||
          (end[0]===proof.ref && end[1]!==proof.terminal) ||
          !Array.isArray(points) || points.length<2 ||
          !points.every(pt=>Array.isArray(pt) && pt.length===2 && pt.every(Number.isFinite)) ||
          pins.get(start[0])?.get(start[1])!==key(...points[0]) ||
          pins.get(end[0])?.get(end[1])!==key(...points.at(-1))) return false;
      entry=end[1];
      const dist=([x,y],[u,v])=>Math.abs(x-u)+Math.abs(y-v);
      let length=0,netName;
      for(let j=1;j<points.length;j++) {
        const id=lineKey(...points[j-1],...points[j]),net=nets.get(id);
        if (!net || (netName && netName!==net) || input.returns.includes(net)) return false;
        netName=net;
        length+=dist(points[j-1],points[j]);
      }
      const direct=dist(points[0],points.at(-1));
      if (!(direct>0 && length===hop.length && length<=Math.min(120,limits.maxRcWire) &&
            length-direct<=Math.min(40,limits.maxRcDetour) && Number.isFinite(hop.gap) &&
            hop.gap<=Math.min(100,limits.maxRcGap))) return false;
    }
  }
  return true;
}
if(new Set(expected).size!==expected.length || !await guard()) return hold("line-identity");
if(!attached(await pinMap(),expected) || !await guard() ||
   body(await eda.sys_FileManager.getDocumentSource())!==input.body) return hold("rc-before-wire");
for (const w of stage.wires) {
  if (!await guard()) return hold("binding");
  step="wire-create"; attempted=true;
  if (!(await W.create(w.line))?.primitiveId) return hold("wire-create");
  changed++;
}
step="wire-readback";
if (!await stable()) return hold("wire-sync");
// This is a real, native readback between line creation and marker placement.
const actual=[],raw=await eda.sys_FileManager.getDocumentSource();
for (const line of raw.trim().split("\n")) {
  const n=line.indexOf("||");
  if (n<0 || JSON.parse(line.slice(0,n)).type!=="LINE") continue;
  const a=JSON.parse(line.slice(n+2).trim().replace(/\|$/,""));
  const [x,y,u,v]=[a.startX,-a.startY,a.endX,-a.endY];
  actual.push(lineKey(x,y,u,v));
  for (const [at,other] of [[key(x,y),[u,v]],[key(u,v),[x,y]]]) {
    if (!tips.has(at))tips.set(at,[]);
    tips.get(at).push(other);
  }
}
if (actual.sort().join(";")!==expected.sort().join(";")) return hold("wire-readback");
pinAt.clear();
if (!attached(await pinMap(),actual)) return hold("rc-readback");
const occupied=new Set();
for (const m of stage.markers) {
  const k=key(m.x,m.y),legs=tips.get(k);
  if (m.kind==="label" && m.inline==="segment") {
    const hit=runs.filter(t=>t.net===m.net &&
      ((t.y===m.y && t.v===m.y && Math.min(t.x,t.u)<m.x && m.x<Math.max(t.x,t.u)) ||
       (t.x===m.x && t.u===m.x && Math.min(t.y,t.v)<m.y && m.y<Math.max(t.y,t.v))));
    if(hit.length!==1 || legs || occupied.has(k) || anchors.has(k))return hold("label-carrier");
    occupied.add(k);
    continue;
  }
  const inline=m.kind==="label" && m.inline===true && turns.get(k)===m.net;
  if (occupied.has(k) || anchors.has(k) || legs?.length!==(inline?2:1) ||
      !["Power","Ground","label","IN","OUT"].includes(m.kind)) return hold("marker-tip");
  const [[u,v]]=legs;
  if (["Power","Ground"].includes(m.kind) && Math.hypot(u-m.x,v-m.y)<stage.minPowerLead) return hold("lead");
  occupied.add(k);
}
for (const m of stage.markers) {
  if (!await guard()) return hold("binding");
  if (m.kind==="label") {
    if(!await modify("label-create",()=>A.createNetLabel(m.x,m.y,m.net))) return hold("label-create");
  } else if (["IN","OUT"].includes(m.kind)) {
    step="port-create"; attempted=true;
    const port=await C.createNetPort(m.kind,m.net,m.x,m.y,m.kind==="OUT"?180:0,false);
    if (!port?.primitiveId) return hold("port-create");
    changed++;
    if (!await stable()) return hold("port-sync");
    const attrs=(await A.getAll(port.primitiveId)).filter(a=>a.getState_Key()==="Name");
    if (attrs.length!==1 || !await guard()) return hold("port-name");
    if(!await modify("port-visibility",()=>A.modify(attrs[0].getState_PrimitiveId(),{valueVisible:true})))
      return hold("port-visibility");
  } else {
    step="flag-create"; attempted=true;
    if (!(await C.createNetFlag(m.kind,m.net,m.x,m.y,0,false))?.primitiveId) return hold("flag-create");
    changed++;
  }
}
if (!await stable()) return hold("marker-sync");
let count=0;
const netLabels=new Map();
for (const m of stage.markers) {
  if (m.kind!=="label") continue;
  const id=JSON.stringify([m.x,m.y,m.net]);
  if (netLabels.has(id)) return hold("duplicate-planned-label");
  netLabels.set(id,m);
}
for (const line of (await eda.sys_FileManager.getDocumentSource()).trim().split("\n")) {
  const n=line.indexOf("||");
  const h=JSON.parse(line.slice(0,n));
  if(h.type!=="ATTR") continue;
  const v=JSON.parse(line.slice(n+2).trim().replace(/\|$/,""));
  if (v.key!=="NET" || !v.valueVisible || !v.value) continue;
  const identity=JSON.stringify([v.x,-v.y,v.value]);
  const label=netLabels.get(identity);
  if (!label)return hold("net-label");
  netLabels.delete(identity);
  const fontSize=label.fontSize??15;
  const rotation=label.rotation??0;
  const shift=label.textOffset??[0,0];
  if (v.fontSize!==fontSize || (v.rotation??0)!==rotation || shift.some(n=>n)) {
    if (!await guard()) return hold("binding");
    const options={fontSize,rotation};
    if (shift.some(n=>n)) {
      if (label.inline!=="segment" || shift.length!==2 ||
          !shift.every(n=>Number.isFinite(n) && Math.abs(n)<=4)) return hold("net-label-offset");
      options.x=label.x+shift[0];
      options.y=label.y+shift[1];
    }
    if(!await modify("net-label-format",()=>A.modify(h.id,options))) return hold("net-label-format");
  }
  count++;
}
if(netLabels.size || !await stable())
  return hold("label-inventory");
return {state:"capture",changed,segments:actual.length,rcVerified:paths.length,
        verifiedLeads:stage.markers.filter(m=>["Power","Ground"].includes(m.kind)).length,
        labels:count,wireReadbackBeforeMarkers:true};
} catch (err) {
  return hold(step+"-exception");
}
