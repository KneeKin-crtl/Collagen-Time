'use strict';
// Geometry layers are immutable. Review messages contain decisions and small ID
// sprites; the clicked mask is recolored locally before waiting for persistence.
const $=id=>document.getElementById(id);
const canvas=$('image'),ctx=canvas.getContext('2d'),viewport=$('viewport');
const originalCanvas=$('original-image'),originalCtx=originalCanvas.getContext('2d');
const locator=$('original-locator'),locatorCtx=locator.getContext('2d');
const originalViewport=$('original-viewport'),preview=$('outline-preview'),previewCtx=preview.getContext('2d');
const zoom=$('zoom');
const SELECTION_BLUE='#2482ff';
const CORRECTION_TOOLS={snipFiber:'Click near the centerline to create a snip.',
  keepSection:'Click sections to mark them for retention in green.',
  removeSection:'Click unwanted sections to mark them for removal in red.'};
const SECTION_COLORS={unmodified:'#00eaff',keepSection:'#43f66c',removeSection:'#ff3c42',cleanBranch:'#ff3c42'};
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
function correctionStatus(text){state.correctionNotice=text;status(text);}
function saveStatus(){
  const event=pending().at(-1);
  if(event?.action==='preview_cleanup')return 'Checking small branches against the original image…';
  return event?.action==='accept' || event?.action==='reject'?
    `Fiber ${event.fiber_id} manually ${event.action==='accept'?'accepted':'rejected'} · Saving…`:'Saving review changes…';
}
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
  const correcting=state?.mode==='branch';
  const branch=correctionPreview();
  $('branchMode').disabled=disabled || barrier() || state?.mode!=='review' ||
    !objects.get(state?.inspected??state?.selected)?.branch_editable;
  $('review-tools').hidden=correcting;
  $('branch-tools').hidden=!correcting;
  $('cancelCorrection').disabled=barrier();
  if(correcting){
    const busy=disabled || barrier() || !branch;
    const locked=!!branch?.centerline_locked;
    const editsDisabled=busy || locked || !branch?.sections.length;
    for(const id of Object.keys(CORRECTION_TOOLS)){
      $(id).disabled=editsDisabled;
      $(id).setAttribute('aria-pressed',String(state.correctionTool===id));
    }
    for(const id of ['correctionUndo','correctionRedo'])$(id).disabled=busy;
    for(const id of ['resetCorrection','applyCorrection','cleanBranches','cleanupSensitivity'])$(id).disabled=editsDisabled;
    const lock=$('lockCenterline');
    lock.disabled=busy || (!locked && (!branch?.has_correction || !branch.valid_length || !branch.valid_diameter || draftChanged()));
    lock.textContent=locked?'Unlock Centerline':'Lock Centerline';
    lock.setAttribute('aria-pressed',String(locked));
    lock.title=locked?'Allow further centerline edits.':'Apply pending corrections and resolve geometry before locking.';
    $('cleanupSensitivity').value=state.cleanupSensitivity;
    $('cleanupRatioLabel').textContent=state.cleanupSensitivity+'%';
    $('showNeighbors').checked=!!state.showCorrectionNeighbors;
    $('correction-instruction').textContent=locked?'Centerline locked. Unlock it to make more edits.':
      branch?CORRECTION_TOOLS[state.correctionTool]:
      barrier()?'Loading the selected fiber…':'The selected fiber could not be opened. Cancel to return to review.';
    const geometry=$('correction-geometry');
    geometry.textContent=!branch?'':!branch.sections.length?'This mask has no editable centerline.':
      !branch.valid_length?'Length is unavailable. The remaining fiber must have one connected, unbranched centerline with two endpoints.':
      !branch.valid_diameter?'There are too few reliable samples to measure diameter.':
      branch.has_correction?'Use Cancel to return to review when you are ready to accept or reject the saved correction.':'';
    geometry.hidden=!geometry.textContent;
  }
  $('resolve').hidden=!(state?.inspected==null && visible(selected) && selected.manual==='accepted' && !selected.accepted && selected.can_outline);
  $('resolve').disabled=disabled || barrier() || state?.mode!=='review';
  for(const id of ['undo','redo'])$(id).disabled=disabled || barrier() || state?.mode==='reference';
  $('next').disabled=disabled || barrier() || state?.mode!=='review';
  for(const id of ['clickMode','viewMode','shortcuts','showIds','showShort','showOverlay','zoom','diagnostics','guided'])$(id).disabled=!ready;
  for(const id of ['guided','clickMode','viewMode','showShort'])$(id).disabled=disabled || barrier() || correcting;
  $('save').disabled=disabled || pending().length>0 || !['outline','reference'].includes(state?.mode) || state.points.length<3;
  $('save').textContent=state?.mode==='reference'?'Save reference boundary':'Save outline';
  canvas.dataset.pendingCount=String(pending().length);
  canvas.dataset.editorReady=String(ready);
  $('toggle').setAttribute('aria-pressed',String(state?.mode==='review'));
  $('outline').setAttribute('aria-pressed',String(state?.mode==='outline'));
  $('reference').setAttribute('aria-pressed',String(state?.mode==='reference'));
  $('mode-label').textContent=state?.mode==='reference'?'Independent reference mode · draw a human boundary; predictions stay unchanged':
    state?.mode==='branch'?`Fiber Correction Mode · Fiber ${state.selected}`:
    state?.mode==='outline'?'Outline mode · left-click adds boundary points':
    state?.clickMode==='toggle'?'Review mode · Left-click toggles approval · right-click rejects · Shift-click inspects':
    'Review mode · Left-click accepts · right-click rejects · Shift-click inspects';
  $('diagnostic-panel').hidden=!state?.diagnostics;
  const overlapIds=(state?.overlapIds||[]).filter(id=>visible(objects.get(id)));
  const picker=$('overlap-id'),key=overlapIds.join(',');
  if(picker.dataset.ids!==key){
    picker.replaceChildren(new Option('Choose a fiber',''),...overlapIds.map(id=>new Option(`Fiber ${id}`,String(id))));
    picker.dataset.ids=key;
  }
  $('overlap-picker').hidden=overlapIds.length<2;
  picker.disabled=!ready || barrier();
  picker.value=String(state?.inspected??state?.selected??'');
}
function visible(obj){
  if(obj && state.mode==='branch' && obj.fiber_id===state.selected)return true;
  return obj && (!obj.length_excluded || state.showShort) &&
  (!args.hide_auto_exclusions || (!obj.locked_exclusion && !obj.morphology_excluded)) && (state.viewMode==='all' ||
  (state.viewMode==='hide_auto' ? obj.review_state!=='automatic_rejected' : obj.needs_review));
}
function selectable(obj){return visible(obj) && !obj.locked_exclusion;}
function nextReviewId(after=null,direction=1,exclude=null){
  const ids=Array.from(objects.values()).filter(o=>selectable(o) && o.guided_eligible && o.manual===null && o.fiber_id!==exclude)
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
  if(state.mode==='branch')return false;
  state.inspected=null;
  state.overlapIds=[];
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
      obj.approved=event.action==='accept';
      obj.accepted=event.action==='accept' && obj.can_accept;
      obj.category=obj.accepted?'accepted':event.action==='reject'?'rejected':obj.automatic_category;
      obj.reason=obj.accepted?'':event.action==='reject'?'manual_rejection':obj.automatic_reason;
      obj.needs_review=false;
      obj.review_state=event.action==='accept'?'manual_accepted':'manual_rejected';
    }
  }
  return result;
}
function activeLayouts(){return Array.from(state.layouts.values()).filter(item=>{
  const obj=objects.get(item.fiber_id);return obj?.accepted && obj.measurable && visible(obj) && showDetection(item.fiber_id);
}).sort((a,b)=>a.fiber_id-b.fiber_id);}
function showDetection(id){return state.mode!=='branch' || state.showCorrectionNeighbors || id===state.selected;}
function updateMetadata(){
  const labels=activeLayouts();
  canvas.dataset.fiberIds=JSON.stringify(labels.map(x=>x.fiber_id));
  canvas.dataset.idLabels=JSON.stringify(labels);
  canvas.dataset.idsVisible=String(state.showIds);
  canvas.dataset.reviewContext=args.context||'';
  canvas.dataset.sourceImage=JSON.stringify(args.source_image||{});
  const rows=Array.from(objects.values());
  const reviewed=rows.filter(o=>o.manual!==null && !o.locked_exclusion).length;
  const measured=rows.filter(o=>o.accepted);
  const count=measured.length;
  const accepted=rows.filter(o=>o.approved).length;
  const requiresReview=rows.filter(o=>o.needs_review).length;
  const formatMean=key=>count?Number((measured.reduce((sum,row)=>sum+row[key],0)/count).toPrecision(5))+' µm':'—';
  const saved=pending().length===0;
  $('review-progress').textContent=`Reviewed ${reviewed} / ${args.review_progress?.total??rows.length} · Accepted ${accepted} · Rejected ${rows.length-accepted-requiresReview} · Requires review ${requiresReview} · Selected measurable fibers: ${count} · ${saved?'All corrections saved':`${pending().length} saving (provisional)`}`;
  $('measurement-summary').textContent=`Mean length ${formatMean('length_um')} · Approx. mean diameter ${formatMean('mean_diameter_um')}`;
  updateLengthDistribution(measured);
  canvas.dataset.reviewedCount=String(reviewed);
  canvas.dataset.approvedFiberIds=JSON.stringify(rows.filter(o=>o.approved).map(o=>o.fiber_id).sort((a,b)=>a-b));
  const selected=objects.get(state.inspected??state.selected);
  const blocked=selected?.manual==='accepted' && !selected.accepted;
  const decision=selected?.locked_exclusion?'automatically excluded':
    blocked?'manually accepted · excluded from measurements':selected?.review_state
      .replace(/^automatic_/,'automatically ').replace(/^manual_/,'manually ').replaceAll('_',' ');
  const reason=blocked?selected.accept_block_message||selected.reason:selected?.reason;
  const guidance=state.guided && state.mode==='review' && args.review_enabled!==false ?
    nextReviewId()===null?'No unreviewed fibers remain in the current view.':'Press Next unreviewed to resume guided review.' :
    'Select a colored object. A: accept · R: reject · N: next unreviewed · Ctrl+Z / Ctrl+Y: undo / redo.';
  $('selected').textContent=selected?`Fiber ${selected.fiber_id}: ${decision}${reason?' · '+reason:''}`:guidance;
  const showMeasurement=ready && ['review','branch'].includes(state.mode) && visible(selected);
  const format=value=>value===null?'unavailable':Number(value.toPrecision(5))+' µm';
  const sampleNote=selected && selected.diameter_samples && !assets.diameterPoints[selected.fiber_id]?
    ' · Sample positions unavailable for this saved outline':'';
  $('measurement').hidden=!showMeasurement;
  $('measurement').textContent=showMeasurement?
    `Fiber ${selected.fiber_id} · Length ${format(selected.length_um)} · Approx. mean diameter ${format(selected.mean_diameter_um)} · ${selected.diameter_samples} diameter samples${selected.centerline_locked?' · Centerline locked':''}${sampleNote}${selected.shape_details?' · '+selected.shape_details:''}`:'';
  const showEvidence=showMeasurement;
  $('verification').hidden=!showEvidence;
  if(showEvidence){
    const quality=selected.verification;
    const percentage=value=>value===null?'unavailable':(value*100).toFixed(1)+'%';
    const confidence=quality.confidence===null?'unavailable':quality.confidence.toFixed(1)+'/100';
    const reason=selected.verification_reason;
    const category=selected.locked_exclusion || selected.morphology_excluded?'Automatically excluded':
      selected.verification_status!=='high' || selected.needs_review?'Requires review':'Eligible for review';
    $('verification').textContent=`${category} · Original image confidence ${confidence} · Local contrast ${percentage(quality.contrast)} · Centerline evidence ${percentage(quality.evidence)} · Ridge alignment ${percentage(quality.ridge_support)}${reason?' · '+reason:''}`;
  }else $('verification').textContent='';
  if(state.diagnostics)showDiagnostics(showMeasurement?selected:null);
  points();controls();height();
}
function showDiagnostics(obj){
  const target=$('diagnostic-evidence');
  if(!obj){target.textContent='Select a detection in the image or enter its ID.';return;}
  const method=args.analysis_method, seg=method.segmentation;
  const bounds=assets.reviewBounds.get(obj.fiber_id);
  const quality=obj.verification;
  const percent=value=>value==null?'unavailable':(100*value).toFixed(1)+'%';
  const quantity=value=>value==null?'unavailable':Number(value.toPrecision(5))+' µm';
  const detection=obj.source==='manual'?'Saved manual mask or correction':
    `${seg.method||seg.type||'Recorded'} segmentation (${seg.bright?'bright':'dark'} polarity), smoothing ${method.smoothing_px} px`;
  const basis=obj.automatic_reason?.replaceAll(';',' · ') ||
    (obj.automatic_decision==='accepted'?'Original-image verification and measurement criteria passed':obj.verification_reason);
  const measurementReason=obj.accepted?'Eligible':
    obj.accept_block_message||obj.locked_exclusion||obj.reason||basis||'Awaiting review';
  target.textContent=[
    `Object ${obj.fiber_id} · ${detection}`,
    `Mask bounds in original pixels: ${bounds?.join(', ')||'unavailable'} · Mask area: ${obj.area_px} px`,
    `Threshold pixels: ${obj.threshold_px??'unavailable'} · Morphology additions: ${obj.morphology_px??'unavailable'}`,
    `Verification score: ${quality.confidence==null?'unavailable':quality.confidence.toFixed(1)+'/100'} · Local contrast: ${percent(quality.contrast)}`,
    `Ridge alignment: ${percent(quality.ridge_support)} · Centerline support: ${percent(quality.evidence)} · Local cross-sections: ${percent(quality.cross_section_support)} (${quality.cross_section_samples??0}/${quality.samples??0} compared)`,
    `Length: ${quantity(obj.length_um)} · Approx. diameter: ${quantity(obj.mean_diameter_um)} · Endpoints: ${obj.endpoints.length}`,
    `Classifier: ${method.classifier==='baseline'?'baseline rules':method.classifier.slice(0,12)} · Suggestion: ${obj.classifier_suggestion||'unavailable'} · Verification version: ${method.verification_version??'unavailable'}`,
    `Automatic decision: ${obj.automatic_decision?.replaceAll('_',' ')||'unavailable'}${basis?' · '+basis:''}`,
    `Saved human decision: ${obj.manual||'unreviewed'} · Included in measurements: ${obj.accepted?'yes':'no'} · ${measurementReason}`,
  ].join('\n');
}
function updateLengthDistribution(measured){
  if(!$('length-distribution').open)return;
  const target=$('length-bins');
  if(!measured.length){target.textContent='No measured fibers.';return;}
  let min=Infinity,max=-Infinity;
  for(const {length_um:length} of measured){min=Math.min(min,length);max=Math.max(max,length);}
  const count=min===max?1:Math.min(10,Math.ceil(Math.sqrt(measured.length)));
  const width=(max-min)/count,bins=Array(count).fill(0);
  for(const {length_um:length} of measured)bins[width?Math.min(count-1,Math.floor((length-min)/width)):0]++;
  const list=document.createElement('ul');
  const format=value=>Number(value.toPrecision(5));
  const peak=Math.max(...bins);
  bins.forEach((value,index)=>{
    const item=document.createElement('li'),range=document.createElement('span'),bar=document.createElement('meter');
    range.textContent=width?`${format(min+index*width)}–${format(min+(index+1)*width)} µm`:`${format(min)} µm`;
    bar.min=0;bar.max=peak;bar.value=value;bar.setAttribute('aria-label',range.textContent);
    item.append(range,bar,String(value));list.append(item);
  });
  target.replaceChildren(list);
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
    const obj=objects.get(id);if(!visible(obj) || !showDetection(id))continue;
    const p=(row*width+col)*4;
    const color=args.review_colors[obj.review_state],opacity=args.review_opacity;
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
  diagnostic('redraw',{fiber_ids:Array.from(ids),layer:'segmentation mask',opacity:args.review_opacity});
}
function reconcile(previous){
  objects=projected();
  const changed=new Set();
  for(const [id,obj] of objects){const old=previous.get(id);
    if(!old || old.review_state!==obj.review_state || old.accepted!==obj.accepted || old.measurable!==obj.measurable ||
       old.manual!==obj.manual || old.needs_review!==obj.needs_review || old.locked_exclusion!==obj.locked_exclusion || old.morphology_excluded!==obj.morphology_excluded ||
       // Confirmation must repaint even if the optimistic decision already
       // matches: a missed provisional draw must never become the saved view.
       old.saved_event!==obj.saved_event)changed.add(id);}
  if(state.inspected!=null && !visible(objects.get(state.inspected))){
    state.inspected=null;state.exclusionNotice='';
  }
  const moved=applySelectionRequest(args) || ensureReviewTarget();
  paintObjects(changed);updateMetadata();if(moved)focusSelected();
}
function reviewMask(id){
  if(activeMask?.assets===assets && activeMask.id===id)return activeMask;
  const bounds=assets.reviewBounds.get(id);if(!bounds)return null;
  const [x,y,right,bottom]=bounds,width=right-x,height=bottom-y;
  const surface=window.parent.document.createElement('canvas');surface.width=width;surface.height=height;
  const context=surface.getContext('2d'),image=context.createImageData(width,height);
  function colorPixel(col,row){
    const p=(row*width+col)*4;
    image.data[p]=36;image.data[p+1]=130;
    image.data[p+2]=255;image.data[p+3]=255;
  }
  for(let row=0;row<height;row++)for(let col=0;col<width;col++){
    if(assets.labels[(y+row)*assets.width+x+col]===id)colorPixel(col,row);
  }
  for(const [px,py] of assets.hiddenMaskPixels[id]||[])colorPixel(px-x,py-y);
  context.putImageData(image,0,0);
  activeMask={assets,id,surface,x,y};return activeMask;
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
function correctionPreview(){
  const branch=args?.branch_preview;
  return state?.mode==='branch' && branch?.fiber_id===state.selected ? branch : null;
}
function clearCorrectionDraft(){
  state.correctionDraft={cuts:{},marks:{}};
  state.correctionUndo=[];state.correctionRedo=[];
}
function sectionKey(path,start){return `${path}:${start}`;}
function* correctionSections(){
  const paths=correctionPreview()?.sections||[];
  const {cuts,marks}=state.correctionDraft;
  for(const [index,path] of paths.entries()){
    let start=0;
    for(const stop of [...(cuts[index]||[]),path.length]){
      yield {index,path,start,stop,mark:marks[sectionKey(index,start)]||'unmodified'};
      start=stop;
    }
  }
}
function midpoint([ax,ay],[bx,by]){return [(ax+bx)/2,(ay+by)/2];}
function* sectionPoints({path,start,stop}){
  if(start>0)yield midpoint(path[start-1],path[start]);
  for(let i=start;i<stop;i++)yield path[i];
  if(stop<path.length)yield midpoint(path[stop-1],path[stop]);
}
function strokePath(context,points,color){
  context.strokeStyle=context.fillStyle=color;
  context.beginPath();
  if(points.length===1){
    context.arc(points[0][0]+.5,points[0][1]+.5,context.lineWidth/2,0,2*Math.PI);context.fill();return;
  }
  points.forEach(([x,y],i)=>i?context.lineTo(x+.5,y+.5):context.moveTo(x+.5,y+.5));
  context.stroke();
}
function drawCorrection(scale){
  const {cuts}=state.correctionDraft;
  const paths=correctionPreview().sections;
  for(const context of [previewCtx,locatorCtx]){
    context.save();context.lineCap='round';context.lineJoin='round';context.lineWidth=3/scale;
    for(const section of correctionSections())
      strokePath(context,[...sectionPoints(section)],SECTION_COLORS[section.mark]);
    context.fillStyle='#ffffff';context.strokeStyle='#212832';context.lineWidth=1/scale;
    for(const [index,indices] of Object.entries(cuts))for(const cut of indices){
      const [x,y]=midpoint(paths[index][cut-1],paths[index][cut]);
      context.beginPath();context.arc(x+.5,y+.5,Math.max(1.25,3.5/scale),0,2*Math.PI);context.fill();context.stroke();
    }
    context.restore();
  }
}
function drawSavedCenterline(id,scale){
  for(const context of [previewCtx,locatorCtx]){
    context.save();context.lineCap='round';context.lineJoin='round';context.lineWidth=2/scale;
    for(const path of assets.correctedPaths[id])strokePath(context,path,SECTION_COLORS.unmodified);
    context.restore();
  }
}
function points(){
  if(!assets)return;
  previewCtx.clearRect(0,0,preview.width,preview.height);
  locatorCtx.clearRect(0,0,locator.width,locator.height);
  const scale=fit*Number(zoom.value)/100;
  const id=state.inspected??state.selected,obj=objects.get(id);
  const active=ready && ['review','branch'].includes(state.mode) && visible(obj);
  canvas.dataset.guidedReview=String(state.guided);
  canvas.dataset.activeFiberId=ready && args.review_enabled!==false && state.mode==='review' &&
    state.inspected==null && state.guided && selectable(objects.get(state.selected))?String(state.selected):'';
  canvas.dataset.inspectedFiberId=active?String(id):'';
  preview.dataset.activeFiberId=canvas.dataset.activeFiberId;
  locator.dataset.fiberId=canvas.dataset.inspectedFiberId;
  if(active){
    const bounds=assets.reviewBounds.get(id);
    const corrected=assets.correctedPaths[id];
    const detailed=(state.guided && obj.manual===null) || state.inspected!=null;
    const size=Math.max(1,1/scale);
    drawLocator(locatorCtx,bounds,scale,SELECTION_BLUE);
    const mask=state.showOverlay?reviewMask(id):null;
    if(!mask)drawLocator(previewCtx,bounds,scale,SELECTION_BLUE);
    if(mask){
      previewCtx.save();
      // Expand the mask outward and clear its interior from the selection layer.
      const offset=Math.max(1,1.25/scale);
      for(const [dx,dy] of [[-offset,0],[offset,0],[0,-offset],[0,offset]])
        previewCtx.drawImage(mask.surface,mask.x+dx,mask.y+dy);
      previewCtx.globalCompositeOperation='destination-out';
      previewCtx.drawImage(mask.surface,mask.x,mask.y);
      previewCtx.restore();
      if(state.mode==='review' && !corrected)drawSamples(assets.centerlines[id],'rgba(12,24,42,.65)',size);
    }
    if(state.mode==='review'){
      if(corrected)drawSavedCenterline(id,scale);
      else if(obj.centerline_locked){
        locatorCtx.fillStyle=SECTION_COLORS.unmodified;
        for(const [x,y] of assets.centerlines[id]||[])locatorCtx.fillRect(x,y,1,1);
        if(!mask)drawSamples(assets.centerlines[id],SECTION_COLORS.unmodified,size);
      }
      if(detailed && (mask || corrected)){
        drawSamples(assets.diameterPoints[id],'#ffca36',size);
        previewCtx.lineWidth=1.5/scale;
        previewCtx.strokeStyle='#102039';
        for(const [x,y] of obj.endpoints){
          previewCtx.beginPath();previewCtx.arc(x+.5,y+.5,4/scale,0,2*Math.PI);previewCtx.stroke();
        }
      }
    }
  }
  if(correctionPreview())drawCorrection(scale);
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
  state.correctionNotice='';
  const token=window.crypto.randomUUID?window.crypto.randomUUID():Date.now()+'-'+Math.random();
  state.queue.push(Object.assign({action,token},extra));
  reconcile(previous);status(action==='select'?'Updating review target…':saveStatus());pump();
  return true;
}
function classify(id,action,extra={}){
  if(!editable() || state.inspected!=null || state.mode!=='review' || !selectable(objects.get(id)))return;
  state.exclusionNotice='';
  const before=objects.get(id).approved,priorSelection=state.selected;
  const advance=state.guided && (extra.x===undefined || state.viewMode==='review');
  const next=advance?nextReviewId(id,1,id):id;
  state.selected=next;state.reviewInitialized=true;
  state.overlapIds=[];
  if(!enqueue(action,Object.assign({fiber_id:id,next_fiber_id:next,guided:state.guided,view_mode:state.viewMode},extra))){
    state.selected=priorSelection;updateMetadata();return;
  }
  if(advance)focusSelected();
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
  state.overlapIds=[];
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
function setMode(mode){if(!editable())return;const oldMode=state.mode;state.mode=mode;state.exclusionNotice='';state.correctionNotice='';state.resolving=false;state.inspected=null;state.overlapIds=[];
  if(mode==='reference'){state.points=[];state.referenceContext=args.reference_context;}
  if(mode==='review' && oldMode==='branch'){
    const entry=state.correctionEntry;
    if(entry){state.selected=entry.selected;state.inspected=entry.inspected;}
    else if(visible(objects.get(state.selected)) && !selectable(objects.get(state.selected)))state.inspected=state.selected;
    state.correctionEntry=null;
  }else if(mode==='review' && state.guided){state.selected=nextReviewId();state.reviewInitialized=true;focusSelected();}
  if(['reference','branch'].some(item=>item===oldMode || item===mode))paintRect([0,0,canvas.width,canvas.height]);
  updateMetadata();if(mode==='review' && oldMode!=='branch')syncSelection();status(mode==='reference'?'Draw an independent reference boundary. Save reference boundary does not alter predictions.':mode==='outline'?'Trace one separated boundary, then Save outline. Backspace removes a vertex.':'Select a fiber to review.');}
$('branchMode').onclick=()=>{
  const id=state.inspected??state.selected;
  if(!editable() || !objects.get(id)?.branch_editable)return;
  state.correctionEntry={selected:state.selected,inspected:state.inspected};
  state.selected=id;state.correctionTool='removeSection';state.showCorrectionNeighbors=false;
  clearCorrectionDraft();
  setMode('branch');
  focusSelected();
  enqueue('inspect_branch',{fiber_id:id});
};
for(const [id,instruction] of Object.entries(CORRECTION_TOOLS))$(id).onclick=()=>{
  state.correctionTool=id;controls();correctionStatus(instruction);
};
$('showNeighbors').onchange=e=>{
  state.showCorrectionNeighbors=e.target.checked;paintRect([0,0,canvas.width,canvas.height]);updateMetadata();
  correctionStatus(state.showCorrectionNeighbors?'Surrounding detections shown.':'Surrounding detections hidden.');
};
function changeDraft(draft,message){
  state.correctionUndo.push(state.correctionDraft);state.correctionRedo=[];
  state.correctionDraft=draft;points();controls();correctionStatus(message);
}
$('cleanBranches').onclick=()=>enqueue('preview_cleanup',{fiber_id:state.selected,cleanup_ratio:state.cleanupSensitivity/100});
$('cleanup-settings').ontoggle=height;
$('cleanupSensitivity').oninput=e=>{
  state.cleanupSensitivity=Number(e.target.value);
  $('cleanupRatioLabel').textContent=state.cleanupSensitivity+'%';
};
function stageCleanup(indices,ratio){
  const previous=state.correctionDraft,draft=structuredClone(previous);
  for(const key of Object.keys(draft.marks))if(draft.marks[key]==='cleanBranch')delete draft.marks[key];
  let count=0;
  for(const index of indices){
    const key=sectionKey(index,0);
    if(draft.cuts[index]?.length || draft.marks[key])continue;
    draft.marks[key]='cleanBranch';count++;
  }
  draft.cleanupRatio=count?ratio:null;
  if(JSON.stringify(draft.marks)!==JSON.stringify(previous.marks) || (count && ratio!==previous.cleanupRatio)){
    state.correctionUndo.push(previous);state.correctionRedo=[];
    state.correctionDraft=draft;
  }
  state.correctionNotice=count?
    `${count} small ${count===1?'branch':'branches'} marked in red. Inspect both panes, then Apply Correction or Cancel.`:
    'No small branches proposed. Inspect the original image before marking sections yourself.';
}
$('lockCenterline').onclick=()=>{
  const action=correctionPreview()?.centerline_locked?'unlock_centerline':'lock_centerline';
  enqueue(action,{fiber_id:state.selected});
};
$('applyCorrection').onclick=()=>{
  const removals=[...correctionSections()].filter(section=>['removeSection','cleanBranch'].includes(section.mark));
  const sections=removals.map(({index,start,stop})=>[index,start,stop]);
  if(!sections.length){correctionStatus('Mark a section for removal before applying a correction.');return;}
  const cleaned=removals.filter(section=>section.mark==='cleanBranch').map(section=>section.index);
  enqueue('branch_correction',{fiber_id:state.selected,sections,
    ...(cleaned.length?{cleaned_sections:cleaned,cleanup_ratio:state.correctionDraft.cleanupRatio}:{})});
};
$('resetCorrection').onclick=()=>{
  if(correctionPreview()?.has_correction){enqueue('restore_detection',{fiber_id:state.selected});return;}
  if(draftChanged())changeDraft({cuts:{},marks:{}},'Draft cleared. The original detection is restored.');
  else correctionStatus('The original detection is already displayed.');
};
$('cancelCorrection').onclick=()=>{
  const discarded=draftChanged();
  clearCorrectionDraft();
  setMode('review');
  focusSelected();
  correctionStatus(discarded?'Unapplied changes discarded. Returned to review.':'Returned to review.');
};
function draftChanged(){
  const {cuts,marks}=state.correctionDraft;
  return Object.keys(cuts).length>0 || Object.keys(marks).length>0;
}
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
function moveHistory(action){
  if(!editable())return;
  if(state.mode!=='branch'){enqueue(action);return;}
  const undo=action==='undo';
  const [from,to]=undo?[state.correctionUndo,state.correctionRedo]:[state.correctionRedo,state.correctionUndo];
  if(from.length){
    to.push(state.correctionDraft);state.correctionDraft=from.pop();points();controls();
    correctionStatus(undo?'Draft edit undone.':'Draft edit redone.');return;
  }
  const branch=correctionPreview();
  if(!branch || draftChanged()){correctionStatus(`No more draft edits to ${action}.`);return;}
  enqueue(action,{root_id:branch.root_id});
}
$('next').onclick=()=>selectNext();$('undo').onclick=()=>moveHistory('undo');$('redo').onclick=()=>moveHistory('redo');
$('correctionUndo').onclick=()=>moveHistory('undo');$('correctionRedo').onclick=()=>moveHistory('redo');
$('clickMode').onchange=e=>{state.clickMode=e.target.value;controls();};
$('shortcuts').onchange=e=>{state.shortcuts=e.target.checked;};
$('diagnostics').onchange=e=>{
  state.diagnostics=e.target.checked;
  if(state.diagnostics)$('diagnostic-panel').open=true;
  updateMetadata();
  $('click-log').textContent=JSON.stringify(state.trace||[],null,2);height();
};
$('diagnostic-search').onsubmit=e=>{
  e.preventDefault();
  const object=objects.get(Number($('diagnostic-id').value));
  if(!ready || barrier() || state.mode!=='review')return;
  if(!visible(object)){$('diagnostic-evidence').textContent='Object is unavailable in this view. Show all detections to inspect excluded objects.';height();return;}
  state.exclusionNotice='';state.overlapIds=[];
  inspect(object);
};
$('guided').onchange=e=>{
  state.guided=e.target.checked;state.reviewInitialized=false;state.inspected=null;state.exclusionNotice='';state.overlapIds=[];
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
$('length-distribution').ontoggle=()=>{
  if(ready)updateLengthDistribution(Array.from(objects.values()).filter(o=>o.accepted));
  height();
};
zoom.oninput=()=>{state.zoom=zoom.value;resize();if(['review','branch'].includes(state.mode))focusSelected();};
function imagePosition(event,surface){
  const box=surface.getBoundingClientRect();
  return [(event.clientX-box.left)*surface.width/box.width,(event.clientY-box.top)*surface.height/box.height];
}
function edgeDistance([x,y],[ax,ay],[bx,by]){
  const dx=bx-ax,dy=by-ay;
  const t=Math.min(1,Math.max(0,((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy)));
  return Math.hypot(x-(ax+t*dx),y-(ay+t*dy));
}
function sectionDistance(point,section){
  let last=null,distance=Infinity;
  for(const current of sectionPoints(section)){
    const step=last?edgeDistance(point,last,current):Math.hypot(point[0]-current[0],point[1]-current[1]);
    distance=Math.min(distance,step);last=current;
  }
  return distance;
}
function correctAt(event,surface){
  const branch=correctionPreview();
  if(!editable() || !branch?.sections.length){correctionStatus('Wait for the selected fiber to load before editing.');return;}
  if(branch.centerline_locked){correctionStatus('Unlock the centerline before editing it.');return;}
  const point=imagePosition(event,surface).map(value=>value-.5);
  const scale=surface.getBoundingClientRect().width/surface.width,tolerance=8/scale;
  const draft=structuredClone(state.correctionDraft);
  if(state.correctionTool==='snipFiber'){
    let nearest=null,best=tolerance,bestMidpoint=Infinity;
    for(const [index,path] of branch.sections.entries())for(let cut=1;cut<path.length;cut++){
      const distance=edgeDistance(point,path[cut-1],path[cut]);
      const [x,y]=midpoint(path[cut-1],path[cut]);
      const middle=Math.hypot(point[0]-x,point[1]-y);
      if(distance<best || (distance===best && middle<bestMidpoint)){
        nearest={index,cut};best=distance;bestMidpoint=middle;
      }
    }
    if(!nearest){correctionStatus('Click closer to the fiber centerline to create a snip.');return;}
    const {index,cut}=nearest,existing=draft.cuts[index]||[];
    if(existing.includes(cut)){correctionStatus('A snip already exists here. Click another part of the centerline.');return;}
    const start=existing.filter(position=>position<cut).at(-1)??0;
    const key=sectionKey(index,start);
    let mark=draft.marks[key];
    if(mark==='cleanBranch')draft.marks[key]=mark='removeSection';
    if(mark)draft.marks[sectionKey(index,cut)]=mark;
    draft.cuts[index]=[...existing,cut].sort((a,b)=>a-b);
    changeDraft(draft,'Fiber snipped. Both sections can now be marked separately.');return;
  }
  const candidates=[...correctionSections()].map(section=>({section,distance:sectionDistance(point,section)}))
    .filter(({distance})=>distance<=tolerance).sort((a,b)=>a.distance-b.distance);
  if(!candidates.length){correctionStatus('Click closer to the fiber section you want to mark.');return;}
  if(candidates.length>1 && candidates[1].distance-candidates[0].distance<=.5/scale){
    correctionStatus('Click farther from the junction or snip to select one section.');return;
  }
  const {index,start,mark}=candidates[0].section,tool=state.correctionTool;
  const message=tool==='keepSection'?'Section retained.':'Section marked for removal.';
  if(mark===tool){correctionStatus(message);return;}
  draft.marks[sectionKey(index,start)]=tool;
  changeDraft(draft,message);
}
function inspect(obj){
  state.inspected=obj.fiber_id;
  focusSelected();updateMetadata();
}
function hitTest(event,surface){
  const [x,y]=imagePosition(event,surface);
  if(x<0 || y<0 || x>=surface.width || y>=surface.height)return null;
  const index=Math.floor(y)*assets.width+Math.floor(x),id=assets.labels[index];
  const targets=visible(objects.get(id))?[id,...(assets.overlappingIds.get(index)||[])
    .filter(fid=>visible(objects.get(fid)))]:[];
  return {x,y,id,targets};
}
function selectForInspection(obj){
  state.exclusionNotice='';
  if(editable() && selectable(obj)){
    state.inspected=null;state.selected=obj.fiber_id;state.reviewInitialized=true;
    focusSelected();updateMetadata();syncSelection();canvas.focus({preventScroll:true});
  }else inspect(obj);
}
function chooseOverlap(ids){
  state.overlapIds=ids;state.inspected=null;state.selected=null;state.reviewInitialized=true;
  state.exclusionNotice='Several masks share this pixel. Choose a fiber ID, then accept or reject it.';
  updateMetadata();syncSelection();status(state.exclusionNotice);
}
$('overlap-id').onchange=e=>{
  const obj=objects.get(Number(e.target.value));
  if(visible(obj))selectForInspection(obj);
};
originalCanvas.onclick=e=>{
  if(!ready || barrier())return;
  if(state.mode==='branch'){correctAt(e,originalCanvas);return;}
  if(state.mode!=='review')return;
  const hit=hitTest(e,originalCanvas);
  if(!hit?.targets.length)return;
  diagnostic('inspect',{surface:'original',image_xy:[hit.x,hit.y],fiber_id:hit.id});
  state.overlapIds=[];
  if(hit.targets.length>1)chooseOverlap(hit.targets);
  else selectForInspection(objects.get(hit.targets[0]));
};
canvas.oncontextmenu=e=>{if(['review','branch'].includes(state?.mode))e.preventDefault();};
canvas.onpointerdown=e=>{
  const hit=ready && !barrier() && (e.button===0 || e.button===2)?hitTest(e,canvas):null;
  down=hit?{x:e.clientX,y:e.clientY,button:e.button,pointerId:e.pointerId,id:hit.id,assetKey:committedKey}:null;
};
canvas.onpointercancel=()=>{down=null;};
canvas.onpointerup=e=>{
  const start=down;down=null;
  if(!ready || barrier() || !start || start.assetKey!==committedKey || start.pointerId!==e.pointerId ||
     start.button!==e.button || Math.hypot(e.clientX-start.x,e.clientY-start.y)>5)return;
  const hit=hitTest(e,canvas);
  if(!hit)return;
  const {x,y,id,targets}=hit,button=start.button;
  canvas.focus({preventScroll:true});
  if(['outline','reference'].includes(state.mode)){
    if(button!==0 || !editable())return;
    if(state.points.length>=512){status('Maximum 512 vertices; save or clear this outline.');return;}
    state.points.push([x,y]);points();controls();return;
  }
  if(state.mode==='branch'){
    if(button===0)correctAt(e,canvas);
    return;
  }
  if(id!==start.id)return;
  state.overlapIds=[];
  state.exclusionNotice='';
  if(targets.length>1){chooseOverlap(targets);return;}
  const obj=objects.get(targets[0]);
  diagnostic('click',{button,mode:state.mode,client_xy:[e.clientX,e.clientY],image_xy:[x,y],
    fiber_id:id,approved_before:obj?.approved??false});
  if(!editable() || e.shiftKey){if(obj)selectForInspection(obj);return;}
  if(obj?.locked_exclusion){
    state.exclusionNotice=`Fiber ${obj.fiber_id} · ${obj.locked_exclusion}`;
    if(obj.verification_excluded || state.diagnostics)inspect(obj);
    status(state.exclusionNotice);return;
  }
  state.inspected=null;
  if(!obj){
    state.selected=null;updateMetadata();
    syncSelection();
    status('No visible detected fiber at that pixel.');return;
  }
  const action=button===2?'reject':state.clickMode==='toggle' && obj.approved?'reject':'accept';
  classify(id,action,{x,y});
};
canvas.onpointermove=e=>{
  if(!ready || state.mode!=='review'){canvas.title='';return;}
  const hit=hitTest(e,canvas),obj=objects.get(hit?.targets[0]);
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
    e.preventDefault();moveHistory(key==='y'||e.shiftKey?'redo':'undo');return;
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
    const hiddenMaskPixels=data.hidden_mask_pixels||{},reviewBounds=new Map(bounds),overlappingIds=new Map();
    for(const [id,pixels] of Object.entries(hiddenMaskPixels)){
      const box=bounds.get(Number(id));
      if(!box)continue;
      const full=box.slice();
      for(const [x,y] of pixels){
        full[0]=Math.min(full[0],x);full[1]=Math.min(full[1],y);
        full[2]=Math.max(full[2],x+1);full[3]=Math.max(full[3],y+1);
        const index=y*width+x,ids=overlappingIds.get(index)||[];
        ids.push(Number(id));overlappingIds.set(index,ids);
      }
      reviewBounds.set(Number(id),full);
    }
    return {original,baseCtx,width,height,labels,bounds,reviewBounds,hiddenMaskPixels,overlappingIds,
      centerlines:data.centerlines||{},correctedPaths:data.corrected_paths||{},
      diameterPoints:data.diameter_points||{},sprites:new Map()};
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
  state.cleanupSensitivity??=60;
  let notice=data.message||'';
  if(state.inflight && data.ack_token===state.inflight.token){
    const {action}=state.inflight;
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
      notice=state.mode==='branch'?notice:'Save failed; provisional changes were restored to the confirmed state. '+notice;}
    if(data.event_ok && state.mode==='branch' && data.branch_preview &&
        (action==='inspect_branch' || data.branch_preview.fiber_id!==state.selected)){
      if(action!=='inspect_branch')state.correctionEntry=null;
      state.selected=data.branch_preview.fiber_id;
      clearCorrectionDraft();
      state.refocusAfterRender=true;
    }
    if(data.event_ok && action==='preview_cleanup' && state.mode==='branch' &&
        data.branch_preview?.fiber_id===state.selected){
      stageCleanup(data.branch_preview.cleanup_sections||[],state.inflight.cleanup_ratio);
    }
    if(data.event_ok && state.guided && state.mode!=='branch' && ['undo','redo'].includes(state.inflight.action)){
      state.reviewInitialized=false;state.syncCursorAfterRender=true;
    }
    state.inflight=null;
  }
  if(state.policy!==data.policy_key){
    if(pending().length)notice=`Selection settings changed; ${pending().length} pending previews were canceled. Check confirmed decisions in the saved history.`;
    state.queue=[];state.inflight=null;state.policy=data.policy_key;state.exclusionNotice='';state.correctionNotice='';state.overlapIds=[];
    if(state.mode==='branch'){state.mode='review';clearCorrectionDraft();state.repaintAfterReference=true;}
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
      state.overlapIds=[];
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
    for(const swatch of document.querySelectorAll('[data-review-color]'))
      swatch.style.setProperty('--swatch',`rgb(${data.review_colors[swatch.dataset.reviewColor].join(',')})`);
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
    status(pending().length?saveStatus():state.exclusionNotice||state.correctionNotice||notice||'All corrections saved. A/R/N and Undo/Redo work when the image has keyboard focus.');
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
