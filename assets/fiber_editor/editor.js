'use strict';
// Geometry layers are immutable. Review messages contain decisions and small ID
// sprites; the clicked mask is recolored locally before waiting for persistence.
const $=id=>document.getElementById(id);
const canvas=$('image'),ctx=canvas.getContext('2d'),viewport=$('viewport');
const originalCanvas=$('original-image'),originalCtx=originalCanvas.getContext('2d');
const locator=$('original-locator'),locatorCtx=locator.getContext('2d');
const originalViewport=$('original-viewport'),preview=$('outline-preview'),previewCtx=preview.getContext('2d');
const zoom=$('zoom');
const APPROVED_RGB=[0,255,0],REJECTED_RGB=[255,0,0],OVERLAY_OPACITY=.6;
const ACTIVE_REVIEW_RGB=[45,125,255], AMBIGUOUS_RGB=[255,223,0];
let args=null,state=null,assets=null,committedKey=null,objects=new Map(),origin='*',generation=0,ready=false,fit=1,down=null,lastHeight=0;
let activeMask=null;
// Streamlit may replace an iframe during reruns. Keep the queue and decoded
// layers in this browser tab so replacement cannot lose queued review events.
const shared=window.parent.__collagenReview || (window.parent.__collagenReview={states:new Map(),assets:new Map()});
function post(type,extra){window.parent.postMessage(Object.assign({isStreamlitMessage:true,type},extra||{}),origin);}
function height(){const h=document.body.scrollHeight+6;if(h!==lastHeight){lastHeight=h;post('streamlit:setFrameHeight',{height:h});}}
function pending(){return state ? (state.inflight?[state.inflight]:[]).concat(state.queue) : [];}
function barrier(){return pending().some(e=>!['accept','reject'].includes(e.action));}
function editable(){return ready && args && args.review_enabled!==false && !barrier();}
function status(text){$('status').textContent=text;height();}
function diagnostic(stage,details){
  if(!state?.diagnostics)return;
  state.trace=(state.trace||[]).concat(Object.assign({stage},details)).slice(-40);
  $('click-log').textContent=JSON.stringify(state.trace,null,2);
}
function controls(){
  const disabled=!ready || args?.review_enabled===false;
  for(const id of ['toggle','outline','reference','clear','accept','reject'])$(id).disabled=disabled || barrier();
  $('reference').disabled=disabled || barrier() || !args?.reference_enabled;
  $('reference').title=args?.reference_enabled?'Draw an independent human reference boundary without changing the analysis.':'Configure the scientific reference form below the results first.';
  for(const id of ['accept','reject'])$(id).disabled=disabled || barrier() || state?.mode!=='review' ||
    state.inspected!=null || !selectable(objects.get(state.selected));
  const target=state?.inspected==null && selectable(objects.get(state?.selected))?'fiber '+state.selected:'selected';
  $('accept').textContent=`Accept ${target} (A)`;$('reject').textContent=`Reject ${target} (R)`;
  const selected=objects.get(state?.selected);
  $('resolve').hidden=!(state?.inspected==null && visible(selected) && selected.manual==='accepted' && !selected.accepted && selected.can_outline);
  $('resolve').disabled=disabled || barrier() || state?.mode!=='review';
  for(const id of ['undo','redo'])$(id).disabled=disabled || barrier() || state?.mode==='reference';
  $('next').disabled=disabled || barrier() || state?.mode!=='review';
  for(const id of ['clickMode','viewMode','shortcuts','showIds','showShort','showOverlay','zoom','diagnostics','guided'])$(id).disabled=!ready;
  $('guided').disabled=disabled || barrier();
  $('clickMode').disabled=disabled;
  $('save').disabled=disabled || pending().length>0 || !['outline','reference'].includes(state?.mode) || state.points.length<3;
  $('save').textContent=state?.mode==='reference'?'Save reference boundary':'Save outline';
  canvas.dataset.pendingCount=String(pending().length);
  canvas.dataset.editorReady=String(ready);
  $('toggle').setAttribute('aria-pressed',String(state?.mode==='review'));
  $('outline').setAttribute('aria-pressed',String(state?.mode==='outline'));
  $('reference').setAttribute('aria-pressed',String(state?.mode==='reference'));
  $('mode-label').textContent=state?.mode==='reference'?'Independent reference mode · draw a human boundary; predictions stay unchanged':
    state?.mode==='outline'?'Outline mode · left-click adds boundary points':
    state?.guided?'Review mode · click a different fiber to inspect it before deciding':
    state?.clickMode==='toggle'?'Review mode · left-click toggles approval / right-click rejects':'Review mode · left-click approves / right-click rejects';
  $('diagnostic-panel').hidden=!state?.diagnostics;
}
function visible(obj){return obj && (!obj.length_excluded || state.showShort) &&
  (!args.hide_auto_exclusions || (!obj.locked_exclusion && !obj.morphology_excluded)) && (state.viewMode==='all' ||
  (state.viewMode==='hide_auto' ? !obj.morphology_excluded && !obj.locked_exclusion &&
    (obj.accepted || obj.verification_reviewable || obj.manual!==null) : obj.needs_review && !obj.morphology_excluded));}
