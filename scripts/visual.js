// Called inside the CLI. Parse an inert SVG, never insert nodes into the editor.
async function measurePage(target, components) {
  const items = [], gaps = [];
  const result = {items, gaps, wireInk:{}, junctions:[], method:"native-svg-canvas/1"};
  if (target.pages !== 1) {
    gaps.push("Multi-page SVG archive requires per-page verification");
    return result;
  }
  const f = await eda.sch_ManufactureData.getSvgFile("check");
  if (!f) throw Error("Cannot export current SVG");
  const svg = new DOMParser().parseFromString(await f.text(), "image/svg+xml");
  const root = svg.querySelector("g.shapeBox");
  if (!root) throw Error("Unexpected SVG, check current editor version");
  const ctx = new OffscreenCanvas(1,1).getContext("2d");
  const types = new Map(components.map(c=>[c.id,c.type]));
  if (types.size!==components.length) throw Error("Duplicate SVG component identity");
  const ids = types.keys();
  // Per-export cache. Font, anchor and content all affect glyph bounds.
  const metrics = new Map();
  // A stock drawing sheet is a single group with fresh graphic IDs on every
  // export. It has no pin ID. Bind only the unique sheet, never guess a part.
  const sheets = components.filter(c=>c.type==="sheet");
  const sheetGroups = [...root.children].filter(g=>g.getAttribute("c_partid")==="sheet");
  const sheetTexts = new Set();
  const seen = new Set();
  function attr(el, k, fallback) {
    if (!el.hasAttribute(k) && fallback === undefined) throw Error("Missing " + k);
    return el.getAttribute(k) ?? fallback;
  }
  function add(kind, id, owner, pts, pad=0, extra={}) {
    const X=pts.map(p=>p[0]), Y=pts.map(p=>-p[1]);
    const box=[Math.min(...X)-pad,Math.min(...Y)-pad,Math.max(...X)+pad,Math.max(...Y)+pad];
    if (!box.every(Number.isFinite) || box[0]>=box[2] || box[1]>=box[3])
      throw Error("Invalid SVG bounds " + id);
    const item={kind,id,owner,box,...extra};
    items.push(item);
    return item;
  }
  function text(el, owner) {
    const css = Object.fromEntries(attr(el,"style").split(";").filter(Boolean)
      .map(entry=>entry.split(":").map(s=>s.trim())));
    const rot=attr(el,"transform","").match(/^rotate\(([-\d.]+),\s*([-\d.]+),\s*([-\d.]+)\)$/);
    if (!rot || attr(el,"dominant-baseline")!=="ideographic" || !css["font-family"] ||
        !css["font-size"]?.endsWith("px")) throw Error("Unsupported typography");
    const angle=Number(rot[1])*Math.PI/180, ox=Number(rot[2]), oy=Number(rot[3]);
    const scale=32, size=parseFloat(css["font-size"]);
    if (!Number.isFinite(size) || size<=0) throw Error("Invalid font size");
    const cos=Math.cos(angle),sin=Math.sin(angle);
    ctx.font=[css["font-style"]||"normal",css["font-weight"]||"normal",size*scale+"px",css["font-family"]].join(" ");
    ctx.textBaseline="ideographic";
    const anchor=attr(el,"text-anchor");
    if (!["start","middle","end"].includes(anchor)) throw Error("Unknown anchor");
    ctx.textAlign=anchor==="middle" ? "center" : anchor;
    const spans=Array.from(el.children);
    if (!spans.length) throw Error("Missing SVG text spans");
    let y=Number(attr(el,"y"));
    for (const [i,span] of spans.entries()) {
      if (span.localName!=="tspan" || span.hasAttribute("style") || span.hasAttribute("transform"))
        throw Error("Unsupported span");
      const x=Number(attr(span,"x",attr(el,"x")))+Number(attr(span,"dx",0));
      y=Number(attr(span,"y",y))+Number(attr(span,"dy",0));
      const content=span.textContent;
      if (!content.trim()) continue;
      const metricKey=JSON.stringify([ctx.font,ctx.textAlign,content]);
      let m=metrics.get(metricKey);
      if (!m) {
        m=ctx.measureText(content);
        metrics.set(metricKey,m);
      }
      const pts=[];
      for (const u of [x-m.actualBoundingBoxLeft/scale,x+m.actualBoundingBoxRight/scale])
        for (const v of [y-m.actualBoundingBoxAscent/scale,y+m.actualBoundingBoxDescent/scale])
          pts.push([ox+(u-ox)*cos-(v-oy)*sin,
                    oy+(u-ox)*sin+(v-oy)*cos]);
      const pin=el.parentElement.getAttribute("c_partid")==="part_pin";
      add(pin?"pinText":"text",attr(el,"id"),owner,pts,0,{content,line:i});
    }
  }
  for (const group of root.children) {
    const kind=group.getAttribute("c_partid");
    let owner=null;
    try {
      // A WIRE has multiple LINE children in Source. SVG uses one id per LINE.
      if (kind==="wire") {
        const style=attr(group,"style",""), id=attr(group,"id");
        const raw=style.match(/(?:^|;)\s*stroke-width:\s*([\d.]+)(?:px)?\s*(?:;|$)/);
        const width=Number(raw?.[1] ?? attr(group,"stroke-width",""));
        if (group.localName!=="polyline" || group.hasAttribute("transform") ||
            !id || Object.hasOwn(result.wireInk,id) || !Number.isFinite(width) || width<=0)
          throw Error("Unmeasured wire " + id);
        result.wireInk[id]={width,wire:attr(group,"data-group-id")};
        continue;
      }
      if (group.localName==="circle" && !kind) {
        const x=Number(attr(group,"cx")),y=-Number(attr(group,"cy"));
        const stroke=Number(attr(group,"style","").match(/stroke-width:\s*([\d.]+)/)?.[1] || 0);
        const radius=Number(attr(group,"r"))+stroke/2;
        if (![x,y,radius].every(Number.isFinite) || radius<=0 || group.hasAttribute("transform"))
          throw Error("Unmeasured junction " + group.id);
        result.junctions.push({id:group.id,x,y,radius});
      }
      if (group.localName==="g" && kind) {
        if (kind==="sheet") {
          if (sheets.length!==1 || sheetGroups.length!==1 || group.querySelector('[c_partid="part_pin"]') ||
              group.hasAttribute("transform") || group.querySelector("g[transform]"))
            throw Error("Ambiguous sheet identity or transform");
          owner=sheets[0].id;
          if (seen.has(owner)) throw Error("Duplicate sheet");
          seen.add(owner);
          for (const t of group.querySelectorAll("text")) {
            if (!t.id || sheetTexts.has(t.id)) throw Error("Missing or duplicate sheet text ID");
            sheetTexts.add(t.id);
            text(t,owner);
          }
          continue;
        }
        const pin=group.querySelector('g[c_partid="part_pin"]');
        const key=pin?.getAttribute("id") || group.querySelector("[id]")?.getAttribute("id") || "";
        const matches=[];
        for (let i=key.indexOf("-");i>=0;i=key.indexOf("-",i+1)) {
          if (types.get(key.slice(0,i))===kind) matches.push(key.slice(0,i));
        }
        if (types.get(key)===kind) matches.push(key);
        if (matches.length!==1 || seen.has(matches[0])) throw Error("Cannot bind symbol " + key);
        owner=matches[0];
        seen.add(owner);
        if (!["part","netflag","netport"].includes(kind)) throw Error("Unsupported symbol " + kind);
      }
      const symbol=[],terminalDots=[],bars=new Map();
      for (const e of [group,...group.querySelectorAll("*")]) {
        if (e.localName==="text") { text(e,owner); continue; }
        if (e.hasAttribute("transform")) throw Error("Unmeasured transform " + e.id);
        if (e.getAttribute("class")==="pin-bar") {
          const m=attr(e,"d").match(/^M ([-.\d]+) ([-.\d]+) ([hv]) ([-.\d]+)$/);
          if (!m) throw Error("Unsupported pin " + owner);
          const x=+m[1], y=+m[2], length=+m[4];
          const pts=[[x,y],[x+(m[3]==="h"?length:0),y+(m[3]==="v"?length:0)]];
          if (kind==="part") {
            const id=e.parentElement.id;
            if (!id || bars.has(id)) throw Error("Missing or duplicate pin bar");
            bars.set(id,add("pin",id,owner,pts,0.5));
          } else symbol.push(...pts);
        } else if (e.localName==="circle" && e.parentElement.getAttribute("c_partid")==="part_pin") {
          // The unconnected pin/flag endpoint is drawn inside its pin group.
          // It is not a wire junction and cannot supply a missing lead.
          const cx=Number(attr(e,"cx")),cy=Number(attr(e,"cy"));
          const sw=Number(attr(e,"style","").match(/stroke-width:\s*([\d.]+)/)?.[1] || 0);
          const r=Number(attr(e,"r"))+sw/2;
          if (![cx,cy,r].every(Number.isFinite) || r<=0) throw Error("Bad terminal dot");
          if (kind==="netflag" || kind==="netport") {
            terminalDots.push([cx-r,cy-r],[cx+r,cy+r]);
          } else if (kind==="part") {
            const bar=bars.get(e.parentElement.id);
            if (!bar) throw Error("Unbound terminal dot");
            const [a,b,c,d]=bar.box;
            bar.box=[Math.min(a,cx-r),Math.min(b,-cy-r),Math.max(c,cx+r),Math.max(d,-cy+r)];
          }
        } else if (e.getAttribute("c_partid")==="noconnect") {
          const a=attr(e,"d").match(/-?\d+(?:\.\d+)?/g).map(Number);
          if (a.length!==8) throw Error("Unsupported NC mark");
          add("nc",e.id,owner,[0,2,4,6].map(i=>[a[i],a[i+1]]),0.5);
        } else if (kind==="netflag" || kind==="netport") {
          if (["polyline","polygon"].includes(e.localName)) {
            const a=attr(e,"points").trim().split(/[\s,]+/).map(Number);
            for(let i=0;i<a.length;i+=2) symbol.push([a[i],a[i+1]]);
          } else if (!["g","tspan"].includes(e.localName)) throw Error("Unsupported marker " + owner);
        }
      }
      if (kind==="netflag" || kind==="netport") {
        add("symbol",owner,owner,symbol,0.5);
        const box=items[items.length-1].box;
        for (const [x,y] of terminalDots) {
          box[0]=Math.min(box[0],x);box[1]=Math.min(box[1],-y);
          box[2]=Math.max(box[2],x);box[3]=Math.max(box[3],-y);
        }
      }
    } catch(err) {
      gaps.push({owner, id:group.id, message:String(err)});
    }
  }
  for (const id of ids) if (!seen.has(id)) gaps.push("Missing symbol " + id);
  return result;
}
