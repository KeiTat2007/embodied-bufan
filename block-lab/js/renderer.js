let w,h,s,ca,sa,tilt,rise,cx,cy;
const board=$('board');
function project(x,y,z){
 return [cx+s*(x*ca-y*sa),cy+s*((x*sa+y*ca)*tilt-z*rise)];
}
function polygon(pts,fill,stroke=fill,width=.8){
 return '<polygon points="'+pts.join(' ')+'" fill="'+fill+'" stroke="'+stroke+'" stroke-width="'+width+'" stroke-linejoin="round"/>';
}
const plane=(p,z,d=.5)=>corners(p,d).map(([x,y])=>project(x,y,z));
const tile={x:0,y:0,a:0,z:0};
function solid(p,d,height,pal){
 const a=plane(p,p.z,d),b=plane(p,p.z+height,d);
 let walls='';
 for(let i=0;i<4;i++){
  const j=(i+1)%4;
  if(a[i][0]>a[j][0]+.001){
   const pts=[a[i],a[j],b[j],b[i]];
   walls+=polygon(pts,pal[(a[i][0]+a[j][0])/2<project(p.x,p.y,0)[0]?1:2]);
   walls+=polygon(pts,'url(#shade)','#15214318',1);
  }
 }
 return walls+polygon(b,pal[0],p.color==='white'?'#adbad2':pal[0])+polygon(b,'url(#light)','#ffffff55',1);
}
function ring(p,r=.77){
 return Array.from({length:84},(_,i)=>{
  const a=i*Math.PI/42;
  return project(p.x+Math.cos(a)*r,p.y+Math.sin(a)*r,p.z+1.02);
 });
}
function render(){
 w=board.clientWidth;h=board.clientHeight;
 ca=Math.cos(camera.a);sa=Math.sin(camera.a);tilt=Math.sin(camera.pitch);rise=Math.cos(camera.pitch);
 const radius=(half+.13)*(Math.abs(ca)+Math.abs(sa));
 const back=Math.max(radius*tilt,...model.list.map(p=>(p.z+1)*rise+(-p.x*sa-p.y*ca+.71)*tilt));
 const front=radius*tilt+.22*rise;
 s=camera.zoom*Math.min((w-36)/(2*radius+.14),(h-174)/(back+front));
 cx=w/2+camera.x;cy=h/2-9+(back-front)*s/2+camera.y;
 $('fit').textContent=Math.round(camera.zoom*100)+'%';
 for(const k of ['home','front','side','topview'])$(k).classList.toggle('active',camera.view===k);
 let html='<defs><linearGradient id="shade" x2="0%" y2="100%"><stop stop-color="white" stop-opacity=".06"/><stop offset="1" stop-color="#131748" stop-opacity=".11"/></linearGradient><linearGradient id="light" x2="100%" y2="100%"><stop stop-color="white" stop-opacity=".25"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient><filter id="shadow" x="-50%" y="-100%" width="200%" height="300%"><feGaussianBlur stdDeviation="10"/></filter></defs>';
 html+='<g filter="url(#shadow)" opacity=".21">'+polygon(plane({...tile,y:.09},-.36,half+.04),'#26356d')+'</g>';
 html+=solid({...tile,z:-.2},half+.1,.2,['#dde3f2','#c3cce2','#a6b2ce']);
 html+='<g data-floor="1">'+polygon(plane(tile,0,half),'#f9fbff','#c6d0e4');
 if(grid)for(let i=1-half;i<half;i++){
  for(const pts of [[[i,-half],[i,half]],[[-half,i],[half,i]]])
   html+='<polyline stroke="#dce3f1" points="'+pts.map(([x,y])=>project(x,y,0)).join(' ')+'"/>';
 }
 if($('legacyArea').classList.contains('active'))
  html+='<g data-guide="1" stroke-dasharray="6 5">'+polygon(plane(tile,0,baseFormat.board[0]/2),'#5641df08','#7969d5',1.6)+'</g>';
 html+='</g>';
 const seq=order(model.list).slice(0,preview?.step??10);
 const list=ghost?withBlock(ghost.p,seq):seq,active=list.find(p=>p.uid===selected);
 const supports=active?bases(active,list):[];
 const accent=ghost?(ghost.error?'#e33345':ghost.warn?'#d88a0b':ghost.snapped?'#2370fd':'#079d74'):'#5846ed';
 for(const p of list.filter(p=>!p.z||p===ghost?.p)){
  html+='<g pointer-events="none" opacity=".18">'+polygon(plane({...p,x:p.x+.035,y:p.y+.035},0,.525),p===ghost?.p?accent:'#647095')+'</g>';
 }
 const distance=p=>p.x*sa+p.y*ca;
 list.sort((a,b)=>a.z-b.z||distance(a)-distance(b));
 for(const p of list){
  const moving=ghost?.p===p;
  html+='<g data-id="'+p.uid+'" opacity="'+(moving?.64:1)+'">'+solid(p,.497,.995,palette[p.color].slice(1));
  if(p===active||moving||preview&&supports.includes(p))
   html+='<g data-guide="1">'+polygon(plane(p,p.z+1,.497),'none',p===active||moving?accent:'#12b195',2.6)+'</g>';
  html+='</g>';
 }
 if(active&&!preview&&!ghost){
  const p=active,[x,y]=project(p.x,p.y,p.z+1),ay=Math.max(77,y-s*.77*tilt-20);
  const a=rad(p.a),[tx,ty]=project(p.x+.77*Math.cos(a),p.y+.77*Math.sin(a),p.z+1.02);
  html+='<g data-guide="1">'+polygon(ring(p),'none','#6652eb88',1.5)+
  '<circle data-ring="1" cx="'+tx+'" cy="'+ty+'" r="8" stroke="white" stroke-width="3" fill="#6049ec"/>'+
  '<g pointer-events="none" transform="translate('+x+' '+ay+')"><rect x="-35" y="-12" width="70" height="23" rx="8" fill="#5641df"/><text text-anchor="middle" y="4" fill="white" font-family="Arial" font-weight="bold" font-size="12">'+ids.get(p.uid)+'</text></g></g>';
 }
 board.innerHTML=html;
 const axes=[[ca,sa*tilt,'X','#de5065','side'],[-sa,ca*tilt,'Y','#119e78','front'],[0,-rise,'Z','#5649eb','topview']];
 $('compass').innerHTML='<svg width="88" viewBox="-44 -44 88 88">'+axes.map(([x,y,l,c,v])=>
 '<g data-view="'+v+'"><path d="M0 0L'+x*30+' '+y*30+'" stroke="'+c+'" stroke-width="2"/><circle cx="'+x*30+'" cy="'+y*30+'" r="10" fill="'+c+'"/><text x="'+x*30+'" y="'+(y*30+4)+'" fill="white" font-size="11" font-weight="bold" text-anchor="middle">'+l+'</text></g>').join('')+'</svg>';
}
function thumbnail(list){
 const draw=order(list).sort((a,b)=>a.z-b.z||a.x+a.y-b.x-b.y);
 return '<svg class="thumb" viewBox="0 -18 100 86"><path d="M4 40 50 18 96 40 50 63Z" fill="#e0e5f5"/>'+draw.map(p=>{
  const [x,y]=[50+11*(p.x-p.y),40+5*(p.x+p.y)-13*p.z];
  return '<g transform="translate('+x+' '+y+') scale(.59) translate(-18 -37)">'+icon(p.color).replace(/^<svg[^>]+>|<\/svg>$/g,'')+'</g>';
 }).join('')+'</svg>';
}
