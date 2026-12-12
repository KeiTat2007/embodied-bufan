const storageKey='block-lab.3.design';
function restore(){
 try{
  const cached=localStorage.getItem(storageKey);
  if(cached)return decode(JSON.parse(cached));
 }catch{notify('无法恢复缓存，已打开照片示例')}
 return {name:'照片示例',list:presets['照片示例']()};
}
function persist(){
 try{
  localStorage.setItem(storageKey,JSON.stringify(serialize(model.list,model.name)));
  $('saved').textContent='✓ 已保存到本机';
 }catch{$('saved').textContent='请手动导出';notify('无法自动保存，请导出 JSON')}
}
function download(blob,ext){
 const a=document.createElement('a');
 a.download=(model.name.trim().replace(/[\\/:*?"<>|]/g,'-')||'block-layout')+'.'+ext;
 a.href=URL.createObjectURL(blob);a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}
function exportLayout(){
 const blocked=problem(model.list,baseFormat.board[0]/2);
 modal('导出方案','<button id="wideExport" class="primary">保存 8×8 作品</button>'+
  '<p>保留完整桌面，可重新导入本网页。当前团队 Harness 只读取 5×5。</p><hr>'+
  '<button id="legacyExport" '+(blocked?'disabled':'')+'>导出 5×5 机器人布局 · V3</button>'+
  '<p>'+(blocked?'有积木超出中心 5×5 区域。请按紫色虚线调整，再导出机器人布局。':'使用中心 5×5 区域，保留积木的位置、大小和角度。')+'</p>');
 if(blocked){$('legacyArea').classList.add('active');render()}
 $('wideExport').onclick=()=>saveLayout(false);
 $('legacyExport').onclick=()=>saveLayout(true);
}
function saveLayout(legacy){
 try{
  const data=serialize(model.list,model.name,legacy);
  decode(data);$('modal').close();
  download(new Blob([JSON.stringify(data,null,2)+'\n'],{type:'application/json'}),'json');
 }catch(e){notify(e.message)}
}
async function loadFile(file){
 if(!file)return;
 try{
  if(file.size>1024*1024)throw Error('布局文件过大');
  const data=decode(JSON.parse((await file.text()).replace(/^\uFEFF/,'')));
  replaceModel(data);notify('已导入 '+data.list.length+' 块积木，可撤销');
 }catch(e){notify('导入失败 · '+e.message)}
}
function exportPNG(){
 const view=$('board').cloneNode(true);
 view.querySelectorAll('[data-guide]').forEach(n=>n.remove());
 view.setAttribute('width',w);view.setAttribute('height',h);
 const img=new Image(),canvas=document.createElement('canvas');
 canvas.width=w*2;canvas.height=h*2;
 img.onload=()=>{
  const ctx=canvas.getContext('2d');
  ctx.fillStyle='#eff2fc';ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.drawImage(img,0,0,canvas.width,canvas.height);
  canvas.toBlob(blob=>blob?download(blob,'png'):notify('导出失败'));
 };
 img.onerror=()=>notify('渲染失败，请重试');
 img.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(view));
}
