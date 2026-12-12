function modal(title,html){
 $('title').textContent=title;$('body').innerHTML=html;$('modal').showModal();
}
$('close').onclick=()=>$('modal').close();
$('help').onclick=()=>modal('操作指南',
 '从仓库拖出积木，拖回仓库可删除。拖到另一块顶面可堆叠，蓝色圆点可拖动旋转。<br>拖空白处或按右键环绕，滚轮缩放，中键平移，双击积木聚焦。正视和侧视用于观察。<hr>1–5 添加白、黄、红、绿、黑<br>方向键移动，Shift + 方向键微调<br>按住 Shift 拖动临时关闭磁吸<br>R / Shift + R 旋转 ±15°，F 聚焦<br>Delete 删除，Ctrl + D 复制<br>Ctrl + Z 撤销，Ctrl + Shift + Z 重做<br>Ctrl + S 导出，空格播放或暂停，Esc 退出');
function gallery(names){
 return names.map(k=>'<button data-preset="'+k+'">'+thumbnail(presets[k]())+k+'</button>').join('');
}
$('quick').innerHTML=gallery(['照片示例','双柱搭桥','双塔城堡','三层阶梯']);
$('presets').onclick=()=>modal('选择造型','<div class="gallery">'+gallery(Object.keys(presets))+'</div>');
document.addEventListener('click',e=>{
 const k=e.target.closest('[data-preset]')?.dataset.preset;
 if(!k)return;
 $('modal').close();replaceModel({list:presets[k](),name:k==='官方 V3 示例'?example.name:k});
});
for(const c of colors){
 const el=document.createElement('div');el.className='slot';el.id=c;
 el.innerHTML=icon(c)+'<strong>'+palette[c][0]+'色</strong><button class="minus" aria-label="减少'+c+'">−</button><span></span><button class="plus" aria-label="添加'+c+'">＋</button>';
 $('inventory').append(el);
 el.querySelector('.plus').onclick=()=>add(c);
 el.querySelector('.minus').onclick=()=>remove(order(model.list).filter(p=>p.color===c).at(-1).uid);
 el.querySelector('svg').onpointerdown=e=>{
  if(e.button!==0)return;
  if(count(c)===2)return notify('该颜色已有两块');
  begin(e,'new',cube(c));
 };
}
$('name').oninput=e=>{const v=e.target.value;if([...v].length>80)e.target.value=[...v].slice(0,80).join('')};
$('name').onchange=e=>commit(model.list,selected,e.target.value);
$('undo').onclick=()=>back(past,future);$('redo').onclick=()=>back(future,past);
$('steps').onclick=e=>{const el=e.target.closest('button');if(el)select(+el.dataset.uid)};
$('remove').onclick=()=>remove(selected);
$('copy').onclick=()=>add(current().color,current().a);
$('clear').onclick=()=>commit([],undefined);
$('all').onclick=()=>{
 if(!model.list.length){
  const full=presets['十块全家福']();
  return commit(full,full.at(-1).uid);
 }
 let list=model.list;
 for(const c of colors)for(let i=count(c);i<2;i++){
  const p=freeBlock(c,list);
  if(!p){
   if(confirm('空位不足，是否将十块积木重新摊开？'))commit(presets['十块全家福'](),null);
   return;
  }
  list=[...list,p];
 }
 commit(list,list.at(-1).uid);
};
$('spread').onclick=()=>commit(spread(model.list));
$('snap').onclick=()=>{snap=!snap;refresh()};
$('legacyArea').onclick=()=>{$('legacyArea').classList.toggle('active');render()};
$('grid').onclick=()=>{grid=!grid;refresh()};
$('angles').onclick=e=>{
 if(e.target.tagName!=='BUTTON')return;
 const a=parseInt(e.target.textContent.replace('−','-'));
 angleTo(a?current().a+a:0);
};
$('degrees').onchange=e=>{angleTo(Number(e.target.value));refresh()};
$('yaw').oninput=e=>{
 const p={...current(),a:+e.target.value};
 ghost={p,error:problem(withBlock(p))};$('degrees').value=p.a;
 hint(ghost.error||'松手应用 '+p.a+'°');render();
};
$('yaw').onchange=e=>{ghost=null;angleTo(+e.target.value);refresh()};
$('save').onclick=exportLayout;$('png').onclick=exportPNG;
$('load').onclick=()=>$('file').click();
$('file').onchange=e=>{loadFile(e.target.files[0]);e.target.value=''};
window.ondragover=e=>e.preventDefault();
window.ondrop=e=>{e.preventDefault();if(!drag)loadFile(e.dataTransfer.files[0])};
document.onkeydown=e=>{
 if($('modal').open)return;
 if(e.key==='Escape'){finish(null,true);stopPreview();return}
 if(['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName))return;
 const k=e.key.toLowerCase(),ctrl=e.ctrlKey||e.metaKey;
 if(drag)return;
 if(k===' '&&model.list.length){e.preventDefault();if(timer)pause();else play();return}
 if(preview)return;
 if(ctrl){
  if(!['s','d','z'].includes(k))return;
  e.preventDefault();
  if(k==='s')exportLayout();
  if(k==='d'&&current())$('copy').click();
  if(k==='z')$(e.shiftKey?'redo':'undo').click();
  return;
 }
 if(/^[1-5]$/.test(k))return add(colors[+k-1]);
 const p=current();if(!p)return;
 if(k==='r')angleTo(p.a+(e.shiftKey?-15:15));
 if(k==='delete')remove(selected);
 if(k==='f')focusBlock();
 const dir={ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]}[e.key];
 if(dir){
  e.preventDefault();const [x,y]=dir,d=e.shiftKey?.01:.05;
  edit({...p,x:round(p.x+d*(ca*x+sa*y)),y:round(p.y+d*(ca*y-sa*x))});
 }
};
new ResizeObserver(render).observe(board);
refresh();persist();
