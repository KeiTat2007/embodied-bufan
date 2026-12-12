let camera={a:.59,pitch:rad(34),zoom:1,x:0,y:0,view:'home'},animation;
function changeCamera(next,smooth=true){
 cancelAnimationFrame(animation);
 if(!smooth||matchMedia('(prefers-reduced-motion: reduce)').matches){camera=next;render();return}
 const from=camera,t0=performance.now(),delta=next.a-from.a;
 function tick(t){
  const k=1-Math.pow(1-Math.min(1,(t-t0)/225),3);
  camera={...next,a:from.a+Math.atan2(Math.sin(delta),Math.cos(delta))*k};
  for(const key of ['pitch','zoom','x','y'])camera[key]=from[key]+(next[key]-from[key])*k;
  render();if(k<1)animation=requestAnimationFrame(tick);
 }
 animation=requestAnimationFrame(tick);
}
function cameraHome(smooth=true,view='home'){
 const [a,pitch]={home:[.59,34],topview:[0,90],front:[0,0],side:[Math.PI/2,0]}[view];
 changeCamera({a,pitch:rad(pitch),zoom:1,x:0,y:0,view},smooth);
}
function zoom(k){changeCamera({...camera,zoom:Math.min(3,Math.max(.45,k*camera.zoom))},false)}
function focusBlock(){
 const p=current();if(!p)return;
 const [x,y]=project(p.x,p.y,p.z+.5),factor=1.7/camera.zoom;
 changeCamera({...camera,zoom:1.7,x:(w/2+camera.x-x)*factor,y:(h/2-9+camera.y-y)*factor});
}
for(const id of ['home','front','side','topview'])$(id).onclick=()=>cameraHome(true,id);
$('compass').onclick=e=>{const v=e.target.closest('[data-view]');if(v)cameraHome(true,v.dataset.view)};
$('fit').onclick=()=>changeCamera({...camera,zoom:1,x:0,y:0});
$('focus').onclick=focusBlock;
$('in').onclick=()=>zoom(1.16);$('out').onclick=()=>zoom(1/1.16);
board.onwheel=e=>{e.preventDefault();zoom(Math.exp(-e.deltaY*.0015))};
board.oncontextmenu=e=>e.preventDefault();
function inverse(e,z){
 const rect=board.getBoundingClientRect();
 const u=(e.clientX-rect.left-cx)/s,v=((e.clientY-rect.top-cy)/s+z*rise)/tilt;
 return {x:ca*u+sa*v,y:-sa*u+ca*v};
}