function selectable(obj){return visible(obj) && !obj.locked_exclusion && (!state.guided || obj.guided_eligible);}
function nextReviewId(after=null,direction=1,exclude=null){
  const ids=Array.from(objects.values()).filter(o=>selectable(o) && o.manual===null && o.fiber_id!==exclude)
    .map(o=>o.fiber_id).sort((a,b)=>a-b);
  if(!ids.length)return null;
  if(after===null)return direction>0?ids[0]:ids[ids.length-1];
  return direction>0 ? ids.find(id=>id>after)??ids[0] : ids.slice().reverse().find(id=>id<after)??ids[ids.length-1];
}
function ensureReviewTarget(){
  if(!state.guided || state.mode!=='review' || args.review_enabled===false)return false;
  if(state.reviewInitialized && (state.selected===null || selectable(objects.get(state.selected))))return false;
  state.selected=nextReviewId();state.reviewInitialized=true;return true;
}
function applySelectionRequest(data){
  const request=data.selection_request;
  if(!request?.token || request.token===state.selectionToken)return false;
  state.selectionToken=request.token;
  state.inspected=null;
  state.selected=selectable(objects.get(request.fiber_id))?request.fiber_id:null;
  state.reviewInitialized=true;return true;
}
function syncSelection(){
  enqueue('select',{fiber_id:state.selected,guided:state.guided,view_mode:state.viewMode});
}
function projected(){
  const result=new Map((args.objects||[]).map(o=>[o.fiber_id,Object.assign({},o)]));
  for(const event of pending()){
    const obj=result.get(event.fiber_id);
    if(obj && ['accept','reject'].includes(event.action)){
      obj.manual=event.action==='accept'?'accepted':'rejected';
      if(event.action==='accept' && obj.can_accept)obj.morphology_excluded=false;
      obj.approved=event.action==='accept' && !obj.morphology_excluded;
      obj.accepted=event.action==='accept' && obj.can_accept;
      obj.category=obj.accepted?'accepted':event.action==='reject'?'rejected':obj.automatic_category;
      obj.reason=obj.accepted?'':event.action==='reject'?'manual_rejection':obj.automatic_reason;
      obj.needs_review=event.action==='accept' && !obj.can_accept;
    }
  }
  return result;
}
function activeLayouts(){return Array.from(state.layouts.values()).filter(item=>{
  const obj=objects.get(item.fiber_id);return obj?.accepted && obj.measurable && visible(obj);
}).sort((a,b)=>a.fiber_id-b.fiber_id);}
function updateMetadata(){
  const labels=activeLayouts();
  canvas.dataset.fiberIds=JSON.stringify(labels.map(x=>x.fiber_id));
  canvas.dataset.idLabels=JSON.stringify(labels);
  canvas.dataset.idsVisible=String(state.showIds);
  canvas.dataset.reviewContext=args.context||'';
  canvas.dataset.sourceImage=JSON.stringify(args.source_image||{});
  const rows=Array.from(objects.values());
  const confirmed=new Map((args.objects||[]).map(o=>[o.fiber_id,o]));
  const reviewed=(args.review_progress?.reviewed||0)+rows.filter(o=>o.manual!==null && confirmed.get(o.fiber_id)?.manual===null).length;
  const count=rows.filter(o=>o.accepted && o.measurable).length;
  const saved=pending().length===0;
  $('review-progress').textContent=`Reviewed ${reviewed} / ${args.review_progress?.total??rows.length} reviewable detections (${rows.filter(visible).length} shown) · Selected measurable fibers: ${count} · ${saved?'All corrections saved':`${pending().length} saving — colors/counts are provisional`}`;
  canvas.dataset.reviewedCount=String(reviewed);
  canvas.dataset.approvedFiberIds=JSON.stringify(rows.filter(o=>o.approved).map(o=>o.fiber_id).sort((a,b)=>a-b));
  const selected=objects.get(state.inspected??state.selected);
  const blocked=selected?.manual==='accepted' && !selected.accepted;
  const decision=selected?.locked_exclusion?'automatically excluded':
    blocked?'approved (green); NOT counted':selected?.category.replaceAll('_',' ');
  const reason=blocked?selected.accept_block_message||selected.reason:selected?.reason;
  const guidance=state.guided && state.mode==='review' && args.review_enabled!==false ?
    nextReviewId()===null?'No unreviewed fibers remain in the current view.':'Press Next unreviewed to resume guided review.' :
    'Select a colored object. A: accept · R: reject · N: next unreviewed · Ctrl+Z / Ctrl+Y: undo / redo.';
  $('selected').textContent=selected?`Fiber ${selected.fiber_id}: ${decision}${reason?' · '+reason:''}`:guidance;
  const showMeasurement=ready && state.mode==='review' && visible(selected);
  const format=value=>value===null?'unavailable':Number(value.toPrecision(5))+' µm';
  const sampleNote=selected && selected.diameter_samples && !assets.diameterPoints[selected.fiber_id]?
    ' · Sample positions unavailable for this saved outline':'';
  $('measurement').hidden=!showMeasurement;
  $('measurement').textContent=showMeasurement?
    `Fiber ${selected.fiber_id} · Length ${format(selected.length_um)} · Approx. mean diameter ${format(selected.mean_diameter_um)} · ${selected.diameter_samples} diameter samples${sampleNote}${selected.shape_details?' · '+selected.shape_details:''}`:'';
  const showEvidence=showMeasurement && selected.verification_status!=='disabled';
  $('verification').hidden=!showEvidence;
  if(showEvidence){
    const quality=selected.verification;
    const percentage=value=>value===null?'unavailable':(value*100).toFixed(1)+'%';
    const confidence=quality.confidence===null?'unavailable':quality.confidence.toFixed(1)+'/100';
    const reason=selected.verification_reason;
    $('verification').textContent=`Original image confidence ${confidence} (${selected.verification_status}) · Local contrast ${percentage(quality.contrast)} · Centerline evidence ${percentage(quality.evidence)}${reason?' · '+reason:''}`;
  }else $('verification').textContent='';
  points();controls();height();
}
function intersects(a,b){return a[0]<b[2] && b[0]<a[2] && a[1]<b[3] && b[1]<a[3];}
function paintRect(rect){
  if(!assets)return;
  const x=Math.max(0,Math.floor(rect[0])),y=Math.max(0,Math.floor(rect[1]));
  const width=Math.min(assets.width,Math.ceil(rect[2]))-x,height=Math.min(assets.height,Math.ceil(rect[3]))-y;
  if(width<=0 || height<=0)return;
  const overlay=state.showOverlay && state.mode!=='reference';
  const data=(overlay?assets.baseCtx:originalCtx).getImageData(x,y,width,height),pixels=data.data;
  if(overlay)for(let row=0;row<height;row++)for(let col=0;col<width;col++){
    const id=assets.labels[(row+y)*assets.width+x+col];
    if(!id)continue;
    const obj=objects.get(id);if(!visible(obj))continue;
    const p=(row*width+col)*4;
    const color=obj.approved?APPROVED_RGB:obj.needs_review && obj.manual===null && !obj.morphology_excluded?AMBIGUOUS_RGB:REJECTED_RGB;
    const opacity=obj.locked_exclusion || obj.morphology_excluded?1:OVERLAY_OPACITY;
    for(let channel=0;channel<3;channel++)
      pixels[p+channel]=Math.round((1-opacity)*pixels[p+channel]+opacity*color[channel]);
  }
  ctx.putImageData(data,x,y);
  if(overlay && state.showIds){
    ctx.save();ctx.beginPath();ctx.rect(x,y,width,height);ctx.clip();
    const items=activeLayouts().map(item=>assets.sprites.get(item.fiber_id)).filter(Boolean)
      .filter(s=>intersects([x,y,x+width,y+height],[s.x,s.y,s.x+s.leader.width,s.y+s.leader.height]));
    // Same order as the exported OpenCV layer: all leaders, then all glyphs.
    for(const s of items)ctx.drawImage(s.leader,s.x,s.y);
    for(const s of items)ctx.drawImage(s.text,s.x,s.y);
    ctx.restore();
  }
}
function paintObjects(ids){
  for(const id of ids){
    const bounds=assets.bounds.get(id);if(bounds)paintRect(bounds);
    const s=assets.sprites.get(id);if(s)paintRect([s.x,s.y,s.x+s.leader.width,s.y+s.leader.height]);
  }
  diagnostic('redraw',{fiber_ids:Array.from(ids),layer:'segmentation mask',opacity:OVERLAY_OPACITY});
}
function reconcile(previous){
  objects=projected();
  const changed=new Set();
  for(const [id,obj] of objects){const old=previous.get(id);
    if(!old || old.approved!==obj.approved || old.accepted!==obj.accepted || old.measurable!==obj.measurable ||
       old.manual!==obj.manual || old.needs_review!==obj.needs_review || old.locked_exclusion!==obj.locked_exclusion || old.morphology_excluded!==obj.morphology_excluded ||
       // Confirmation must repaint even if the optimistic decision already
       // matches: a missed provisional draw must never become the saved view.
       old.saved_event!==obj.saved_event)changed.add(id);}
  if(state.inspected!=null && !visible(objects.get(state.inspected))){
    state.inspected=null;state.exclusionNotice='';
  }
  const oldSelected=previous.get(state.selected),selected=objects.get(state.selected);
  if(state.guided && state.mode==='review' && oldSelected?.manual===null && selected?.manual!==null)
    state.selected=nextReviewId(state.selected);
  const moved=applySelectionRequest(args) || ensureReviewTarget();
  paintObjects(changed);updateMetadata();if(moved)focusSelected();
}
function reviewMask(id,color){
  if(activeMask?.assets===assets && activeMask.id===id && activeMask.color===color)return activeMask;
  const bounds=assets.reviewBounds.get(id);if(!bounds)return null;
  const [x,y,right,bottom]=bounds,width=right-x,height=bottom-y;
  const surface=window.parent.document.createElement('canvas');surface.width=width;surface.height=height;
  const context=surface.getContext('2d'),image=context.createImageData(width,height);
  function colorPixel(col,row){
    const p=(row*width+col)*4;
    image.data[p]=color[0];image.data[p+1]=color[1];
    image.data[p+2]=color[2];image.data[p+3]=235;
  }
  for(let row=0;row<height;row++)for(let col=0;col<width;col++){
    if(assets.labels[(y+row)*assets.width+x+col]===id)colorPixel(col,row);
  }
  for(const [px,py] of assets.hiddenMaskPixels[id]||[])colorPixel(px-x,py-y);
  context.putImageData(image,0,0);
  activeMask={assets,id,color,surface,x,y};return activeMask;
}
function drawLocator(context,bounds,scale,color){
  if(!bounds)return;
  const pad=5/scale;
  const [left,top,right,bottom]=[bounds[0]-pad,bounds[1]-pad,bounds[2]+pad,bounds[3]+pad];
  const length=9/scale;
  context.save();context.beginPath();
  for(const [x,y,dx,dy] of [[left,top,1,1],[right,top,-1,1],[left,bottom,1,-1],[right,bottom,-1,-1]]){
    context.moveTo(x+dx*length,y);context.lineTo(x,y);context.lineTo(x,y+dy*length);
  }
  context.strokeStyle='#102039';context.lineWidth=4/scale;context.stroke();
  context.strokeStyle=color;context.lineWidth=2/scale;context.stroke();context.restore();
}
function drawSamples(pixels,color,size){
  previewCtx.fillStyle=color;
  for(const [x,y] of pixels||[])previewCtx.fillRect(x+.5-size/2,y+.5-size/2,size,size);
}
function points(){
  if(!assets)return;
  previewCtx.clearRect(0,0,preview.width,preview.height);
  locatorCtx.clearRect(0,0,locator.width,locator.height);
  const scale=fit*Number(zoom.value)/100;
  const id=state.inspected??state.selected,obj=objects.get(id);
  const active=ready && state.mode==='review' && visible(obj);
  canvas.dataset.guidedReview=String(state.guided);
  canvas.dataset.activeFiberId=ready && args.review_enabled!==false && state.mode==='review' &&
    state.inspected==null && state.guided && selectable(objects.get(state.selected))?String(state.selected):'';
  canvas.dataset.inspectedFiberId=active?String(id):'';
  preview.dataset.activeFiberId=canvas.dataset.activeFiberId;
  locator.dataset.fiberId=canvas.dataset.inspectedFiberId;
  if(active){
    const bounds=assets.reviewBounds.get(id);
    const color=obj.locked_exclusion?'#ff5f58':'#54e7ff';
    const detailed=state.guided || state.inspected!=null || obj.morphology_excluded;
    const size=Math.max(1,1/scale);
    drawLocator(locatorCtx,bounds,scale,color);
    if(!state.showOverlay || !detailed)drawLocator(previewCtx,bounds,scale,color);
    if(state.showOverlay && !detailed)drawSamples(assets.centerlines[id],'rgba(0,0,0,.55)',size);
    const mask=state.showOverlay && detailed?reviewMask(id,obj.locked_exclusion?REJECTED_RGB:ACTIVE_REVIEW_RGB):null;
    if(mask){
      previewCtx.save();
      // A small white halo gives thin/dark masks contrast at any display scale.
      // The blue fill follows the measured mask, including occluded pixels.
      previewCtx.shadowColor='#fff';previewCtx.shadowBlur=3/scale;
      previewCtx.drawImage(mask.surface,mask.x,mask.y);
      previewCtx.shadowBlur=0;
      previewCtx.drawImage(mask.surface,mask.x,mask.y);
      drawSamples(assets.centerlines[id],'#102039',size);
      drawSamples(assets.diameterPoints[id],'#ffca36',size);
      previewCtx.lineWidth=1.5/scale;
      previewCtx.strokeStyle='#102039';
      for(const [x,y] of obj.endpoints){
        previewCtx.beginPath();previewCtx.arc(x+.5,y+.5,4/scale,0,2*Math.PI);previewCtx.stroke();
      }
      previewCtx.restore();
    }
  }
  if(!['outline','reference'].includes(state.mode) || !state.points.length)return;
  previewCtx.lineWidth=2/scale;previewCtx.strokeStyle=state.mode==='reference'?'#8f54e9':'#ffd43b';previewCtx.fillStyle=previewCtx.strokeStyle;previewCtx.beginPath();
  state.points.forEach((p,i)=>i?previewCtx.lineTo(...p):previewCtx.moveTo(...p));previewCtx.stroke();
  for(const p of state.points){previewCtx.beginPath();previewCtx.arc(...p,3/scale,0,2*Math.PI);previewCtx.fill();}
}
function syncScroll(source,target){
  if(Math.abs(source.scrollLeft-target.scrollLeft)>.5)target.scrollLeft=source.scrollLeft;
  if(Math.abs(source.scrollTop-target.scrollTop)>.5)target.scrollTop=source.scrollTop;
}
function resize(){
  if(!assets)return;
  const oldScale=parseFloat(canvas.style.width)/canvas.width || fit;
  const cx=(viewport.scrollLeft+viewport.clientWidth/2)/oldScale,cy=(viewport.scrollTop+viewport.clientHeight/2)/oldScale;
  fit=Math.min(1,Math.max(1,Math.min(viewport.clientWidth,originalViewport.clientWidth)-2)/assets.width);
  const scale=fit*Number(zoom.value)/100;
  for(const c of [canvas,originalCanvas,preview,locator]){c.style.width=assets.width*scale+'px';c.style.height=assets.height*scale+'px';}
  for(const v of [viewport,originalViewport])v.style.height=Math.min(600,assets.height*fit+2)+'px';
  viewport.scrollLeft=Math.max(0,cx*scale-viewport.clientWidth/2);viewport.scrollTop=Math.max(0,cy*scale-viewport.clientHeight/2);
  syncScroll(viewport,originalViewport);$('zoomLabel').textContent=zoom.value+'%';points();height();
}
viewport.onscroll=()=>{syncScroll(viewport,originalViewport);if(state){state.scroll=[viewport.scrollLeft,viewport.scrollTop];}};
originalViewport.onscroll=()=>syncScroll(originalViewport,viewport);
function pump(){
  if(!ready || state.inflight || !state.queue.length)return;
  state.inflight=Object.assign(state.queue.shift(),{context:args.context,asset_key:args.asset_key,
    known_sprites:Array.from(assets.sprites.values()).map(s=>s.key)});
  updateMetadata();
  post('streamlit:setComponentValue',{value:state.inflight,dataType:'json'});
}
function enqueue(action,extra={}){
  if(!ready || args.review_enabled===false || barrier())return false;
  if(pending().length>=128){status('Wait for queued corrections to finish saving before adding more.');return false;}
  const previous=objects;
  const token=window.crypto.randomUUID?window.crypto.randomUUID():Date.now()+'-'+Math.random();
  state.queue.push(Object.assign({action,token},extra));
  reconcile(previous);status(action==='select'?'Updating review target…':'Saving corrections… Keep this tab open until all corrections are saved.');pump();
  return true;
}
function classify(id,action,extra={}){
  if(!editable() || state.inspected!=null || state.mode!=='review' || !selectable(objects.get(id)))return;
  state.exclusionNotice='';
  const before=objects.get(id).approved;
  state.selected=id;
  const next=state.guided && state.mode==='review'?nextReviewId(id,1,id):id;
  if(!enqueue(action,Object.assign({fiber_id:id,next_fiber_id:next,guided:state.guided,view_mode:state.viewMode},extra)))return;
  if(state.guided && state.mode==='review'){
    state.selected=next;state.reviewInitialized=true;focusSelected();updateMetadata();
  }
  diagnostic('decision',{fiber_id:id,action,approved_before:before,approved_after:objects.get(id).approved,
    included_in_measurements:objects.get(id).accepted && objects.get(id).measurable});
}
function focusSelected(){
  const bounds=assets.reviewBounds.get(state.inspected??state.selected);
  const scale=fit*Number(zoom.value)/100;
  if(!bounds)return;
  viewport.scrollLeft=Math.max(0,(bounds[0]+bounds[2])/2*scale-viewport.clientWidth/2);
  viewport.scrollTop=Math.max(0,(bounds[1]+bounds[3])/2*scale-viewport.clientHeight/2);
  syncScroll(viewport,originalViewport);
}
function selectNext(direction=1){
  if(!ready || args.review_enabled===false || barrier() || state.mode!=='review')return;
  state.exclusionNotice='';
  state.inspected=null;
  if(state.guided){
    state.selected=nextReviewId(state.selected,direction);state.reviewInitialized=true;
    focusSelected();updateMetadata();syncSelection();canvas.focus({preventScroll:true});return;
  }
  const candidates=Array.from(objects.values()).filter(o=>selectable(o) && o.manual===null).map(o=>o.fiber_id).sort((a,b)=>a-b);
  const ids=candidates.length?candidates:Array.from(objects.values()).filter(selectable).map(o=>o.fiber_id).sort((a,b)=>a-b);
  if(!ids.length){status('No objects in the current view.');return;}
  const index=ids.indexOf(state.selected);
  state.selected=ids[index<0?(direction>0?0:ids.length-1):(index+direction+ids.length)%ids.length];
  focusSelected();updateMetadata();syncSelection();canvas.focus({preventScroll:true});
}
function setMode(mode){if(!editable())return;const oldMode=state.mode;state.mode=mode;state.exclusionNotice='';state.resolving=false;state.inspected=null;
  if(mode==='reference'){state.points=[];state.referenceContext=args.reference_context;}
  if(mode==='review' && state.guided){state.selected=nextReviewId();state.reviewInitialized=true;focusSelected();}
  if(oldMode==='reference' || mode==='reference')paintRect([0,0,canvas.width,canvas.height]);
  updateMetadata();if(mode==='review')syncSelection();status(mode==='reference'?'Draw an independent reference boundary. Save reference boundary does not alter predictions.':mode==='outline'?'Trace one separated boundary, then Save outline. Backspace removes a vertex.':'Select a fiber to review.');}
