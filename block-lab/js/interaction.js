function landing(e,p){
 const rest=model.list.filter(q=>q.uid!==p.uid);
 let failed;
 for(let z=Math.max(0,...rest.map(q=>q.z+1));z>=0;z--){
  const pos=inverse(e,z),below=rest.filter(q=>q.z===z-1);
  const anchors=below.map(q=>[q.x,q.y]);
  for(let i=0;i<below.length;i++)for(let j=0;j<i;j++){
   const a=below[i],b=below[j];anchors.push([(a.x+b.x)/2,(a.y+b.y)/2]);
  }
  const candidates=[];
  if(snap&&!e.shiftKey){
   for(const [x,y] of anchors)if(Math.hypot(pos.x-x,pos.y-y)<.15)candidates.push({x,y});
   const near=(v,k)=>{
    const values=[Math.round(v*2)/2];
    for(const q of rest.filter(q=>q.z===z||q.z===z-1)){
     const ext=a=>(Math.abs(Math.sin(rad(a)))+Math.abs(Math.cos(rad(a))))/2;
     const delta=ext(q.a)+ext(p.a);
     values.push(q[k],q[k]+.5,q[k]-.5,q[k]+delta,q[k]-delta);
    }
    const n=values.sort((a,b)=>Math.abs(v-a)-Math.abs(v-b))[0];
    return Math.abs(v-n)<.086?n:v;
   };
   candidates.push({x:near(pos.x,'x'),y:near(pos.y,'y')});
  }
  candidates.push(pos);
  for(const t of candidates){
   const q={...p,x:round(t.x),y:round(t.y),z};
   if(z&&!bases(q,rest).length)continue;
   const list=withBlock(q),error=problem(list);
   const result={p:q,error,snapped:t.x!==pos.x||t.y!==pos.y,warn:!error&&warning(list)};
   if(!error)return result;
   if(!failed||!z)failed=result;
  }
 }
 return failed;
}
function begin(e,type,p){
 if(drag)return;
 cancelAnimationFrame(animation);
 drag={type,p,source:e.currentTarget,id:e.pointerId,x:e.clientX,y:e.clientY,cam:camera};
 e.currentTarget.setPointerCapture(e.pointerId);
}
board.onpointerdown=e=>{
 if(drag)return;
 const el=e.target.closest('[data-id]');
 if(e.button===1)return begin(e,'pan');
 if(e.button===2||preview)return begin(e,'orbit');
 if(e.target.closest('[data-ring]')){
  if(tilt<.1)return notify('请切换到立体或俯视后旋转');
  return begin(e,'ring',current());
 }
 if(!el)return begin(e,'orbit');
 const p=model.list.find(p=>p.uid===+el.dataset.id);select(p.uid);begin(e,'move',p);
};
function dragMove(e){
 if(!drag||drag.id!==e.pointerId)return;
 const d=drag,dx=e.clientX-d.x,dy=e.clientY-d.y;
 if(!d.moved&&Math.hypot(dx,dy)<4)return;
 d.moved=true;board.classList.add('drag');
 if(d.type==='pan')return changeCamera({...d.cam,x:d.cam.x+dx,y:d.cam.y+dy},false);
 if(d.type==='orbit')return changeCamera({...d.cam,view:'',a:d.cam.a-dx*2*Math.PI/Math.max(w,440),pitch:Math.min(Math.PI/2,Math.max(rad(7),d.cam.pitch+dy*Math.PI/h))},false);
 if(tilt<.1){hint('请切换到立体或俯视后摆放');return}
 $('stock').classList.toggle('over',d.type==='move'&&inBox(e,$('stock')));
 if(d.type==='ring'){
  const q=inverse(e,d.p.z+1.02);
  let a=wrap(Math.atan2(q.y-d.p.y,q.x-d.p.x)*180/Math.PI);
  if(snap&&!e.shiftKey&&Math.abs(a-Math.round(a/15)*15)<3)a=wrap(Math.round(a/15)*15);
  const p={...d.p,a};ghost={p,error:problem(withBlock(p))};
 }else ghost=landing(e,d.p);
 const g=ghost;
 hint(g.error||((g.snapped?'已吸附 · ':'')+'第 '+(g.p.z+1)+' 层 · '+g.p.a+'° · '+(g.warn||'松手放置')));
 render();
}
function inBox(e,el){
 const r=el.getBoundingClientRect();
 return e.clientX>=r.left&&e.clientX<=r.right&&e.clientY>=r.top&&e.clientY<=r.bottom;
}
// The SVG is repainted after selection. Match taps by block identity, not DOM node.
let lastTap;
function finish(e,abort=false){
 if(!drag||e&&drag.id!==e.pointerId)return;
 const d=drag,g=ghost;drag=ghost=null;
 board.classList.remove('drag');$('stock').classList.remove('over');
 if(!abort&&d.type==='move'&&!d.moved){
  const now=performance.now();
  if(lastTap?.id===d.p.uid&&now-lastTap.time<380){
   lastTap=null;focusBlock();
  }else lastTap={id:d.p.uid,time:now};
  return;
 }
 lastTap=null;
 if(!abort){
  if(d.type==='new'&&!d.moved)return add(d.p.color);
  if(d.type==='move'&&d.moved&&inBox(e,$('stock'))){refresh();return remove(d.p.uid)}
  if(g&&(d.type==='ring'||inBox(e,board))){
   if(!g.error)return commit(withBlock(g.p),g.p.uid);
   notify(g.error);
  }
 }
 render();hint();
}
window.addEventListener('pointermove',dragMove);
window.addEventListener('pointerup',e=>finish(e));
window.addEventListener('pointercancel',e=>finish(e,true));
window.addEventListener('blur',()=>finish(null,true));
