/* Block Lab · 小卓 | Standalone procedural face renderer. No hardware access.
   draw(context2D, faceId, phase) draws one full frame. Phase is cyclic, 0..1. */
const BlockFaces = (() => {
  'use strict';
  const list = [
    ['idle',   '等你呀', '待命', '准备接收新图纸，眨眨眼，等你开始。', 4],
    ['search', '找积木', '寻找', '视线左右扫过桌面，寻找下一块积木。', 4],
    ['think',  '想一想', '思考', '抬眼看向三块积木，想想先搭哪一块。', 3],
    ['focus',  '瞄准中', '专注', '收起笑容，目光下移，专心对准落点。', 3],
    ['done',   '搭好啦', '庆祝', '最后一块也复检通过，笑着撒一把彩色积木。', 2.4],
    ['help',   '帮帮我', '求助', '看不清积木时歪一下头，等你帮忙指出位置。', 3.2],
    ['pause',  '停一下', '暂停', '需要停下检查时，亮起琥珀色的暂停符号。', 3],
    ['love',   '喜欢你', '比心', '收到夸奖，两颗爱心一前一后地跳动。', 2.4],
    ['sleep',  '打个盹', '休息', '收工后闭上眼，跟着呼吸轻轻起伏。', 4]
  ].map(([id,name,label,hint,seconds],i)=>({id,name,label,hint,seconds,key:i+1}));
  const TAU=2*Math.PI, {sin,cos,abs,pow}=Math;
  const aqua=['#edffff','#81fffb','#42ceff','#6076ff'];
  const amber=['#fff4bc','#ffd55e','#ff8c31','#f65354'];
  const rose=['#fff1ef','#ffa2bc','#ff557e','#ee3688'];
  const bricks=[['#e3dfff','#a898ff','#7356fa'],['#fff2ad','#ffce53','#ff922a'],['#afffee','#45eac2','#0caf9e'],['#ffd6cc','#ff8672','#fc4d69']];
  function draw(ctx,id='idle',phase=0,options={}) {
    const w=ctx.canvas.width, h=ctx.canvas.height, size=Math.min(w,h);
    const u=phase-Math.floor(phase), t=u*TAU;
    ctx.save(); ctx.setTransform(1,0,0,1,0,0);
    if(options.overlay)ctx.clearRect(0,0,w,h);
    else {ctx.fillStyle='#000000';ctx.fillRect(0,0,w,h);}
    // 480 × 480 方屏。相机从上缘探入，表情的可见部分从约第 148 行开始。
    ctx.translate(w/2,h/2+size*69/480);ctx.scale(size*.96/480,size*.84/480);
    ctx.lineJoin='round';ctx.lineCap='round';
    function group(x,y,a,sx,sy,fn){
      ctx.save();ctx.translate(x,y);ctx.rotate(a);ctx.scale(sx,sy);fn();ctx.restore();
    }
    function fill(c){ctx.fillStyle=c;ctx.fill()}
    function stroke(c,l){ctx.strokeStyle=c;ctx.lineWidth=l;ctx.stroke()}
    function shape(d,c,l=0){
      ctx.beginPath();
      for (const cmd of d) {
        if(cmd.length===0)ctx.closePath();
        else if(cmd.length===2)ctx.lineTo(...cmd);
        else if(cmd.length===4)ctx.quadraticCurveTo(...cmd);
        else ctx.bezierCurveTo(...cmd);
      }
      if(l)stroke(c,l);else fill(c);
    }
    function box(x,y,b,d,r,c){
      const x0=x-b/2,y0=y-d/2;
      r=Math.min(r,b/2,d/2);
      ctx.beginPath();
      ctx.moveTo(x0+r,y0);
      ctx.arcTo(x0+b,y0,x0+b,y0+d,r);
      ctx.arcTo(x0+b,y0+d,x0,y0+d,r);
      ctx.arcTo(x0,y0+d,x0,y0,r);
      ctx.arcTo(x0,y0,x0+b,y0,r);
      ctx.closePath();fill(c);
    }
    function oval(x,y,rx,ry,c,l=0){
      ctx.beginPath();ctx.ellipse(x,y,rx,ry,0,0,TAU);if(l)stroke(c,l);else fill(c);
    }
    function grad(a,b,colors) {
      const g=ctx.createLinearGradient(0,a,0,b);
      colors.forEach((c,i)=>g.addColorStop(i/(colors.length-1),c));return g;
    }
    function halo(x,y,r,col){
      const g=ctx.createRadialGradient(x,y,0,x,y,r);
      g.addColorStop(0,col+'52');g.addColorStop(.52,col+'18');g.addColorStop(1,col+'00');
      oval(x,y,r,r,g);
    }
    function brick(x,y,r,n,a=0){
      group(x,y,a,r,r,()=>{
        const [top,left,right]=bricks[n];
        shape([[-.875,-.49],[0,-1],[.875,-.49],[0,.03],[]],top);
        shape([[-.875,-.5],[0,-.015],[0,1],[-.875,.49],[]],left);
        shape([[.875,-.5],[-.018,-.015],[-.018,1],[.875,.49],[]],right);
      });
    }
    function spark(x,y,r,col='#ffe16c',a=0){
      group(x,y,a,r,r,()=>{
        shape([[0,-1.16],[.18,-.2,.99,0],[.18,.2,0,1.16],[-.18,.2,-.99,0],[-.18,-.2,0,-1.16],[]],col);
      });
    }
    function blush(s,x=139,y=52,scale=1){
      group(s*x,y,0,scale,scale,()=>{
        halo(0,0,38,'#ff5375');
        for(const i of [-1,1])shape([[i*11+5,-7],[i*11-5,7]],i*s<0?'#ff96a6':'#ff647f',11);
      });
    }
    function smile(y=63,b=32,deep=33,x=0,col='#c0faff'){
      shape([[x-b,y],[x-b*.48,y+deep,x+b*.48,y+deep,x+b,y]],col,13);
    }
    function laughing(y,scale=1){
      group(0,y,0,scale,scale,()=>{
        const mouth=[[-52,-14],[-56,-26,-47,-29,-36,-26],[0,-18,36,-26],[47,-29,56,-26,52,-14],[45,16,25,39,0,39],[-25,39,-45,16,-52,-14],[]];
        shape(mouth,grad(-24,36,['#a858ae','#dd4084','#fc75a7']));
        ctx.save();ctx.clip();
        oval(0,39,42,32,grad(7,40,['#ffb1b7','#ff7385']));
        ctx.restore();
        shape(mouth,'#ffacc1',7);
      });
    }
    function blinkAt(pos,duration=.215){
      const durationPhase=duration/(list.find(e=>e.id===id)||list[0]).seconds;
      const q=(u-pos)/durationPhase;
      return abs(q)>.5 ? 1 : .095+.905*pow(abs(sin(q*Math.PI)),1.45);
    }
    function eye(x,y,dx=0,dy=0,{scale=1,open=1,angle=0,cut=0,side=1,sad=false,small=false}={}){
      group(x,y,angle,scale,scale*open,()=>{
        const palette=grad(-68,68,aqua);
        halo(0,0,87,'#4575ff');
        ctx.save();
        if(cut) {
          ctx.beginPath();ctx.moveTo(-72,cut*(-72)*side-40);ctx.lineTo(72,cut*72*side-40);
          ctx.lineTo(72,90);ctx.lineTo(-72,90);ctx.closePath();ctx.clip();
        }
        box(0,0,106,134,48,palette);
        if(open>.18){
          const pup=small?.77:1;
          group(dx,dy,0,pup,pup,()=>{
            box(0,0,69,94,32,grad(-46,44,['#031124','#051124','#181343']));
            shape([[-22,28],[-10,42,11,42,22,25]],'#3a3a8b',6.5);
            if(sad){
              oval(-12,-18,14,14,'#f6ffff');oval(14,-1,7,7,'#b1f6ff');
            } else {
              // The reflection shares the three facets of the Block Lab cube.
              group(-12,-19,.09,1,1,()=>{
                shape([[0,-15],[13,-7],[0,1],[-13,-7],[]],'#ffffff');
                shape([[-13,-7],[0,0],[0,15],[-13,7],[]],'#d6fcff');
                shape([[13,-7],[0,0],[0,15],[13,7],[]],'#90e9ff');
              });
              oval(13,1,6,6,'#f4ffff');
            }
          });
        }
        if(sad){
          shape([[-38,35],[-18,23,-9,46,8,38],[25,29,31,30,38,35],[27,58,-26,61,-38,35],[]],'#66d3ff');
          oval(-19,39,5,3,'#ffffff');
        }
        ctx.restore();
      });
    }
    function heart(x,y,r,angle) {
      group(x,y,angle,r,r,()=>{
        halo(0,0,1.44,'#ff3881');
        shape([[0,.91],[-.22,.73,-1,.24,-1,-.29],[-1,-.9,-.38,-1.09,0,-.61],[.38,-1.09,1,-.9,1,-.29],[1,.24,.22,.73,0,.91],[]],grad(-.97,.92,rose));
        shape([[-.73,-.33],[-.7,-.55,-.5,-.63,-.39,-.56]],'#fff1f4',.112);
      });
    }
    function zed(x,y,s,a){
      group(x,y,a,s,s,()=>shape([[-16,-16],[15,-16],[-15,16],[16,16]],'#9d9bff',10));
    }
    const sides=[-1,1];
    const bob=sin(t)*5, blink=blinkAt(.67);
    if(id==='search'){
      const scan=Math.tanh(3*cos(t)), dip=7*sin(t*2);
      group(scan*13,3+dip*.55,.045*scan,1,1,()=>{
        for(const s of sides){
          const z=.91+.09*s*scan;
          eye(86*s,-9+dip,14*scan,6,{scale:z,open:blink,small:true});
          blush(s,136,64,.85);
        }
        oval(8*scan,74,13,15,'#baf8ff',10);
      });
      const x=62*scan;
      shape([[-101,-113],[101,-113]],'#214969',5);
      for(const k of [-1,0,1])box(k*80,-113,5,13,3,'#45899e');
      group(x,-113,0,1,1,()=>{halo(0,0,35,'#44ffe0');brick(0,0,17,2);});
    } else if(id==='think'){
      group(0,14+bob*.6,-.105+.036*cos(t),1,1,()=>{
        eye(-85,-6,8,-10,{open:blink,scale:.92});
        eye(85,-6,9,-10,{open:blink,scale:.85});
        shape([[54,-85],[81,-107,110,-90]],'#94eeff',11);
        for(const s of sides)blush(s,135,61,.85);
        shape([[-33,79],[-14,65,3,77],[14,83,24,73]],'#b8faff',12);
      });
      for(let i=0;i<3;i++){
        const a=t*2-i*1.62,y=-143-12*cos(a)-7*(i===1);
        brick((i-1)*50,y,17+2*cos(a),[0,1,2][i],sin(a)*.14);
      }
    } else if(id==='focus'){
      const lock=pow(.5+.5*cos(t),3);
      group(0,7+bob*.46,0,1,1,()=>{
        for(const s of sides){
          eye(s*88,-23,-s*6,10,{open:blinkAt(.57,.16),cut:-.31,side:s});
          blush(s,138,52,.78);
        }
        shape([[-22,57],[22,57]],'#cbfbff',11);
        for(const s of sides) group(s*(34+lock*8),118,0,s,1,()=>{
          shape([[-11,-18],[0,-18],[0,18],[-11,18]],'#5affdc',6);
        });
        brick(0,118-lock*16,21,1,lock*.13);
      });
    } else if(id==='done'){
      const b=cos(t*2),jump=pow(.5+.5*b,3);
      group(0,-jump*10+5,.035*sin(t),1,1,()=>{
        for(const s of sides){
          group(86*s,-17,0,1,1,()=>{
            halo(0,-20,76,'#5b84ff');
            shape([[-44,19],[-36,-45,34,-45,44,19]],grad(-28,25,aqua),28);
          });
          blush(s,132,51,1.08);
        }
        laughing(87,1+.09*b);
      });
      const confetti=[[-105,-122,21,1],[4,-148,18,0],[121,-116,18,2],[-64,148,12,2],[93,128,14,3]];
      confetti.forEach(([x,y,r,n],i)=>brick(x+7*cos(t+i),y+12*sin(t+i),r,n,.45*sin(t+i*2)));
      for(const [x,y,r,i] of [[-165,-52,16,1],[-52,-111,12,2],[60,-108,22,0],[166,-37,18,3],[-121,104,17,5]]){
        spark(x,y,r*(.9+.24*cos(2*t+i)),i%2?'#fff4aa':'#ffd658',sin(t+i)*.22);
      }
    } else if(id==='help'){
      group(-5,17+bob*.6,-.13+.055*sin(t),1,1,()=>{
        for(const s of sides){
          eye(s*83,-5,-s*3,-6,{open:blink,sad:true,scale:.91});
          shape([[s*118,-81],[s*86,-80,s*66,-101]],'#a1ecff',12);
          blush(s,132,67,.93);
        }
        shape([[-32,88],[-22,69,-10,73,-2,80],[9,90,19,71,31,84]],'#baf8ff',12);
      });
      group(26,-147+6*cos(t*2),.23+.11*sin(t),1,1,()=>{
        shape([[-20,-11],[-19,-38,20,-38,20,-14],[20,2,0,-1,0,14]],'#ffda55',13);
        oval(0,35,7.7,7.7,'#ffda55');
      });
    } else if(id==='pause'){
      group(0,bob*.3,0,1,1,()=>{
        for(const s of sides){
          group(90*s,-2,0,s,1,()=>{
            halo(0,0,72,'#ff8232');
            shape([[33,-39],[-32,-2],[33,31]],grad(-42,42,amber),23);
          });
        }
        shape([[-36,93],[-19,62,19,62,36,93]],'#ffd085',12);
      });
      for(const s of sides)box(s*17,-126,22,50+2*sin(t),6,'#ffc459');
    } else if(id==='love'){
      group(0,bob*.75,.045*cos(t),1,1,()=>{
        for(const s of sides){
          const k=pow(.5+.5*cos(t*2-s*.6),4);
          heart(s*83,-21,62+10*k,-s*.12);
          blush(s,134,60,1.07);
        }
        shape([[-45,64],[-41,95,-7,93,0,71],[7,93,41,95,45,64]],'#ffb0c9',13);
      });
      for(const s of sides)spark(s*129,-117,15+4*sin(2*t+s),'#ffdc76',s*.2);
      heart(-14+10*sin(t),-136+8*cos(t),16+4*sin(t*2),-.18);
      heart(24+5*sin(t),-151-5*cos(t),10+2*cos(2*t),.09);
    } else if(id==='sleep'){
      group(-5,bob*1.5,.075+.025*sin(t),1,1,()=>{
        for(const s of sides) {
          group(85*s,4,.03*s,1,1,()=>{
            shape([[-40,-9],[-27,19,27,19,40,-9]],grad(-14,18,['#95daff','#797af7']),18);
          });
          blush(s,127,49,.67);
        }
        oval(0,72,14+3*cos(t),10+5*cos(t),'#929bfc',9);
      });
      zed(12,-72+bob,.67,.06);
      zed(57,-105+sin(t-1)*6,1,.19);
      zed(101,-145+sin(t-2)*7,1.21,.27);
    } else {
      const look=pow(.5-.5*cos(t),6);
      group(look*4,bob,-.025*sin(t),1.095,1.095,()=>{
        for(const s of sides){
          eye(s*85,-18,look*7-s*2,look*-4,{open:blink});
          blush(s,135,54);
        }
        smile(62,34,34+3*sin(t));
      });
    }
    ctx.restore();
  }
  return {list,draw};
})();
if(typeof module!=='undefined' && module.exports)module.exports=BlockFaces;