$('toggle').onclick=()=>setMode('review');$('outline').onclick=()=>setMode('outline');
$('reference').onclick=()=>{if(args.reference_enabled)setMode('reference');};
$('clear').onclick=()=>{state.points=[];points();controls();};
$('save').onclick=()=>enqueue(state.mode==='reference'?'reference_outline':'outline',
  {points:state.points.map(p=>p.slice()),reference_context:args.reference_context});
$('accept').onclick=()=>classify(state.selected,'accept');$('reject').onclick=()=>classify(state.selected,'reject');
$('resolve').onclick=()=>{
  if(!editable() || !objects.get(state.selected)?.can_outline)return;
  focusSelected();setMode('outline');state.resolving=true;canvas.focus({preventScroll:true});
  status('Trace the actual boundary of one separated fiber, then Save outline. Its measurements will use the existing method; the original detection is retained.');
};
$('next').onclick=()=>selectNext();$('undo').onclick=()=>enqueue('undo');$('redo').onclick=()=>enqueue('redo');
$('clickMode').onchange=e=>{state.clickMode=e.target.value;controls();};
$('shortcuts').onchange=e=>{state.shortcuts=e.target.checked;};
$('diagnostics').onchange=e=>{
  state.diagnostics=e.target.checked;controls();
  $('click-log').textContent=JSON.stringify(state.trace||[],null,2);height();
};
$('guided').onchange=e=>{
  state.guided=e.target.checked;state.reviewInitialized=false;state.inspected=null;state.exclusionNotice='';
  if(state.guided){state.selected=nextReviewId();state.reviewInitialized=true;focusSelected();}
  updateMetadata();syncSelection();
};
$('viewMode').onchange=e=>{state.viewMode=e.target.value;
  if(!visible(objects.get(state.inspected)))state.inspected=null;
  const moved=ensureReviewTarget();paintRect([0,0,canvas.width,canvas.height]);updateMetadata();if(moved)focusSelected();syncSelection();};
