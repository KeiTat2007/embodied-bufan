const palette={
 white:['白','#ffffff','#edf1f9','#c0cbdf'],yellow:['黄','#ffe377','#ffbf28','#e4920b'],
 red:['红','#ff8170','#ff5248','#d13436'],green:['绿','#68e7be','#1ec79b','#0b957b'],black:['黑','#525a70','#32394d','#151b2a']
};
const colors=Object.keys(palette);
const boardSize=8,half=boardSize/2;
const wideFormat='block-lab/3-8x8';
const baseFormat={"format":"block-lab/3","units":"cube-side","origin":"board center at surface","axes":["right in default top view","down in default top view","up"],"angle":"clockwise from +x toward +y in degrees","board":[5,5]};
let uid=0;
function cube(color,x=0,y=0,z=0,a=0){return {uid:++uid,color,x,y,z,a}}
const order=list=>[...list].sort((a,b)=>a.z-b.z);
const wrap=a=>((Math.round(a)+180)%360+360)%360-180;
function idsFor(list){
 const counts={};
 return new Map(order(list).map(p=>[p.uid,p.color+'-'+(counts[p.color]=(counts[p.color]||0)+1)]));
}
function serialize(list,name,legacy=false){
 const sorted=order(list),ids=idsFor(sorted);
 const header=legacy?baseFormat:{...baseFormat,format:wideFormat,board:[boardSize,boardSize]};
 return {...header,...(name?{name}:{}),steps:sorted.map((p,i)=>({
  step:i+1,id:ids.get(p.uid),color:p.color,center:[p.x,p.y,p.z+.5],
  yawDeg:p.a,layer:p.z+1,supports:bases(p,sorted).map(q=>ids.get(q.uid))
 }))};
}
function requireField(ok,message){if(!ok)throw Error(message)}
function decode(data){
 const v2=data?.format==='block-lab/2';
 const wide=data?.format===wideFormat;
 requireField(v2||wide||data?.format===baseFormat.format,'请导入 V2、V3 或 8×8 作品');
 const header=wide?{...baseFormat,board:[boardSize,boardSize]}:baseFormat;
 for(const key of Object.keys(baseFormat).slice(1))
  requireField(JSON.stringify(data[key])===JSON.stringify(header[key]),key+' 缺失或定义不符');
 requireField(Object.keys(data).every(k=>Object.hasOwn(baseFormat,k)||['name','steps'].includes(k)),'布局含未知字段');
 const name=data.name===undefined?'':data.name;
 requireField(typeof name==='string'&&[...name].length<=80,'作品名最多 80 字');
 const steps=data.steps,counts={},seen=new Map(),list=[];
 requireField(Array.isArray(steps)&&(v2?steps.length===5:steps.length<=10),'积木数量不符合协议');
 for(const [i,b] of steps.entries()){
  const check=(ok,what)=>requireField(ok,'第 '+(i+1)+' 步：'+what);
  check(b?.step===i+1,'step 必须从 1 连续编号');
  check(Object.keys(b).every(k=>['step','color','center','yawDeg','layer','supports',...(v2?[]:['id'])].includes(k)),'含未知字段');
  const c=b.color;
  check(colors.includes(c),'颜色无效');
  const n=counts[c]=(counts[c]||0)+1;
  check(n<=(v2?1:2),'超出该色库存');
  const id=v2?c:c+'-'+n;
  check(v2||b.id===id,'编号应为 '+id);
  check(Array.isArray(b.center)&&b.center.length===3&&b.center.every(Number.isFinite),'center 应为三个数值');
  const [x,y,h]=b.center;
  check(Number.isInteger(b.layer)&&b.layer>=1&&b.layer<=5&&h===b.layer-.5,'高度与层数不符');
  check(Number.isInteger(b.yawDeg)&&b.yawDeg>=-180&&b.yawDeg<180,'角度应为 −180 至 179 的整数');
  check(Array.isArray(b.supports)&&b.supports.every(k=>seen.has(k)&&seen.get(k).z===b.layer-2),'支撑编号应指向更早的相邻下层');
  const p=cube(c,x,y,b.layer-1,b.yawDeg);
  seen.set(id,p); list.push(p);
 }
 const error=problem(list,header.board[0]/2);requireField(!error,error);
 list.forEach((p,i)=>{
  const actual=bases(p,list),given=steps[i].supports;
  requireField(given.length===actual.length&&actual.every(q=>given.some(k=>seen.get(k)===q)),'第 '+(i+1)+' 步：支撑与几何接触不一致');
 });
 return {list,name};
}
