'use strict';

// Drafts live in the existing shared editor state. Python computes both the
// preview and committed masks from the same original-pixel operations.
window.maskEditor = (() => {
  const colors=['#13C5F3','#FFB337','#BD9AFF','#50D18C','#F683AE','#80A8FF'];
  const instructions={
    select:'Click a fiber in either image.',
    cut:'Drag a line across both edges of the fiber, then check the colored pieces.',
    remove:'Point to a separated piece to highlight it. Click to remove it.',
    merge:'Click the fibers to combine, then inspect the preview. No pixels are added between them.',
    add:'Start on the fiber and brush over the pixels to include.',
    erase:'Brush over the pixels to erase. Cut first to remove an entire section.'
  };
  let stroke=null, hovered=null, cursor=null, layers=null, loading=null, redraw=0;
  function requestDraw(){
    if(redraw)return;
    redraw=requestAnimationFrame(()=>{redraw=0;points();});
  }
  const empty=()=>({ids:[],operations:[],restore:false});
  const draft=()=>state.maskDraft??=empty();
  const tool=()=>state.maskTool??='select';
  const radius=()=>Number($('maskBrush').value);
  function previewDraft(next, history='push'){
    if(!next.ids.length){reset();return;}
    enqueue('preview_segmentation',{ids:next.ids,operations:next.operations,
      restore:next.restore,history});
  }
  function reset(){
    state.maskDraft=empty();state.maskUndo=[];state.maskRedo=[];
    state.maskPreview=null;layers=null;hovered=null;stroke=null;
    if(ready && state.mode==='segmentation')paintRect(fullRect());
    points();controls();
  }
  function setTool(value){
    state.maskTool=value;hovered=null;cursor=null;
    points();controls();
  }
  function acknowledge(data,event){
    if(!data.event_ok)return;
    if(event.action==='preview_segmentation' && data.segmentation_preview?.token===event.token){
      state.maskUndo??=[];state.maskRedo??=[];
      if(event.history==='undo'){state.maskUndo.pop();state.maskRedo.push(draft());}
      else if(event.history==='redo'){state.maskRedo.pop();state.maskUndo.push(draft());}
      else if(event.history==='push'){state.maskUndo.push(draft());state.maskRedo=[];}
      else if(event.history==='select'){state.maskUndo=[];state.maskRedo=[];}
      state.maskDraft={ids:event.ids,operations:event.operations,restore:event.restore};
      state.maskPreview=data.segmentation_preview;
      if(event.history==='select' && tool()==='select')state.maskTool='cut';
      if(event.operations.at(-1)?.tool==='cut' || event.operations.at(-1)?.tool==='separate'){
        state.correctionNotice=`Preview shows ${data.segmentation_preview.pieces.length} separate pieces.`;
      }
    }else if(event.action==='segmentation_edit'){
      reset();state.maskTool='select';
      state.selected=data.ack_fiber_id;
      state.refocusAfterRender=true;
    }
  }
  async function layer(item, color){
    const img=await loadImage(item.image);
    const layer=document.createElement('canvas');
    layer.width=img.width;layer.height=img.height;
    const c=layer.getContext('2d');
    c.drawImage(img,0,0);
    const pixels=c.getImageData(0,0,img.width,img.height).data;
    c.globalCompositeOperation='source-in';c.fillStyle=color;c.fillRect(0,0,img.width,img.height);
    return {...item,layer,pixels};
  }
  async function load(){
    const data=state?.maskPreview;
    if(!data || layers?.token===data.token || loading===data.token)return;
    loading=data.token;
    try{
      const masks=await Promise.all(data.pieces.map((p,i)=>layer(p,colors[i%colors.length])));
      const removed=data.removed?await layer(data.removed,'#EE6973'):null;
      if(state.maskPreview?.token!==data.token)return;
      layers={token:data.token,masks,removed};
      if(state.mode==='segmentation')paintRect(fullRect());
      points();controls();
    }catch{
      if(state.maskPreview?.token===data.token)status('The mask preview could not load. Select the fiber again.');
    }finally{
      if(loading===data.token)loading=null;
    }
  }
  const current=()=>state.maskPreview?.revision===args.review_revision && layers?.token===state.maskPreview?.token;
  function controlsForMode(){
    const mode=state?.mode??'review',active=mode==='segmentation';
    $('interactionMode').disabled=!editable();
    $('interactionMode').value=mode==='branch'?'segmentation':mode==='reference'?'outline':mode;
    $('mask-tools').hidden=!active;
    if(!active)return;
    const data=state.maskPreview, busy=!editable(), ids=draft().ids;
    const hasMask=ids.length>0;
    const instructionsText=hasMask?instructions[tool()]:'Click a fiber to begin editing.';
    const stale=data && data.revision!==args.review_revision;
    $('mask-instruction').textContent=(hasMask?`Fiber ${ids.join(', ')} · `:'')+
      (stale?'The saved review changed. Cancel the draft and select the fiber again.':
       data?.disconnected && data.changed?'Preview contains disconnected material. Measurements will require reliable geometry.':
       instructionsText);
    for(const button of document.querySelectorAll('[data-mask-tool]')){
      const mode=button.dataset.maskTool;
      button.disabled=busy || (!current() && !['select','merge'].includes(mode)) ||
        (draft().restore && !['select','merge'].includes(mode));
      button.setAttribute('aria-pressed',String(tool()===mode));
    }
    $('maskSeparate').disabled=busy || !current() || draft().restore;
    $('maskRestoreSegment').disabled=busy || !current() || !draft().operations.some(op=>op.tool==='remove');
    $('maskRestoreOriginal').disabled=busy || !current();
    $('advancedCenterline').disabled=busy || ids.length!==1 || !objects.get(ids[0])?.branch_editable || data?.changed;
    $('maskCancel').disabled=busy || !hasMask;
    $('maskUndo').disabled=busy;
    $('maskRedo').disabled=busy;
    $('maskSave').disabled=busy || !current() || !data?.changed;
    $('maskSave').textContent=tool()==='merge' && ids.length>1?'Confirm merge':
      draft().operations.some(op=>['cut','separate'].includes(op.tool))?'Confirm split':'Save corrections';
  }
  function operation(tool,points=[]){
    const item={tool,points,radius:radius()};
    previewDraft({...draft(),operations:[...draft().operations,item],restore:false});
  }
  function coordinates(event,surface){
    const [x,y]=imagePosition(event,surface).map(Math.floor);
    return [Math.min(surface.width-1,Math.max(0,x)),Math.min(surface.height-1,Math.max(0,y))];
  }
  function at(point,piece){
    const x=point[0]-piece.x,y=point[1]-piece.y;
    return x>=0 && y>=0 && x<piece.layer.width && y<piece.layer.height &&
      piece.pixels[4*(y*piece.layer.width+x)+3]>0;
  }
  function draw(){
    if(state?.mode!=='segmentation')return;
    for(const c of [previewCtx,locatorCtx]){
      c.save();
      if(layers && layers.token===state.maskPreview?.token){
        for(const part of layers.masks){
          c.globalAlpha=(part===hovered ? 1 : .68)*state.opacity/100;
          c.drawImage(part.layer,part.x,part.y);
        }
        if(layers.removed){
          c.globalAlpha=.34*state.opacity/100;c.drawImage(layers.removed.layer,layers.removed.x,layers.removed.y);
        }
      }
      if(stroke?.points.length){
        const pts=tool()==='cut'?[stroke.points[0],stroke.points.at(-1)]:stroke.points;
        c.globalAlpha=.65;c.lineCap='round';c.lineJoin='round';
        c.lineWidth=tool()==='cut'?2/imageScale():2*radius()+1;
        strokePath(c,pts,tool()==='add'?'#75FFAF':'#FF686E');
      }else if(cursor && ['add','erase'].includes(tool())){
        c.globalAlpha=.9;c.strokeStyle='#FFFFFF';c.lineWidth=1/imageScale();c.beginPath();
        c.arc(cursor[0]+.5,cursor[1]+.5,radius(),0,Math.PI*2);c.stroke();
      }
      c.restore();
    }
  }
  function pointer(event,surface){
    if(state?.mode!=='segmentation')return;
    const type=event.type;
    if((type==='pointerdown' && (space || event.button!==0)) || (type==='pointermove' && pan))return;
    if(type==='pointerleave'){cursor=null;hovered=null;if(!stroke)points();return;}
    if(type==='pointercancel'){stroke=null;points();return;}
    if(!editable())return;
    event.preventDefault();event.stopImmediatePropagation();
    const point=coordinates(event,surface);
    if(type==='pointerdown'){
      surface.setPointerCapture(event.pointerId);
      stroke={id:event.pointerId,points:[point]};
      points();
    }else if(type==='pointermove'){
      cursor=point;
      hovered=tool()==='remove' && current()?layers.masks.find(p=>at(point,p)):null;
      if(stroke?.id===event.pointerId){
        if(tool()==='cut')stroke.points=[stroke.points[0],point];
        else if(stroke.points.length<255 && String(stroke.points.at(-1))!==String(point))stroke.points.push(point);
      }
      if(stroke || ['remove','add','erase'].includes(tool()))requestDraw();
    }else if(stroke?.id===event.pointerId){
      const start=stroke.points[0], path=[...stroke.points,point];
      stroke=null;points();
      if(['select','merge'].includes(tool())){
        if(draft().operations.length || draft().restore || (tool()==='select' && draft().ids.length>1)){
          status('Save or cancel the pending edit before changing the selection.');
          return;
        }
        const id=assets.labels[point[1]*assets.width+point[0]];
        if(!id || (tool()==='merge' && draft().ids.includes(id)))return;
        const ids=tool()==='merge'?[...new Set([...draft().ids,id])]:[id];
        previewDraft({ids,operations:[],restore:false},tool()==='merge' && draft().ids.length?'push':'select');
      }else if(tool()==='cut' && String(start)!==String(point))operation('cut',[start,point]);
      else if(tool()!=='cut')operation(tool(),tool()==='remove'?[point]:path);
    }
  }
  for(const surface of [canvas,originalCanvas]){
    // The existing pan handler registered first and consumes Space/middle drag.
    for(const type of ['pointerdown','pointermove','pointerup','pointercancel','pointerleave']){
      surface.addEventListener(type,event=>pointer(event,surface),true);
    }
  }
  const modeControl=$('interactionMode');
  modeControl.onchange=e=>{
    if(!editable())return;
    const next=e.target.value;
    if(state.mode==='branch')$('cancelCorrection').click();
    setMode(next);
  };
  for(const button of document.querySelectorAll('[data-mask-tool]')){
    button.onclick=()=>setTool(button.dataset.maskTool);
  }
  $('maskBrush').oninput=()=>{$('maskBrushSize').value=`${radius()} px`;points();};
  $('maskSeparate').onclick=()=>operation('separate');
  $('maskRestoreSegment').onclick=()=>{
    const index=draft().operations.findLastIndex(op=>op.tool==='remove');
    previewDraft({...draft(),operations:draft().operations.filter((_,i)=>i!==index)});
  };
  $('maskRestoreOriginal').onclick=()=>previewDraft({...draft(),operations:[],restore:true});
  $('maskCancel').onclick=()=>{reset();setTool('select');status('Unapplied segmentation edits cleared.');};
  $('maskUndo').onclick=()=>{
    if(state.maskUndo?.length)previewDraft(state.maskUndo.at(-1),'undo');
    else {reset();enqueue('undo');}
  };
  $('maskRedo').onclick=()=>{
    if(state.maskRedo?.length)previewDraft(state.maskRedo.at(-1),'redo');
    else {reset();enqueue('redo');}
  };
  $('maskSave').onclick=()=>enqueue('segmentation_edit',{...draft(),revision:state.maskPreview.revision});
  $('advancedCenterline').onclick=()=>enterBranch(draft().ids[0],'segmentation');
  const covers=id=>state.mode==='segmentation' && current() && state.maskPreview.ids.includes(id);
  return {acknowledge, load, draw, covers, controls:controlsForMode};
})();
