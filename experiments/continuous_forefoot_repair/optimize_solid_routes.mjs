// Experimental, never production. Run from repository root:
// node experiments/continuous_forefoot_repair/optimize_solid_routes.mjs input.gcode output.gcode
// Then run the unmodified frozen G5 and full-chain acceptance gates.
import fs from "node:fs";
function optimizeSolidRoutes(input) {
  // Experimental only. Source must be the original SOLID_POC Strategy B output.
  // Preserve every extrusion geometry/E/F, group anchor, and all outside-group lines.
  const lines = input.split("\n"), WORD=/([XYZEF])([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)/g;
  const words = s => Object.fromEntries([...s.split(";")[0].matchAll(WORD)].map(m=>[m[1],+m[2]]));
  const dist = (a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
  const equal=(a,b)=>dist(a,b)<=1e-6;
  const pt = p=>`X${p[0].toFixed(3)} Y${p[1].toFixed(3)}`;
  const orient=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]);
  function pointSegment(p,a,b){
    const dx=b[0]-a[0],dy=b[1]-a[1],l=dx*dx+dy*dy;
    const t=l<=1e-18?0:Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/l));
    return dist(p,[a[0]+t*dx,a[1]+t*dy]);
  }
  // Independent JS transcription of the frozen G5 segment-intersection test.
  function hits(a,b,c,d){
    const eps=1e-7,o1=orient(a,b,c),o2=orient(a,b,d),o3=orient(c,d,a),o4=orient(c,d,b);
    if(Math.abs(o1)<=eps&&Math.abs(o2)<=eps){
      const dx=b[0]-a[0],dy=b[1]-a[1],span=dx*dx+dy*dy;
      if(span<=eps)return false;
      const proj=p=>(p[0]-a[0])*dx+(p[1]-a[1])*dy;
      return Math.min(Math.max(proj(c),proj(d)),span)-Math.max(Math.min(proj(c),proj(d)),0)>eps*Math.max(1,span);
    }
    if(o1*o2< -eps&&o3*o4< -eps)return true;
    function interior(p){
      if(equal(p,a)||equal(p,b))return false;
      const dx=b[0]-a[0],dy=b[1]-a[1],l=dx*dx+dy*dy;
      if(l<=eps)return false;
      const t=((p[0]-a[0])*dx+(p[1]-a[1])*dy)/l;
      return t>eps&&t<1-eps&&pointSegment(p,a,b)<=1e-5;
    }
    return (Math.abs(o1)<=eps&&interior(c))||(Math.abs(o2)<=eps&&interior(d));
  }
  function parse(text, discover=false){
    const rows=text.split("\n"), layers=new Map(), groups=[];
    let layer=0,xy=[null,null],typ="",relative=true,absolute=true,ae=0,feed=0,seam=false,group=null;
    const allExtrusions=[];
    for(let i=0;i<rows.length;i++){
      const s=rows[i],body=s.split(";")[0].trim();
      if(s.startsWith(";LAYER_CHANGE")){layer++;layers.set(layer,{walls:[],surface:[],travel:[]});}
      if(s.startsWith(";TYPE:"))typ=s.slice(6).trim();
      if(s.includes("seam travel")||s.startsWith(";C_SEAM"))seam=true;
      if(discover&&s.startsWith(";SOLID_POC bead w=")){
        if(!absolute||!relative||!layers.has(layer))throw Error(`Unsupported mode at ${i+1}`);
        if(rows[i-1]!==";TYPE:Gap infill"||rows[i+5]!==";TYPE:Outer wall")throw Error(`Malformed original block ${i+1}`);
        const q=words(rows[i+1]),r=words(rows[i+2]),t=words(rows[i+3]),u=words(rows[i+4]);
        const start=[q.X,q.Y],end=[r.X,r.Y],anchor=[u.X,u.Y];
        if(![...start,...end,...anchor,r.E,r.F].every(Number.isFinite)||r.E<=0||r.F<=0||
          !equal(xy,anchor)||!equal(start,[t.X,t.Y])||q.F!==12000||t.F!==12000||u.F!==12000||
          [q,t,u].some(v=>v.E!==undefined||v.Z!==undefined)||r.Z!==undefined)
          throw Error(`Unsupported block ${i+1}`);
        if(!group||i-group.last!==7){
          group={layer,anchor,beads:[],start:i-1,last:i,end:i+5};groups.push(group);
        }else if(group.layer!==layer||!equal(group.anchor,anchor))throw Error("Anchor changed inside contiguous block");
        group.last=i;group.end=i+5;
        group.beads.push({a:start,b:end,e:r.E,f:r.F,comment:s,len:dist(start,end)});
      }
      if(!body)continue;
      if(body.startsWith("M83")){relative=true;continue;}
      if(body.startsWith("M82")){relative=false;continue;}
      if(body.startsWith("G90")){absolute=true;continue;}
      if(body.startsWith("G91")){absolute=false;continue;}
      if(body.startsWith("G92")){const p=words(body);if(p.X!==undefined)xy[0]=p.X;if(p.Y!==undefined)xy[1]=p.Y;if(p.E!==undefined)ae=p.E;continue;}
      if(!/^G[01](?:\s|$)/.test(body))continue;
      const p=words(body),prior=xy.slice();
      if(p.X!==undefined)xy[0]=absolute||xy[0]===null?p.X:xy[0]+p.X;
      if(p.Y!==undefined)xy[1]=absolute||xy[1]===null?p.Y:xy[1]+p.Y;
      if(p.F!==undefined)feed=p.F;
      let e=0;if(p.E!==undefined){e=relative?p.E:p.E-ae;if(!relative)ae=p.E;}
      if(prior.some(v=>v===null)||xy.some(v=>v===null)||!layers.has(layer)||dist(prior,xy)<=1e-6)continue;
      const l=layers.get(layer),edge={a:prior,b:xy.slice()};
      if(e>1e-9){
        if(typ==="Outer wall"||typ==="Overhang wall")l.walls.push(edge);
        if(["Top surface","Internal solid infill","Bottom surface"].includes(typ))l.surface.push(edge);
        const pair=[pt(prior),pt(xy)].sort();
        allExtrusions.push([layer,typ,...pair,e.toFixed(8),feed].join("|"));
        seam=false;
      }else l.travel.push({...edge,seam});
    }
    return {layers,groups,allExtrusions};
  }
  function crossing(a,b,edges,strict=false){
    if(equal(a,b)||!edges.some(p=>hits(a,b,p.a,p.b)))return false;
    if(strict)return true;
    return !edges.some(p=>pointSegment(a,p.a,p.b)<=.3||pointSegment(b,p.a,p.b)<=.3);
  }
  function legal(a,b,l,strict=false){
    return !crossing(a,b,l.walls,strict)&&!crossing(a,b,l.surface,strict);
  }
  function counts(parsed){
    const c={perimeter_crossings:0,surface_crossings:0,seam_block_crossings:0};
    for(const l of parsed.layers.values())for(const t of l.travel){
      if(crossing(t.a,t.b,l.walls)){c.perimeter_crossings++;if(t.seam)c.seam_block_crossings++;}
      if(crossing(t.a,t.b,l.surface))c.surface_crossings++;
    }return c;
  }
  const parsed=parse(input,true);
  if(!parsed.groups.length)throw Error("No original Strategy B blocks");
  const before=counts(parsed);
  if(Object.values(before).some(Boolean))throw Error("Input fails independent G5-equivalent check");
  const replacement=new Map();
  let oldTravel=0,newTravel=0,extMinutes=0,filament=0,oldCommands=0,newCommands=0,beadCount=0,optimizedGroups=0,fallbackGroups=0;
  for(const g of parsed.groups){
    const l=parsed.layers.get(g.layer);
    let groupOld=0;
    for(const b of g.beads){
      groupOld+=2*dist(g.anchor,b.a)+b.len;oldCommands+=3;extMinutes+=b.len/b.f;filament+=b.e;beadCount++;
      if(!legal(g.anchor,b.a,l)||!legal(b.b,b.a,l)||!legal(b.a,g.anchor,l))throw Error("Original block failed legality check");
    }
    oldTravel+=groupOld;
    // New inter-bead links are stricter than G5: no wall intersection at all.
    // Anchor legs retain G5's existing seam endpoint allowance. If a group
    // cannot be routed, retain the exact original block rather than improvise.
    let cur=g.anchor,remaining=g.beads.slice(),route=[],groupNew=0,commands=0,lastStart=null;
    function travel(p,strict=false){
      if(!legal(cur,p,l,strict))return false;
      const dd=dist(cur,p);if(dd>1e-6){route.push(`G1 ${pt(p)} F12000`);groupNew+=dd;commands++;}
      cur=p;return true;
    }
    let ok=true;
    while(remaining.length){
      let best=null;
      for(let i=0;i<remaining.length;i++)for(const reverse of [false,true]){
        const b=remaining[i],start=reverse?b.b:b.a,end=reverse?b.a:b.b,cost=dist(cur,start);
        if(best&&cost>=best.cost)continue;
        if(legal(cur,start,l,!equal(cur,g.anchor)))best={i,b,start,end,cost};
      }
      if(!best){
        // Return along the already-extruded last bead, then to the anchor;
        // this is the same kind of approved return used by Strategy B.
        if(!lastStart||!travel(lastStart)||!travel(g.anchor)){ok=false;break;}
        lastStart=null;continue;
      }
      if(!travel(best.start,!equal(cur,g.anchor))){ok=false;break;}
      route.push(best.b.comment.replace(";SOLID_POC",";OPTIMIZED_SOLID_POC"));
      route.push(`G1 ${pt(best.end)} E${best.b.e.toFixed(5)} F${best.b.f.toFixed(0)}`);
      cur=best.end;lastStart=best.start;remaining.splice(best.i,1);
    }
    if(ok&&!equal(cur,g.anchor)){
      if(!travel(g.anchor)){
        if(!lastStart||!travel(lastStart)||!travel(g.anchor))ok=false;
      }
    }
    if(ok&&equal(cur,g.anchor)&&groupNew<groupOld-1e-6){
      // Restore original post-block modal state; this optimization must not
      // alter the feed inherited by existing subsequent commands.
      replacement.set(g.start,{end:g.end,lines:[";TYPE:Gap infill",";EXPERIMENT: optimized solid routes",...route,"G1 F12000",";TYPE:Outer wall"]});
      optimizedGroups++;newTravel+=groupNew;newCommands+=commands;
    }else{
      fallbackGroups++;newTravel+=groupOld;newCommands+=3*g.beads.length;
    }
  }
  const out=[];
  for(let i=0;i<lines.length;i++){
    const r=replacement.get(i);
    if(r){out.push(...r.lines);i=r.end;}else out.push(lines[i]);
  }
  const output=out.join("\n"),reparsed=parse(output),after=counts(reparsed);
  const a=parsed.allExtrusions.sort(),b=reparsed.allExtrusions.sort();
  if(a.length!==b.length||a.some((v,i)=>v!==b[i]))throw Error("Extrusion geometry/volume/feed multiset changed");
  if(Object.values(after).some(Boolean))throw Error("Optimized output fails independent crossing check");
  return {output,report:{
    input_groups:parsed.groups.length,optimized_groups:optimizedGroups,unchanged_groups:fallbackGroups,
    original_beads:beadCount,extrusion_multiset_identical:true,added_filament_mm:filament,
    original_added_travel_mm:oldTravel,optimized_added_travel_mm:newTravel,
    original_added_travel_commands:oldCommands,optimized_added_travel_commands:newCommands,
    original_nominal_travel_min:oldTravel/12000,optimized_nominal_travel_min:newTravel/12000,
    nominal_travel_min_saved:(oldTravel-newTravel)/12000,nominal_bead_extrusion_min:extMinutes,
    independent_crossing_counts_before:before,independent_crossing_counts_after:after,
    warning:"Experimental routing only. Not full-chain G7, not the frozen Python G5 invocation, not physical print validation."
  }};
}
const [src,dest]=process.argv.slice(2);
if(!src||!dest||src===dest)throw Error("Supply distinct input/output paths");
const r=optimizeSolidRoutes(fs.readFileSync(src,"utf8"));
fs.writeFileSync(dest,r.output,{flag:"wx"});
console.log(JSON.stringify(r.report,null,2));
