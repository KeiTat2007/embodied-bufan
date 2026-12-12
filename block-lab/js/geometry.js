const rad=a=>a*Math.PI/180;
const cross=([x,y],[u,v],[a,b])=>(u-x)*(b-y)-(v-y)*(a-x);
function corners({x,y,a},d=.5){
 const c=Math.cos(rad(a)),t=Math.sin(rad(a));
 return [[-d,-d],[d,-d],[d,d],[-d,d]].map(([u,v])=>[x+c*u-t*v,y+t*u+c*v]);
}
// Clip the footprint against each support and test the center against their convex hull.
function contact(p,q){
 let poly=corners(p),clip=corners(q);
 for(let i=0;i<4&&poly.length;i++){
  const side=r=>cross(clip[i],clip[(i+1)%4],r);
  let out=[];
  poly.forEach((a,j)=>{
   const b=poly[(j+1)%poly.length],u=side(a),v=side(b);
   if(u>=0)out.push(a);
   if((u>=0)!=(v>=0))out.push(a.map((x,k)=>x+(b[k]-x)*u/(u-v)));
  });
  poly=out;
 }
 const area=poly.reduce((sum,a,i)=>sum+cross([0,0],a,poly[(i+1)%poly.length]),0);
 return area>2e-6?poly:[];
}
function supported(p,below){
 const pts=below.flatMap(q=>contact(p,q)).sort((a,b)=>a[0]-b[0]||a[1]-b[1]);
 function chain(list){
  let h=[];
  for(let x of list){
   while(h.length>1&&cross(h.at(-2),h.at(-1),x)<=1e-8)h.pop();
   h.push(x);
  }
  return h.slice(0,-1);
 }
 const hull=chain(pts).concat(chain([...pts].reverse()));
 return hull.length>=3&&hull.every((a,i)=>{
  let b=hull[(i+1)%hull.length];
  return cross(a,b,[p.x,p.y])>.025*Math.hypot(b[0]-a[0],b[1]-a[1]);
 });
}

function bases(p,list){
 return list.filter(q=>q.z===p.z-1&&contact(p,q).length);
}
function problem(list,limit=half){
 for(const p of list){
  if(p.z>=5)return '最多搭建五层';
  if(corners(p).flat().some(v=>Math.abs(v)>limit+1e-6))return '积木超出底板';
  if(list.some(q=>p!==q&&p.z===q.z&&contact(p,q).length))return '同层积木重叠';
  if(p.z){
   const below=bases(p,list);
   if(below.length>4)return '支撑块不能超过四块';
   if(!supported(p,below))return '支撑不足，请先移开上层积木';
  }
 }
 return '';
}
function warning(list){
 for(const p of list){
  for(const q of bases(p,list)){
   const pts=contact(p,q);
   if(pts.reduce((s,a,i)=>s+cross([0,0],a,pts[(i+1)%pts.length]),0)<.1-1e-9)return '支撑接触面积不足 5%';
   if(p.color===q.color)return '同色叠放，复检可能受影响';
  }
  if(list.some(q=>p!==q&&p.z===q.z&&p.color===q.color&&closePair(p,q)))return '检查同色接触';
 }
 return '';
}

function closePair(p,q){
 return [p.a,p.a+90,q.a,q.a+90].every(angle=>{
  const axis=([x,y])=>x*Math.cos(rad(angle))+y*Math.sin(rad(angle));
  const a=corners(p).map(axis),b=corners(q).map(axis);
  return Math.max(...a)+.02>=Math.min(...b)&&Math.max(...b)+.02>=Math.min(...a);
 });
}