$('showIds').onchange=e=>{state.showIds=e.target.checked;paintRect([0,0,canvas.width,canvas.height]);updateMetadata();};
$('showShort').onchange=e=>{
  state.showShort=e.target.checked;state.exclusionNotice='';
  if(!visible(objects.get(state.inspected)))state.inspected=null;
  paintRect([0,0,canvas.width,canvas.height]);updateMetadata();
};
$('showOverlay').onchange=e=>{
  state.showOverlay=e.target.checked;paintRect([0,0,canvas.width,canvas.height]);updateMetadata();
};
zoom.oninput=()=>{state.zoom=zoom.value;resize();if(state.mode==='review')focusSelected();};
function imagePosition(event,surface){
  const box=surface.getBoundingClientRect();
  return [(event.clientX-box.left)*surface.width/box.width,(event.clientY-box.top)*surface.height/box.height];
}
function inspect(obj){
  state.inspected=obj.fiber_id;
  focusSelected();updateMetadata();
}
originalCanvas.onclick=e=>{
  if(!ready || state.mode!=='review' || barrier())return;
  const [x,y]=imagePosition(e,originalCanvas);
  if(x<0 || y<0 || x>=originalCanvas.width || y>=originalCanvas.height)return;
  const obj=objects.get(assets.labels[Math.floor(y)*assets.width+Math.floor(x)]);
  if(!visible(obj))return;
  state.exclusionNotice='';
  if(editable() && selectable(obj)){
    state.inspected=null;state.selected=obj.fiber_id;state.reviewInitialized=true;
    focusSelected();updateMetadata();syncSelection();canvas.focus({preventScroll:true});
  }else inspect(obj);
};
canvas.oncontextmenu=e=>{if(state?.mode==='review')e.preventDefault();};
canvas.onpointerdown=e=>{down=ready && !barrier()?{x:e.clientX,y:e.clientY,button:e.button,assetKey:committedKey}:null;};
canvas.onpointerup=e=>{
  if(!ready || barrier() || !down || down.assetKey!==committedKey || Math.hypot(e.clientX-down.x,e.clientY-down.y)>5)return;
  const button=down.button;down=null;
  const [x,y]=imagePosition(e,canvas);
  if(x<0 || y<0 || x>=canvas.width || y>=canvas.height)return;
  canvas.focus({preventScroll:true});
  if(['outline','reference'].includes(state.mode)){
    if(button!==0 || !editable())return;
    if(state.points.length>=512){status('Maximum 512 vertices; save or clear this outline.');return;}
    state.points.push([x,y]);points();controls();return;
  }
  const id=assets.labels[Math.floor(y)*assets.width+Math.floor(x)],obj=objects.get(id);
  if(!editable()){if(visible(obj))inspect(obj);return;}
  diagnostic('click',{button,mode:state.mode,client_xy:[e.clientX,e.clientY],image_xy:[x,y],
    fiber_id:id,approved_before:obj?.approved??false});
  if(visible(obj) && !selectable(obj)){
    state.exclusionNotice=`Fiber ${id} · ${obj.locked_exclusion || obj.morphology_reason || 'Available in free-form inspection'}`;
    if(obj.shape_details)state.exclusionNotice+=' · '+obj.shape_details;
    if(obj.verification_excluded)inspect(obj);
    status(state.exclusionNotice);return;
  }
  const wasInspecting=state.inspected!=null;
  state.inspected=null;
  state.exclusionNotice='';
  if(!visible(obj)){
    state.selected=null;updateMetadata();
    syncSelection();
    status('No visible detected object at that pixel. Selection cleared; background never selects a neighbor.');return;
  }
  if((state.guided || obj.morphology_excluded || wasInspecting) &&
     (state.selected!==id || wasInspecting) && (button===0 || button===2)){
    state.selected=id;state.reviewInitialized=true;focusSelected();updateMetadata();syncSelection();return;
  }
  const action=button===2?'reject':state.clickMode==='toggle' && obj.approved?'reject':'accept';
  if(button===0 || button===2)classify(id,action,{x,y});
};
canvas.onpointermove=e=>{
  if(!ready || state.mode!=='review'){canvas.title='';return;}
  const box=canvas.getBoundingClientRect();
  const x=Math.floor((e.clientX-box.left)*canvas.width/box.width);
  const y=Math.floor((e.clientY-box.top)*canvas.height/box.height);
  const obj=objects.get(assets.labels[y*assets.width+x]);
  const reason=obj?.locked_exclusion || obj?.morphology_reason;
  canvas.title=visible(obj) && reason?`Fiber ${obj.fiber_id} · ${reason} · ${obj.shape_details}`:'';
};
canvas.onkeydown=e=>{
  if(!state?.shortcuts || !ready)return;
  const key=e.key.toLowerCase();
  if((e.ctrlKey||e.metaKey) && ['z','y'].includes(key)){
    if(state.mode==='reference'){
      e.preventDefault();if(key==='z' && editable()){state.points.pop();points();controls();}return;
    }
    e.preventDefault();enqueue(key==='y'||e.shiftKey?'redo':'undo');return;
  }
  if(e.ctrlKey||e.metaKey||e.altKey)return;
  if(key==='backspace' && ['outline','reference'].includes(state.mode) && editable()){e.preventDefault();state.points.pop();points();controls();}
  if(key==='a'){e.preventDefault();classify(state.selected,'accept');}
  if(key==='r'){e.preventDefault();classify(state.selected,'reject');}
  if(['n','arrowright','p','arrowleft'].includes(key)){e.preventDefault();selectNext(['p','arrowleft'].includes(key)?-1:1);}
};
function loadImage(url){return new Promise((resolve,reject)=>{const image=new window.parent.Image();image.onload=()=>resolve(image);image.onerror=()=>reject(new Error('Image layer could not load.'));image.src=url;});}
async function loadAssets(data){
  const key=(data.client_key||'baseline')+':'+data.asset_key;
  if(shared.assets.has(key))return shared.assets.get(key);
  const promise=(async()=>{
    const [original,base,labelMap]=await Promise.all([data.original_image,data.base_image,data.label_map].map(loadImage));
    if(original.width!==base.width || original.height!==base.height || labelMap.width!==base.width || labelMap.height!==base.height)
      throw new Error('Original and analysis geometry dimensions do not match.');
    const width=base.width,height=base.height;
    // Cached surfaces must belong to the parent document: Chromium can clear
    // canvases owned by an iframe when Streamlit replaces that iframe.
    const baseCanvas=window.parent.document.createElement('canvas');baseCanvas.width=width;baseCanvas.height=height;
    const baseCtx=baseCanvas.getContext('2d',{willReadFrequently:true});baseCtx.drawImage(base,0,0);
    const mapCanvas=window.parent.document.createElement('canvas');mapCanvas.width=width;mapCanvas.height=height;
    const mapCtx=mapCanvas.getContext('2d',{willReadFrequently:true});mapCtx.drawImage(labelMap,0,0);
    const rgb=mapCtx.getImageData(0,0,width,height).data,labels=new Uint32Array(width*height),bounds=new Map();
    for(let i=0;i<labels.length;i++){
      const id=rgb[i*4]+rgb[i*4+1]*256+rgb[i*4+2]*65536;labels[i]=id;
      if(id){const x=i%width,y=Math.floor(i/width),box=bounds.get(id);
        if(box){box[0]=Math.min(box[0],x);box[1]=Math.min(box[1],y);box[2]=Math.max(box[2],x+1);box[3]=Math.max(box[3],y+1);}
        else bounds.set(id,[x,y,x+1,y+1]);}
    }
    mapCanvas.width=0;mapCanvas.height=0;
    const hiddenMaskPixels=data.hidden_mask_pixels||{},reviewBounds=new Map(bounds);
    for(const [id,pixels] of Object.entries(hiddenMaskPixels)){
      const box=bounds.get(Number(id));
      if(!box)continue;
      const full=box.slice();
      for(const [x,y] of pixels){
        full[0]=Math.min(full[0],x);full[1]=Math.min(full[1],y);
        full[2]=Math.max(full[2],x+1);full[3]=Math.max(full[3],y+1);
      }
      reviewBounds.set(Number(id),full);
    }
    return {original,baseCtx,width,height,labels,bounds,reviewBounds,hiddenMaskPixels,
      centerlines:data.centerlines||{},diameterPoints:data.diameter_points||{},sprites:new Map()};
  })();
  shared.assets.set(key,promise);
  // Bound decoded image memory, retaining only the two most recent geometries.
  while(shared.assets.size>2)shared.assets.delete(shared.assets.keys().next().value);
  try{return await promise;}catch(error){shared.assets.delete(key);throw error;}
}
window.addEventListener('message',async event=>{
  if(event.source!==window.parent || event.data?.type!=='streamlit:render')return;
  origin=event.origin;const data=event.data.args,id=++generation;
  if(event.data.theme){const t=event.data.theme;for(const [key,value] of Object.entries({text:t.textColor,surface:t.secondaryBackgroundColor,background:t.backgroundColor}))document.documentElement.style.setProperty('--'+key,value);}
  const client=data.client_key||'baseline';
  if(!shared.states.has(client))shared.states.set(client,{queue:[],inflight:null,selected:null,layouts:new Map(),mode:'review',points:[],clickMode:'accept_reject',viewMode:'all',shortcuts:true,showIds:true,zoom:'100',scroll:[0,0],policy:data.policy_key});
  state=shared.states.get(client);
  if(state.guided===undefined)state.guided=true;
  if(state.showShort===undefined)state.showShort=true;
  if(state.showOverlay===undefined)state.showOverlay=true;
  let notice=data.message||'';
  if(state.inflight && data.ack_token===state.inflight.token){
    diagnostic('save-confirmed',{action:state.inflight.action,success:data.event_ok,fiber_id:state.inflight.fiber_id});
    if(state.inflight.action==='outline' && data.event_ok){
      state.points=[];
      if(state.resolving){
        state.mode='review';state.resolving=false;
        if(Number.isInteger(data.ack_fiber_id))state.selected=data.ack_fiber_id;
      }
    }
    if(state.inflight.action==='reference_outline' && data.event_ok){state.points=[];state.mode='review';state.repaintAfterReference=true;}
    if(!data.event_ok){state.queue=[];
      if(state.guided && Number.isInteger(state.inflight.fiber_id)){
        state.selected=state.inflight.fiber_id;state.refocusAfterRender=true;
      }
      notice='Save failed; provisional changes were restored to the confirmed state. '+notice;}
    if(data.event_ok && state.guided && ['undo','redo'].includes(state.inflight.action)){
      state.reviewInitialized=false;state.syncCursorAfterRender=true;
    }
    state.inflight=null;
  }
  if(state.policy!==data.policy_key){
    if(pending().length)notice=`Selection settings changed; ${pending().length} pending previews were canceled. Check confirmed decisions in the saved history.`;
    state.queue=[];state.inflight=null;state.policy=data.policy_key;state.exclusionNotice='';
  }
  const visibilityChanged=args?.hide_auto_exclusions!==data.hide_auto_exclusions;
  args=data;
  if(state.mode==='reference' && !data.reference_enabled){
    state.mode='review';state.points=[];state.repaintAfterReference=true;
  }
  if(state.mode==='reference' && state.referenceContext!==data.reference_context){
    state.points=[];state.referenceContext=data.reference_context;
    notice='Reference configuration changed; the unsaved outline was cleared.';
  }
  if(committedKey!==data.asset_key){ready=false;points();controls();}
  const cacheKey=client+':'+data.asset_key;
  if(!shared.assets.has(cacheKey) && !data.base_image){
    ready=false;controls();status('Restoring cached image layers…');
    if(!state.assetRequest){
      state.assetRequest=window.crypto.randomUUID?window.crypto.randomUUID():Date.now()+'-assets';
      post('streamlit:setComponentValue',{value:{action:'request_assets',token:state.assetRequest,context:data.context},dataType:'json'});
    }
    return;
  }
  state.assetRequest=null;
  try{
    const next=await loadAssets(data);
    if(id!==generation)return;
    const spriteChanges=new Set(),oldRects=[];
    await Promise.all((data.id_sprites||[]).map(async sprite=>{
      const old=next.sprites.get(sprite.fiber_id);
      if(old?.key===sprite.sprite_key)return;
      const [leader,text]=await Promise.all([sprite.leader_image,sprite.text_image].map(loadImage));
      if(id!==generation)return;
      if(old)oldRects.push([old.x,old.y,old.x+old.leader.width,old.y+old.leader.height]);
      spriteChanges.add(sprite.fiber_id);
      next.sprites.set(sprite.fiber_id,{x:sprite.x,y:sprite.y,leader,text,key:sprite.sprite_key});
    }));
    if(id!==generation)return;
    // Commit geometry only after every awaited layer is ready. Another render
    // can supersede this one while sprites decode, even at identical dimensions.
    const changed=assets!==next,previous=objects;
    assets=next;committedKey=data.asset_key;
    if(changed){
      activeMask=null;
      for(const c of [canvas,originalCanvas,preview,locator]){c.width=assets.width;c.height=assets.height;}
      originalCtx.drawImage(assets.original,0,0);state.layouts=new Map();
    }
    for(const item of data.fiber_id_labels||[])state.layouts.set(item.fiber_id,item);
    $('clickMode').value=state.clickMode;$('viewMode').value=state.viewMode;$('shortcuts').checked=state.shortcuts;
    $('showIds').checked=state.showIds;$('showShort').checked=state.showShort;zoom.value=state.zoom;
    $('showOverlay').checked=state.showOverlay;
    $('guided').checked=state.guided;
    $('diagnostics').checked=!!state.diagnostics;$('click-log').textContent=JSON.stringify(state.trace||[],null,2);
    $('original-note').textContent=data.original_note||'';$('original-note').hidden=!data.original_note;
    ready=true;
    if(changed){objects=projected();const moved=applySelectionRequest(data) || ensureReviewTarget();paintRect([0,0,canvas.width,canvas.height]);updateMetadata();resize();
      viewport.scrollLeft=state.scroll[0];viewport.scrollTop=state.scroll[1];syncScroll(viewport,originalViewport);
      if(moved)focusSelected();
    }else{
      reconcile(previous);
      if(visibilityChanged)paintRect([0,0,canvas.width,canvas.height]);
      for(const rect of oldRects)paintRect(rect);
      paintObjects(spriteChanges);
    }
    if(state.refocusAfterRender){state.refocusAfterRender=false;focusSelected();}
    if(state.repaintAfterReference){state.repaintAfterReference=false;paintRect([0,0,canvas.width,canvas.height]);points();}
    status(pending().length?'Saving corrections… Keep this tab open until all corrections are saved.':state.exclusionNotice||notice||'All corrections saved. A/R/N and Undo/Redo work when the image has keyboard focus.');
    if(state.syncCursorAfterRender && !pending().length){state.syncCursorAfterRender=false;syncSelection();}
    pump();
  }catch(error){if(id!==generation)return;ready=false;controls();status(error.message+' Review is disabled; refresh before editing.');}
});
if(!shared.unloadHandler){
  window.parent.addEventListener('beforeunload',event=>{
    if(Array.from(shared.states.values()).some(s=>s.inflight || s.queue.length)){event.preventDefault();event.returnValue='';}
  });shared.unloadHandler=true;
}
window.addEventListener('resize',resize);
controls();post('streamlit:componentReady',{apiVersion:1});height();
