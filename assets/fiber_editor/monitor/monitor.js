'use strict';
const $=id=>document.getElementById(id);
const canvas=$('image'), viewport=$('viewport'), ctx=canvas.getContext('2d');
const overlay=document.createElement('canvas'), layer=overlay.getContext('2d');
const palette={accepted:[73,190,127],review:[237,175,55],excluded:[179,76,78],waiting:[160,173,179],active:[19,198,235]};
let input=null, original=null, labels=null, source=null, raster=null, version=-1, origin='*', generation=0, drag=null;
let painted=null, drawHandle=0;
const send=(type,data={})=>window.parent.postMessage({isStreamlitMessage:true,type,...data},origin);
const shared=window.parent.__collagenMonitor??=new Map();
function load(uri){
  return new Promise((resolve,reject)=>{
    const image=new Image();image.onload=()=>resolve(image);image.onerror=reject;image.src=uri;
  });
}
function fit(){
  if(!original)return;
  const base=Math.min(viewport.clientWidth/canvas.width,viewport.clientHeight/canvas.height);
  const z=base*Number($('zoom').value)/100;
  canvas.style.width=(canvas.width*z)+'px';
  canvas.style.height=(canvas.height*z)+'px';
}
function requestDraw(){
  if(drawHandle)return;
  drawHandle=requestAnimationFrame(()=>{drawHandle=0;draw();});
}
function paintMask(){
  if(!labels || !input || painted===input.version)return;
  painted=input.version;
  const {width,height}=canvas, pixels=layer.createImageData(width,height);
  const colors=new Map(Object.entries(input.classes).map(([key, kind])=>[Number(key),palette[kind]]));
  for(let i=0;i<labels.length;i++){
    const id=labels[i];
    if(!id)continue;
    const active=id===input.active, color=active?palette.active:colors.get(id)||palette.waiting;
    const outline=i%width===0 || i%width===width-1 || i<width || i>=width*(height-1) ||
      labels[i-1]!==id || labels[i+1]!==id || labels[i-width]!==id || labels[i+width]!==id;
    if(color===palette.waiting && !outline)continue;
    pixels.data.set(color,i*4);
    pixels.data[i*4+3]=outline?255:175;
  }
  layer.putImageData(pixels,0,0);
}
function draw(){
  if(!original || !input)return;
  ctx.drawImage(original,0,0);
  const overlayOn=$('view').value==='overlay';
  if(overlayOn && $('masks').checked && labels){
    paintMask();
    ctx.globalAlpha=Number($('opacity').value)/100;
    ctx.drawImage(overlay,0,0);ctx.globalAlpha=1;
  }
  const trace=input.trace;
  if(overlayOn && trace){
    const scale=input.step;
    for(const [id,key,color,r] of [['trace','points','#00dafa',1],['ends','ends','#ffffff',2],['samples','samples','#ffe692',1]]){
      if(!$(id).checked)continue;
      ctx.fillStyle=color;
      for(const [y,x] of trace[key]){
        ctx.fillRect(x/scale-r/2,y/scale-r/2,r,r);
      }
    }
  }
  const candidate=input.active?'Active fiber '+input.active+'. ':'';
  const measurement=trace && trace.length!==null?
    'Latest trace '+trace.id+' · length '+trace.length+' '+trace.unit+
    (trace.diameter===null?'':' · approximate diameter '+trace.diameter+' '+trace.unit)+'.':'';
  $('caption').textContent=candidate+measurement;
}
function viewportPreferences(){
  if(!source || !shared.has(source))return;
  shared.get(source).preferences={
    values:Object.fromEntries(['view','opacity','zoom','masks','trace','ends','samples'].map(id=>[
      id,$(id).type==='checkbox'?$(id).checked:$(id).value])),
    scroll:[viewport.scrollLeft,viewport.scrollTop],
  };
}
for(const id of ['view','opacity','masks','trace','ends','samples']){
  $(id).oninput=()=>{viewportPreferences();requestDraw();};
}
$('zoom').oninput=()=>{
  const old=canvas.getBoundingClientRect().width;
  const center=[viewport.scrollLeft+viewport.clientWidth/2,viewport.scrollTop+viewport.clientHeight/2];
  fit();
  const ratio=old?canvas.getBoundingClientRect().width/old:1;
  viewport.scrollLeft=center[0]*ratio-viewport.clientWidth/2;
  viewport.scrollTop=center[1]*ratio-viewport.clientHeight/2;
  viewportPreferences();
};
$('fit').onclick=()=>{$('zoom').value='100';$('zoom').oninput();};
viewport.onscroll=viewportPreferences;
canvas.onpointerdown=e=>{
  if(e.button!==0)return;
  canvas.setPointerCapture(e.pointerId);
  drag=[e.clientX,e.clientY,viewport.scrollLeft,viewport.scrollTop];
};
canvas.onpointermove=e=>{
  if(drag){viewport.scrollLeft=drag[2]+drag[0]-e.clientX;viewport.scrollTop=drag[3]+drag[1]-e.clientY;}
};
canvas.onpointerup=canvas.onpointercancel=()=>{drag=null;};
new ResizeObserver(fit).observe(viewport);

window.addEventListener('message',async e=>{
  if(e.source!==parent || e.data?.type!=='streamlit:render')return;
  origin=e.origin;
  const next=e.data.args, token=++generation;
  let cached=shared.get(next.job);
  if(!cached && next.original){
    cached={original:load(next.original),labels:null,raster:null};
    shared.set(next.job,cached);
    while(shared.size>2)shared.delete(shared.keys().next().value);
  }
  if(!cached){
    send('streamlit:setComponentValue',{value:{},dataType:'json'});
    return;
  }
  try{
    const base=await cached.original;
    if(token!==generation)return;
    if(next.raster && cached.raster!==next.raster_revision){
      const decoded=await load(next.raster);
      if(token!==generation)return;
      const scratch=document.createElement('canvas');
      scratch.width=decoded.width;scratch.height=decoded.height;
      const read=scratch.getContext('2d');
      read.drawImage(decoded,0,0);
      const rgba=read.getImageData(0,0,scratch.width,scratch.height).data;
      cached.labels=new Uint32Array(scratch.width*scratch.height);
      for(let i=0;i<cached.labels.length;i++){
        cached.labels[i]=rgba[4*i]+256*rgba[4*i+1]+65536*rgba[4*i+2];
      }
      cached.raster=next.raster_revision;
    }
    original=base;
    if(source!==next.job){
      source=next.job;
      painted=null;
      canvas.width=overlay.width=base.width;canvas.height=overlay.height=base.height;
      for(const [id,value] of Object.entries(cached.preferences?.values||{})){
        if($(id).type==='checkbox')$(id).checked=value;else $(id).value=value;
      }
      fit();
      [viewport.scrollLeft,viewport.scrollTop]=cached.preferences?.scroll||[0,0];
    }
    input=next;
    if(raster!==cached.raster)painted=null;
    raster=cached.raster;labels=cached.labels;
    if(version!==next.version || painted===null){version=next.version;requestDraw();}
    if(next.original || next.raster){
      send('streamlit:setComponentValue',{value:{job:next.job,raster},dataType:'json'});
    }
  }catch{
    $('caption').textContent='The preview could not be displayed. Analysis can continue.';
  }
});
let frameHeight=0;
new ResizeObserver(()=>{
  const height=document.body.scrollHeight+6;
  if(height!==frameHeight){frameHeight=height;send('streamlit:setFrameHeight',{height});}
}).observe(document.body);
send('streamlit:componentReady',{apiVersion:1});
