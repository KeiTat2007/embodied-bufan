const $=id=>document.getElementById(id);
let toast;
function notify(text){
 $('notice').textContent=text;$('notice').hidden=false;
 clearTimeout(toast);toast=setTimeout(()=>$('notice').hidden=true,2800);
}
const round=v=>Math.round(v*1e6)/1e6;
let model=restore(),selected=model.list.at(-1)?.uid;
let past=[],future=[],snap=true,grid=true,preview=null,drag=null,ghost=null,ids;
const current=()=>model.list.find(p=>p.uid===selected);
const count=c=>model.list.filter(p=>p.color===c).length;
const withBlock=(p,list=model.list)=>list.some(q=>q.uid===p.uid)?list.map(q=>p.uid===q.uid?p:q):[...list,p];
function commit(list,focus=selected,name=model.name){
 $('notice').hidden=true;
 const err=problem(list);
 if(err){notify(err);return false}
 if(list===model.list&&name===model.name)return true;
 past.push({model,selected});if(past.length>120)past.shift();
 future=[];model={list,name};selected=list.some(p=>p.uid===focus)?focus:list.at(-1)?.uid;
 persist();refresh();return true;
}
function back(from,to){
 if(!from.length)return;
 stopPreview();to.push({model,selected});({model,selected}=from.pop());
 persist();refresh();
}
function replaceModel(data){
 stopPreview();cameraHome(false);commit(data.list,data.list.at(-1)?.uid,data.name);
}
function freeBlock(color,list,a=0){
 const p=cube(color,0,0,0,a);
 const candidates=[...slots];
 const limit=(half-.5)*10;
 for(let i=-limit;i<=limit;i++)for(let j=-limit;j<=limit;j++)candidates.push([i/10,j/10]);
 for(const [x,y] of candidates){
  p.x=x;p.y=y;
  if(corners(p).flat().some(t=>Math.abs(t)>half+1e-6))continue;
  if(!list.some(q=>!q.z&&contact(p,q).length)&&!problem([...list,p]))return p;
 }
}
function add(color,a=0){
 if(count(color)>=2)return notify('该颜色已有两块');
 const p=freeBlock(color,model.list,a);
 if(!p)return notify('底板空间不足，试试摊开或拖到积木顶面');
 commit([...model.list,p],p.uid);
}
function remove(uid){
 let list=model.list.filter(p=>p.uid!==uid);
 if(list.length===model.list.length)return;
 for(let z=1;z<5;z++)list=list.filter(p=>p.z!==z||supported(p,bases(p,list)));
 const n=model.list.length-list.length-1;
 if(n&&!confirm('删除后有 '+n+' 块失去支撑，是否一起移除？可撤销。'))return;
 commit(list,list.some(p=>p.uid===selected)?selected:list.at(-1)?.uid);
}
function edit(p){
 if(!p||preview!==null)return;
 const err=problem(withBlock(p));
 if(err){notify(err);refresh();return}
 commit(withBlock(p));
}
function angleTo(a){
 const p=current();
 if(p&&Number.isFinite(a)&&p.a!==wrap(a))edit({...p,a:wrap(a)});
}
function select(uid){selected=uid;refresh()}
function icon(c){
 const [,t,l,r]=palette[c];
 return '<svg class="sample" viewBox="0 0 36 39" stroke="#24345720" stroke-linejoin="round"><path fill="'+t+'" d="M18 1 35 10 18 20 1 10Z"/><path fill="'+l+'" d="M1 10 18 20V38L1 28Z"/><path fill="'+r+'" d="M35 10 18 20V38L35 28Z"/></svg>';
}
function refresh(){
 const list=order(model.list),p=current(),busy=preview!==null;
 ids=idsFor(list);
 $('name').value=model.name;
 $('undo').disabled=!past.length;$('redo').disabled=!future.length;
 $('amount').textContent=list.length+' / 10';
 $('levels').textContent=Math.max(0,...list.map(p=>p.z+1))+' 层';
 $('all').disabled=list.length===10;
 for(const k of ['clear','spread','play'])$(k).disabled=!list.length;
 $('focus').disabled=!p;
 for(const c of colors){
  const slot=$(c),n=count(c);
  slot.querySelector('span').textContent=n;
  slot.querySelector('.minus').disabled=!n;
  slot.querySelector('.plus').disabled=n===2;
 }
 $('steps').innerHTML=list.map((q,i)=>'<button class="step '+(selected===q.uid?'active':'')+'" data-uid="'+q.uid+'"><small>'+String(i+1).padStart(2,'0')+'</small>'+icon(q.color)+ids.get(q.uid)+'<span>'+(q.z+1)+' 层　'+q.a+'°</span></button>').join('')||'<p>从仓库添加第一块积木</p>';
 const activeRow=$('steps').querySelector('.active');
 if(activeRow){
  const area=$('steps').getBoundingClientRect(),row=activeRow.getBoundingClientRect();
  if(row.bottom>area.bottom)$('steps').scrollTop+=row.bottom-area.bottom;
  if(row.top<area.top)$('steps').scrollTop+=row.top-area.top;
 }
 $('props').hidden=!p;$('empty').hidden=!!p;
 $('current').textContent=ids.get(selected)||'未选中';
 if(p){
  $('pos').textContent='X '+p.x.toFixed(2)+'　Y '+p.y.toFixed(2)+'　Z '+(p.z+.5);
  $('support').textContent='支撑 · '+(bases(p,list).map(q=>ids.get(q.uid)).join(' + ')||'底板');
  $('degrees').value=$('yaw').value=p.a;
  $('copy').disabled=count(p.color)===2;
 }
 for(const k of ['stock','panel','tray','name','load','undo','redo'])$(k).inert=busy;
 $('tray').hidden=busy;$('timeline').hidden=!busy;
 $('snap').classList.toggle('active',snap);$('grid').classList.toggle('active',grid);
 const warn=warning(list);
 $('state').textContent='8 × 8　·　'+list.length+' 块　·　'+(warn?'△ '+warn:'✓ 布局格式正常');
 $('state').style.color=warn?'#aa6000':'';
 hint();render();
}
function hint(text){$('hint').textContent=text||'拖动空白处旋转视角 · 滚轮缩放 · 双击聚焦'}
