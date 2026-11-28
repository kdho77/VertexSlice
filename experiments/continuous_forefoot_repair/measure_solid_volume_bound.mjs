// Experimental coverage-volume audit. Node.js, no dependencies.
import fs from "node:fs";
function measureCoverageBound(input, steps=[.1,.05,.025]){
  const A=Math.PI*1.75**2/4,H=.46,C=H*(1-Math.PI/4),rows=input.split("\n");
  const words=s=>Object.fromEntries([...s.split(";")[0].matchAll(/([XYEFZ])([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)/g)].map(m=>[m[1],+m[2]]));
  let xy=[null,null],layer=0,rel=true,abs=true,ae=0;const layers=new Map();
  for(let i=0;i<rows.length;i++){
    const s=rows[i],b=s.split(";")[0].trim();
    if(s.startsWith(";LAYER_CHANGE"))layers.set(++layer,{old:[],added:[]});
    if(b.startsWith("M83")){rel=true;continue}if(b.startsWith("M82")){rel=false;continue}
    if(b.startsWith("G90")){abs=true;continue}if(b.startsWith("G91")){abs=false;continue}
    if(b.startsWith("G92")){const p=words(b);if(p.X!==undefined)xy[0]=p.X;if(p.Y!==undefined)xy[1]=p.Y;if(p.E!==undefined)ae=p.E;continue}
    if(!/^G[01](?:\s|$)/.test(b))continue;
    const p=words(b),prior=xy.slice();if(p.X!==undefined)xy[0]=abs||xy[0]===null?p.X:xy[0]+p.X;if(p.Y!==undefined)xy[1]=abs||xy[1]===null?p.Y:xy[1]+p.Y;
    let e=0;if(p.E!==undefined){e=rel?p.E:p.E-ae;if(!rel)ae=p.E}
    if(!layers.has(layer)||prior.some(v=>v===null)||xy.some(v=>v===null)||e<=0)continue;
    const len=Math.hypot(xy[0]-prior[0],xy[1]-prior[1]);if(len<=1e-6)continue;
    const p2={a:prior,b:xy.slice(),len,e,w:e*A/(H*len)+C};
    (rows[i-2]?.startsWith(";SOLID_POC bead w=")?layers.get(layer).added:layers.get(layer).old).push(p2);
  }
  let addedE=0,addedCount=0;for(const l of layers.values())for(const p of l.added){addedE+=p.e;addedCount++}
  const results=[];
  for(const step of steps){
    let volume=0,union=0,sum=0,newCells=0;const diag=Math.SQRT2*step/2;
    for(const l of layers.values()){
      if(!l.added.length)continue;const grid=new Map();let minI=Infinity,maxI=-Infinity,minJ=Infinity,maxJ=-Infinity;
      for(const p of l.added){
        if(p.w<H)throw Error("Unsupported added bead width");
        const r=p.w/2,ux=(p.b[0]-p.a[0])/p.len,uy=(p.b[1]-p.a[1])/p.len;
        for(let i=Math.ceil((Math.min(p.a[0],p.b[0])-r)/step-.5);i<=Math.floor((Math.max(p.a[0],p.b[0])+r)/step-.5);i++)for(let j=Math.ceil((Math.min(p.a[1],p.b[1])-r)/step-.5);j<=Math.floor((Math.max(p.a[1],p.b[1])+r)/step-.5);j++){
          const dx=(i+.5)*step-p.a[0],dy=(j+.5)*step-p.a[1],along=dx*ux+dy*uy,perp=Math.abs(-dx*uy+dy*ux);
          // Entire square lies inside the straight, rounded-rectangle bead
          // (discard end caps and use the enclosing circle's half-diagonal).
          if(along<diag||along>p.len-diag||perp+diag>=r)continue;
          const need=perp+diag-(p.w-H)/2;
          const safeHeight=need<=0?H:2*Math.sqrt(Math.max(0,(H/2)**2-need**2));
          if(safeHeight<=0)continue;
          const k=i*100000+j,prev=grid.get(k)||0;sum+=safeHeight;
          if(safeHeight>prev)grid.set(k,safeHeight);
          minI=Math.min(minI,i);maxI=Math.max(maxI,i);minJ=Math.min(minJ,j);maxJ=Math.max(maxJ,j);
        }
      }
      for(const h of grid.values())union+=h;
      // Overestimate old plastic: full-height capsule at maximum width.
      // Remove every square that could intersect even this enlarged envelope.
      for(const p of l.old){
        const r=p.w/2+diag,dx=p.b[0]-p.a[0],dy=p.b[1]-p.a[1],ll=p.len**2;
        const loI=Math.max(minI,Math.ceil((Math.min(p.a[0],p.b[0])-r)/step-.5)),hiI=Math.min(maxI,Math.floor((Math.max(p.a[0],p.b[0])+r)/step-.5));
        const loJ=Math.max(minJ,Math.ceil((Math.min(p.a[1],p.b[1])-r)/step-.5)),hiJ=Math.min(maxJ,Math.floor((Math.max(p.a[1],p.b[1])+r)/step-.5));
        for(let i=loI;i<=hiI;i++)for(let j=loJ;j<=hiJ;j++){
          const k=i*100000+j;if(!grid.has(k))continue;
          const qx=(i+.5)*step-p.a[0],qy=(j+.5)*step-p.a[1],t=Math.max(0,Math.min(1,(qx*dx+qy*dy)/ll));
          if(Math.hypot(qx-t*dx,qy-t*dy)<=r)grid.delete(k);
        }
      }
      newCells+=grid.size;for(const h of grid.values())volume+=h;
    }
    results.push({step_mm:step,modeled_new_void_volume_lower_bound_mm3:volume*step**2,filament_equivalent_mm:volume*step**2/A,modeled_union_lower_bound_mm3:union*step**2,sum_of_interior_cells_per_bead_mm3:sum*step**2,retained_cells:newCells});
  }
  return {added_beads:addedCount,added_filament_mm:addedE,layer_height_mm:H,filament_diameter_mm:1.75,results,scope:"Lower bound within rounded-rectangle model for reproducing original Strategy B's newly occupied volume. Not a proof that its entire covered volume is necessary to satisfy manufacturing requirements. No physical inference or full-chain gate result."};
}
const src=process.argv[2];if(!src)throw Error("Pass original reference_strategy_b.gcode");console.log(JSON.stringify(measureCoverageBound(fs.readFileSync(src,"utf8")),null,2));
