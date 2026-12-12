let timer;
function showStep(step){
 const seq=order(model.list);
 preview.step=Math.max(0,Math.min(step,seq.length));
 const p=seq[preview.step-1];selected=p?.uid;
 $('seek').max=seq.length;$('seek').value=preview.step;
 $('caption').textContent='虚拟预览 '+preview.step+'/'+seq.length+(p?' · '+ids.get(p.uid)+' ← '+(bases(p,seq).map(q=>ids.get(q.uid)).join(' + ')||'底板'):'');
 if(preview.step===seq.length)pause();
 refresh();
}
function pause(){clearInterval(timer);timer=null;$('pause').textContent='播放'}
function play(){
 if(!preview)preview={step:0,original:selected};
 pause();
 if(!preview.step||preview.step===model.list.length)showStep(1);
 if(preview.step===model.list.length)return;
 $('pause').textContent='暂停';
 timer=setInterval(()=>showStep(preview.step+1),1200/Number($('speed').value));
}
function stopPreview(){
 if(!preview)return;
 pause();selected=preview.original;preview=null;refresh();
}
$('play').onclick=play;$('pause').onclick=()=>timer?pause():play();
$('prev').onclick=()=>{pause();showStep(preview.step-1)};
$('next').onclick=()=>{pause();showStep(preview.step+1)};
$('seek').oninput=e=>{pause();showStep(+e.target.value)};
$('speed').onchange=()=>{if(timer)play()};
$('exit').onclick=stopPreview;
