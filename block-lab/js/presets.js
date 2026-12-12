// Frozen data from the team's V3 example. Embedded for offline file:// use.
const example={"format":"block-lab/3","units":"cube-side","origin":"board center at surface","axes":["right in default top view","down in default top view","up"],"angle":"clockwise from +x toward +y in degrees","board":[5,5],"name":"示例：双块搭桥 + 同色叠放","steps":[{"step":1,"id":"white-1","color":"white","center":[-1.5,1,0.5],"yawDeg":0,"layer":1,"supports":[]},{"step":2,"id":"green-1","color":"green","center":[0,0,0.5],"yawDeg":0,"layer":1,"supports":[]},{"step":3,"id":"black-1","color":"black","center":[1.5,0,0.5],"yawDeg":0,"layer":1,"supports":[]},{"step":4,"id":"yellow-1","color":"yellow","center":[-1.5,-1,0.5],"yawDeg":0,"layer":1,"supports":[]},{"step":5,"id":"red-1","color":"red","center":[0.75,0,1.5],"yawDeg":0,"layer":2,"supports":["green-1","black-1"]},{"step":6,"id":"yellow-2","color":"yellow","center":[-1.5,1,1.5],"yawDeg":30,"layer":2,"supports":["white-1"]},{"step":7,"id":"red-2","color":"red","center":[0.75,0,2.5],"yawDeg":0,"layer":3,"supports":["red-1"]}]};
// Keep four positions in the back row so ten successive additions fit.
const slots=[[0,0],[-1.35,0],[1.35,0],[0,1.4],[-1.4,1.4],[1.4,1.4],
 [-.62,-1.4],[.62,-1.4],[-1.86,-1.4],[1.86,-1.4]];
function spread(list){
 const n=list.length,cols=n<3?n:n<=6?3:4,rows=Math.ceil(n/cols);
 return list.map((p,i)=>{
  const r=Math.floor(i/cols),len=Math.min(cols,n-r*cols);
  return {...p,x:round((i%cols-(len-1)/2)*(cols===4?1.24:1.42)),y:round((r-(rows-1)/2)*1.42),z:0,a:0};
 });
}
const presets={
 '空白画布':()=>[],
 '五色平铺':()=>spread(colors.map(c=>cube(c))),
 '照片示例':()=>[cube('white',-1.13,.85,0,4),cube('green',.36,-.18,0,-6),cube('black',1.58,-.14,0,3),cube('yellow',-1.32,.71,1,-27),cube('red',.96,-.16,1,14)],
 '双柱搭桥':()=>[cube('green',-.65),cube('black',.65),cube('red',0,0,1)],
 '双塔城堡':()=>['green','black','white','yellow','red','green'].map((c,i)=>cube(c,i%2?1:-1,0,Math.floor(i/2))),
 '三层阶梯':()=>[cube('red',-1.3),cube('green'),cube('black',1.3),cube('yellow',0,0,1),cube('white',1.3,0,1),cube('red',1.3,0,2)],
 '官方 V3 示例':()=>decode(example).list,
 '十块全家福':()=>spread([...colors,...colors].map(c=>cube(c)))
};
