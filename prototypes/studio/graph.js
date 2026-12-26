/* The canvas edits real plan versions. Positions are a separate per-run preference. */
'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,label,badge,date,button:b,ib,empty,state:s,actions:A,forms:F,views:V,key,pretty}=S;
const {panel,close,foot,toast,get,post,refresh,operate,jobLink,runSummary,jump}=S;
const W=222,H=129,GAP=52,Y=171,margin=32;
const span=n=>!n||n.phase==='development'||n.title.length>15?W:180;
const versions=()=>s.flow?.versions||[];
const live=()=>s.run?.active&&!s.runId&&!s.graphState?.snapshot;
const nodeBy=id=>s.run?.nodes?.find(n=>n.id===id);
const paint=()=>s.graphState;
function position(nodes){
  const levels=new Map(),rest=new Set(nodes);
  while(rest.size){
    let advanced=false;
    for(const n of rest){
      if(n.depends_on.every(k=>levels.has(k))){
        levels.set(n.id,n.depends_on.length?Math.max(...n.depends_on.map(k=>levels.get(k)))+1:0);
        rest.delete(n);advanced=true;
      }
    }
    if(!advanced){for(const n of rest)levels.set(n.id,levels.size);break;}
  }
  const lanes={};for(const [key,level] of levels)(lanes[level]??=[]).push(key);
  const max=Math.max(1,...Object.values(lanes).map(v=>v.length)),result={};
  let offset=margin;
  const widths=new Map(nodes.map(n=>[n.id,span(n)]));
  for(const ids of Object.values(lanes)){
    ids.forEach((id,n)=>result[id]=[offset,margin+((max-ids.length)/2+n)*Y]);
    offset+=Math.max(...ids.map(id=>widths.get(id)))+GAP;
  }
  return result;
}
function curve(a,b,width=W){
  const x=a[0]+width,y=a[1]+H/2,x1=b[0],y1=b[1]+H/2;
  if(x1-x>21){
    const gap=Math.max(32,(x1-x)*.48);
    return `M${x} ${y} C${x+gap} ${y} ${x1-gap} ${y1} ${x1} ${y1}`;
  }
  const bend=y1>y?1:-1,mid=y+bend*Math.max(94,Math.abs(y1-y)/2);
  return `M${x} ${y} C${x+64} ${y} ${x+46} ${mid} ${x+5} ${mid} L${x1-12} ${mid} C${x1-59} ${mid} ${x1-62} ${y1} ${x1} ${y1}`;
}
function drawWires(){
  const g=paint(),svg=$('#wires');if(!svg)return;
  const defs=['waiting','done','running','blocked','marked'].map(c=>`<marker id="m-${c}" class="${c}" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0 0L6 3 0 6Z"/></marker>`).join('');
  const edges=[];
  g.nodes.forEach(n=>n.depends_on.forEach(src=>{
    if(!g.coords[src])return;
    const source=g.nodes.find(t=>t.id===src);
    const style=[n.id,src].includes(g.focused)?'marked':source.state==='done'?'done':
      source.state==='running'?'running':['failed','blocked'].includes(source.state)?'blocked':'waiting';
    edges.push(`<path class="wire ${style}" marker-end="url(#m-${style})" d="${curve(g.coords[src],g.coords[n.id],span(source))}"/>`);
  }));
  svg.innerHTML=`<defs>${defs}</defs>${edges.join('')}<path id="draftwire" class="wire marked" d=""/>`;
}
function dimensions(){
  const g=paint();
  g.w=Math.max(340,...g.nodes.map(n=>g.coords[n.id][0]+span(n)+margin));
  g.h=Math.max(220,...g.nodes.map(n=>g.coords[n.id][1]+height(n)+margin));
}
function transform(){
  const g=paint(),view=$('#viewport'),canvas=$('#world'),space=$('#space');if(!canvas||!view)return;
  dimensions();
  canvas.classList.toggle('distant',g.scale<.8);
  const width=Math.max(view.clientWidth,g.w*g.scale),height=Math.max(view.clientHeight,g.h*g.scale);
  // CSS min-size fills the fractional viewport. Rounding its client size back
  // into pixels here would switch both scrollbars on and off at 150% DPI.
  space.style.width=g.w*g.scale+'px';space.style.height=g.h*g.scale+'px';
  canvas.style.width=g.w+'px';canvas.style.height=g.h+'px';
  canvas.style.left=Math.max(0,(width-g.w*g.scale)/2)+'px';
  canvas.style.top=(g.autoFit&&g.fitTop!=null?g.fitTop:Math.max(0,(height-g.h*g.scale)/2))+'px';
  canvas.style.transform=`scale(${g.scale})`;
  $('#zoomlabel').textContent=Math.round(g.scale*100)+'%';
}
function zoom(factor,x,y){
  const v=$('#viewport'),g=paint(),world=$('#world');if(!world)return;
  g.autoFit=false;
  const old=world.getBoundingClientRect();
  const cx=x??v.getBoundingClientRect().left+v.clientWidth/2,cy=y??v.getBoundingClientRect().top+v.clientHeight/2;
  const fx=(cx-old.left)/g.scale,fy=(cy-old.top)/g.scale;
  g.scale=Math.min(1.9,Math.max(.16,factor));transform();
  const current=world.getBoundingClientRect();
  v.scrollLeft+=current.left+fx*g.scale-cx;v.scrollTop+=current.top+fy*g.scale-cy;
}
function fit(min=.16){
  const v=$('#viewport'),g=paint();if(!v)return;
  g.autoFit=true;dimensions();
  // Test the actual positions at the candidate scale. Even a middle lane
  // can sit underneath a toolbar at high display DPI. Shift before shrinking.
  const w=v.clientWidth,h=v.clientHeight,up=$('.canvasupper'),down=$('.canvaslower');
  const left=up.offsetLeft+up.offsetWidth+8,right=down.offsetLeft-8;
  const above=up.offsetTop+up.offsetHeight+8,below=down.offsetTop-8;
  function range(scale){
    const pad=(w-g.w*scale)/2;
    let top=0,bottom=h-g.h*scale-1;
    for(const n of g.nodes){
      const [x,y]=g.coords[n.id];
      if(pad+x*scale<left)top=Math.max(top,above-y*scale);
      if(pad+(x+span(n))*scale>right)bottom=Math.min(bottom,below-(y+height(n))*scale);
    }
    return [top,bottom];
  }
  let low=min,high=Math.max(min,Math.min(1.06,(w-2)/g.w,(h-2)/g.h));
  const [top,bottom]=range(high);
  if(top<=bottom)low=high;
  while(high-low>.001){
    const mid=(low+high)/2,[a,z]=range(mid);
    if(a<=z)low=mid;else high=mid;
  }
  g.scale=low;
  const [a,z]=range(low);
  g.fitTop=Math.max(0,Math.min(z,Math.max(a,(h-g.h*low)/2)));
  transform();v.scrollTop=0;v.scrollLeft=0;
}
function nodeProgress(n){
  const age=S.activityTime(n),what=S.activity(n)||'正在处理';
  return age>=60?'上次更新 '+S.duration(age)+' 前 · '+what:what;
}
function expanded(n){
  const g=paint();
  return !g.snapshot&&n.steps?.items?.length&&g.expanded.has(n.id);
}
const height=n=>H+(expanded(n)?n.steps.items.length*55+12:0);
function spaceForChildren(nodes,base){
  // Expanded rows are a view preference. Never persist offsets of unrelated cards.
  const placed=[],out={};
  for(const n of nodes.slice().sort((a,b)=>base[a.id][1]-base[b.id][1])){
    let [x,y]=base[n.id];
    for(const above of placed){
      if(x+span(n)+10>above.x&&x<above.right+10&&above.shift) y=Math.max(y,above.end+28);
    }
    out[n.id]=[x,y];
    placed.push({x,right:x+span(n),end:y+height(n),shift:expanded(n)||base[n.id][1]!==y});
  }
  return out;
}
function childNodes(n){
  if(!expanded(n))return '';
  return `<div class="childpins">${n.steps.items.map(step=>{
    const status=({checked:'已自测',failed:'待修复',running:'进行中',pending:'待处理'})[step.state]||'待处理';
    return `<button type="button" class="childpin ${e(step.state)}" data-action="showStep" data-task="${e(n.id)}" data-step="${e(step.id)}" title="${e(step.id+' · '+step.title+' · '+status)}">
      <span><b>${e(step.id)}</b><small>${status}</small></span><strong class="truncate">${e(step.title)}</strong></button>`;
  }).join('')}</div>`;
}
function toggleLabel(n,summary){
  if(!n.steps?.total||paint().snapshot)return `<span class="truncate" title="${e(summary)}">${e(summary)}</span>`;
  const open=expanded(n),verb=open?'收起':'展开';
  return `<button class="childtoggle" data-action="toggleSteps" data-task="${e(n.id)}" aria-expanded="${!!open}" aria-label="${verb} ${e(n.id)} 子任务" title="${e(summary)}">
    ${i('down',14)}<span>子任务 ${n.steps.checked} / ${n.steps.total}</span>${!open&&n.steps.current?`<b>${e(n.steps.current)}</b>`:''}</button>`;
}
A.toggleSteps=el=>{
  const g=paint(),id=el.dataset.task;
  if(g.expanded.has(id))g.expanded.delete(id);else g.expanded.add(id);
  draw();
};
A.allSteps=()=>{
  const g=paint(),ids=g.nodes.filter(n=>n.steps?.total).map(n=>n.id);
  g.expanded=new Set(ids.every(id=>g.expanded.has(id))?[]:ids);
  draw();
};
A.showStep=el=>{
  if(paint().suppress)return;
  return S.showTask(el.dataset.task,'detail',null,null,el.dataset.step);
};
function tile(n){
  const g=paint(),[x,y]=g.coords[n.id], title=e(n.title),fixed=g.snapshot;
  const ctl=live()?ib('editTask','edit','编辑 '+n.id,`data-task="${n.id}"`,'editnode'):'';
  const summary=n.steps?.total?'子任务 '+n.steps.checked+'/'+n.steps.total+(n.steps.current?' · '+n.steps.current+' '+n.steps.title:' · 查看进度'):
    n.state==='running'?nodeProgress(n):
     n.state==='failed'?'查看问题与实测记录':n.state==='paused'?'已暂停 · 保留当前分支':n.hold?'人工接管中':
     n.state==='done'?n.passed+' / '+n.checks+' 项实测通过':n.depends_on.length?'依赖 '+n.depends_on.join('、'):'可独立开始';
  const connector=live()&&n.phase==='development'?`<button type="button" class="outlet" data-link="${n.id}" aria-label="将 ${n.id} 设为前置任务" title="点击后选择下游节点，也可拖到下游节点">${i('add',12)}</button>`:'';
  return `<article class="tile ${e(n.state||'')} ${e(n.phase)} ${g.from===n.id?'source':''}" style="left:${x}px;top:${y}px;width:${span(n)}px;height:${height(n)}px" data-taskid="${n.id}">
     <div class="tiletop"><span>${i(n.role==='integrate'||n.phase==='integration'?'branch':n.phase==='verification'?'shield':'code',15)} ${n.id} · ${e(S.workPhase(n)||(n.phase==='development'&&n.role==='integrate'?'阶段联调':label(n.phase)))}${!fixed&&S.tierLabel(n)?' · '+e(S.tierLabel(n)):''}</span>${!fixed?badge(n.hold?.state||n.state):''}</div>
     <button type="button" class="nodetitle" data-task="${n.id}" data-action="viewTask" title="${title}">${title}</button>
     <div class="tilebottom">${toggleLabel(n,summary)}${ctl}</div>${childNodes(n)}
     ${connector}
  </article>`;
}
// The canvas can be scaled down to show a large project. Keep the current
// work and the route into a product decision at the normal interface size.
function liveWork(g){
  const box=$('#livework');
  if(!box)return;
  const parts=[];
  if(!g.snapshot&&!g.from&&!s.runId){
    const questions=s.job?.decisions_waiting||[];
    for(const q of questions){
      parts.push(`<button class="worklink needsinput" type="button" data-action="decisions" data-uid="${e(q.uid)}" title="${e(q.question)}">
        <b>${i('people',16)} 待讨论 · ${e(q.task)}</b><span class="truncate">${e(q.question)}</span>${i('next',15)}</button>`);
    }
    for(const n of g.nodes){
      if(!['running','failed'].includes(n.state)||questions.some(q=>q.task===n.id||q.affected?.includes(n.id)))continue;
      const step=n.steps?.items?.find(t=>t.id===n.steps?.current),failed=n.state==='failed';
      const title=step?.title||n.title;
      const action=step?`data-action="showStep" data-step="${e(step.id)}"`:'data-action="viewTask"';
      parts.push(`<button class="worklink${failed?' waiting':''}" type="button" ${action} data-task="${e(n.id)}" title="${e(title)}">
        <b>${i(failed?'alert':'pulse',16)} ${failed?'受阻':'进行中'} · ${e(step?.id||n.id)}</b>
        <span class="truncate">${e(title)}</span>${i('next',15)}</button>`);
    }
  }
  const markup=parts.join('');
  if(g.work!==markup){
    g.work=markup;box.innerHTML=markup;
    box.hidden=!parts.length;
    $('.canvasfoot').hidden=!!parts.length;
  }
}
function draw(initial=false){
  const g=paint();
  if(!$('#tiles'))return;
  g.nodes=g.snapshot?g.snapshot.tasks:s.run.nodes;
  let base=position(g.nodes);for(const k of Object.keys(base))if(g.custom[k])base[k]=g.custom[k];
  if(!g.expanded){
    const first=g.nodes.find(n=>n.steps?.total&&['failed','running'].includes(n.state))||g.nodes.find(n=>n.steps?.total);
    g.expanded=new Set(first?[first.id]:[]);
  }
  g.coords=spaceForChildren(g.nodes,base);
  $('#tiles').innerHTML=g.nodes.map(tile).join('');
  const geometry=JSON.stringify([g.coords,g.nodes.map(height)]);
  drawWires();if(initial||(g.autoFit&&g.geometry!==geometry))fit();else transform();
  g.geometry=geometry;
  const done=g.nodes.filter(n=>n.state==='done').length;
  $('#graphprogress').innerHTML=g.snapshot?'历史编排 · v'+g.snapshot.version:
    `<strong>${done} / ${g.nodes.length}</strong> 项完成 · 并行中 ${g.nodes.filter(n=>n.state==='running').length} 项`;
  const current=s.run.plan_ref.version;
  $('#versionPicker').innerHTML=versions().map(v=>`<option value="${v.version}" ${(g.snapshot?.version||current)===v.version?'selected':''}>编排 v${v.version}${current===v.version?' · 当前':''}</option>`).join('');
  const units=g.nodes.filter(n=>n.steps?.total);
  const button=!g.snapshot&&units.length?b('allSteps','list',units.every(n=>expanded(n))?'收起子任务':'展开子任务','small'):'';
  $('#moregraph').innerHTML=`${live()?b('lead','chat','找主理人','small'):''}${button}${b('reviewHistory','history','变更记录','small')}
    ${live()?b('rethink','people','技术复议','small')+b('addTask','add','加任务','primary small'):''}`;
  $('#hinttext').innerHTML=g.from?`已选择 ${e(g.from)}，点击一个开发节点建立依赖。 ${b('unselect','close','取消','small')}`:
    g.snapshot?'正在查看历史任务定义。切回当前版本可查看运行状态。':
    live()?'点击任务查看详情　·　拖动排版　·　从右侧连接点关联前置任务':'点击任务查看过程与产物　·　拖动排版　·　按住 Ctrl 滚动缩放';
  $('#canvas').classList.toggle('connecting',!!g.from);
  liveWork(g);
}
function focusTile(id){
  const g=paint(),node=$('.tile[data-taskid="'+CSS.escape(id)+'"]');if(!node)return;
  g.focused=id;drawWires();
  node.scrollIntoView({block:'center',inline:'center',behavior:'smooth'});
  $$('.tile').forEach(t=>t.classList.toggle('focused',t===node));
}
async function saveLayout(){
  const g=paint();
  if(g.snapshot)return;
  try{await post('layout',{run:s.job.run_id,positions:g.custom});}
  catch(err){S.messageError(err);}
}
function dragStart(ev){
  const g=paint(),el=ev.target.closest('.tile'),view=$('#viewport');
  if(ev.button!==0||ev.target.closest('.editnode,.childpins,.childtoggle')||!view)return;
  const id=el?.dataset.taskid,port=ev.target.closest('[data-link]');
  const begin={x:ev.clientX,y:ev.clientY,left:view.scrollLeft,top:view.scrollTop,origin:id?g.coords[id]:null};
  let moved=false;
  g.dragging=true;
  function move(ev){
    const dx=ev.clientX-begin.x,dy=ev.clientY-begin.y;
    if(!moved&&Math.abs(dx)+Math.abs(dy)<5)return;
    moved=true;
    if(!port)g.autoFit=false;
    if(port){
      const r=$('#world').getBoundingClientRect(),to=[(ev.clientX-r.left)/g.scale,(ev.clientY-r.top)/g.scale-H/2];
      $('#draftwire')?.setAttribute('d',curve(begin.origin,to));return;
    }
    if(!id){view.scrollLeft=begin.left-dx;view.scrollTop=begin.top-dy;return;}
    el.classList.add('moving');
    const snap=n=>Math.max(10,Math.min(99000,Math.round(n/8)*8));
    const pos=g.coords[id]=[snap(begin.origin[0]+dx/g.scale),snap(begin.origin[1]+dy/g.scale)];
    el.style.left=pos[0]+'px';el.style.top=pos[1]+'px';
    drawWires();
  }
  function end(ev){
    window.removeEventListener('pointermove',move);
    window.removeEventListener('pointerup',end);window.removeEventListener('pointercancel',end);
    g.dragging=false;
    if(g!==paint()||!$('#canvas'))return;
    if(moved){g.suppress=true;setTimeout(()=>g.suppress=false,60);}
    if(port){
      const other=document.elementFromPoint(ev.clientX,ev.clientY)?.closest('.tile')?.dataset.taskid;
      if(moved&&other&&other!==id){g.from=id;connect(other);}
      else{g.from=g.from===id?null:id;draw();}
    }else if(moved&&id){
      el.classList.remove('moving');g.custom[id]=g.coords[id];transform();saveLayout();
    }else if(id&&!ev.target.closest('button')){if(g.from)connect(id);else openNode(id);}
  }
  window.addEventListener('pointermove',move);window.addEventListener('pointerup',end);window.addEventListener('pointercancel',end);
}
function openNode(id){
  const g=paint();
  if(g.snapshot){
    const n=g.nodes.find(n=>n.id===id);
    panel(id+' · '+n.title,`<div class="diabody stack"><p>前置任务　${e(n.depends_on.join('、')||'无')}</p><pre>${e(n.completion_condition)}</pre></div>`,{sub:'编排 v'+g.snapshot.version+' 记录',symbol:'graph'});return;
  }
  S.showTask(id);
}
function connect(target){
  const g=paint(),src=g.from;g.from=null;draw();
  if(src===target)return;
  const node=nodeBy(target);
  if(node.phase!=='development'){toast('集成和验收会自动接入全部开发分支。');return;}
  const deps=node.depends_on,has=deps.includes(src);
  editTask(target,false,{depends:has?deps.filter(x=>x!==src):[...deps,src],text:(has?'取消':'增加')+' '+src+' 对 '+target+' 的前置依赖'});
}
V.graph=()=>{
  const root=$('#content');
  if(!s.run){
    root.innerHTML=`<div class="page"><div class="pagetitle"><h1>执行画布</h1></div><div class="card pregraph">${empty('graph','编排前的准备工作','确认产品方案后，主理人将根据依赖生成可编辑的任务图。',jobLink(s.job.gate==='spec'?'proposal':'home',s.job.gate==='spec'?'阅读方案':'查看项目进度','arrow','btn primary'))}
    <div class="paths">${(s.job.groups||[]).map(g=>`<button data-action="pathGroup" data-group="${e(g.id)}"><b>${e(g.id)} 组</b><span>${e(g.focus)}</span>${badge(g.finished?'done':'running')}</button>`).join('')}</div></div></div>`;
    return;
  }
  root.innerHTML=`<div class="graphwrap">
    <div class="between graphheader"><div class="row gap12"><h1>执行画布</h1><select aria-label="编排版本" id="versionPicker"></select><span id="graphprogress" class="muted"></span></div>
    <div class="row wrap" id="moregraph"></div></div>
    <div class="card" id="canvas"><div id="viewport"><div id="space"><div id="world">
    <svg id="wires" aria-hidden="true"></svg><div id="tiles"></div></div></div></div>
    <div class="canvasupper">${b('jumpToWork','focus','定位当前任务','small')}${b('taskList','list','任务列表','small')}</div>
    <div class="canvaslower">
      ${ib('zoomOut','minus','缩小')}<button id="zoomlabel" data-action="zoomReset">100%</button>${ib('zoomIn','add','放大')}
      <span class="vline"></span>${ib('fit','fit','适应窗口')}${ib('arrange','graph','自动排列')}
    </div></div>
    <div id="livework" role="group" aria-label="正在跟进的任务" hidden></div>
    <div class="between canvasfoot"><span id="hinttext"></span><span>${i('branch',15)} ${e(s.run.id)}</span></div></div>`;
  const run=s.run.id;
  const keep=s.graphState?.run===run?s.graphState:null;
  s.graphState={run,expanded:keep?.expanded,nodes:s.run.nodes,custom:{...(s.flow?.positions||{})},coords:{},scale:1,snapshot:null};
  const view=$('#viewport');view.addEventListener('pointerdown',dragStart);
  view.addEventListener('wheel',ev=>{
    if(!ev.ctrlKey&&!ev.metaKey)return;ev.preventDefault();zoom(paint().scale*(ev.deltaY>0 ? .92 : 1.08),ev.clientX,ev.clientY);
  },{passive:false});
  $('#versionPicker').onchange=async ev=>{
    const v=Number(ev.target.value),g=paint();
    try{g.snapshot=v===s.run.plan_ref.version?null:await get('history',{version:v});
      g.custom=g.snapshot?{}:{...(s.flow?.positions||{})};g.from=null;draw(true);}
    catch(err){S.messageError(err);}
  };
  draw(true);
  if(keep&&!keep.autoFit){paint().autoFit=false;paint().scale=keep.scale;transform();}
  const resize=new ResizeObserver(()=>{if(view.isConnected&&paint()&&!paint().dragging)paint().autoFit?fit():transform();});resize.observe(view);
  S.disposeView=()=>resize.disconnect();
};
S.refreshGraph=changed=>{
  if(!s.run)return;
  if(!$('#viewport')){V.graph();return;}
  if(changed&&!paint().dragging&&!paint().from)draw();
  if(!paint().snapshot){
    for(const el of $$('#tiles .tile.running')){
      const n=nodeBy(el.dataset.taskid),hint=$('.tilebottom .truncate',el);
      if(!n||!hint||n.steps?.total)continue;
      const title=nodeProgress(n);
      if(hint.title!==title){hint.title=title;hint.textContent=title;}
    }
  }
};
A.pathGroup=el=>{s.currentGroup=el.dataset.group;s.docKind='groups';jump('proposal');};
A.viewTask=el=>{if(paint().suppress)return;if(paint().from)connect(el.dataset.task);else openNode(el.dataset.task);};
A.unselect=()=>{paint().from=null;draw();};
A.zoomOut=()=>zoom(paint().scale/1.12);
A.zoomIn=()=>zoom(paint().scale*1.12);
A.zoomReset=()=>zoom(1);A.fit=()=>fit();
A.arrange=async()=>{paint().custom={};draw(true);await saveLayout();};
A.jumpToWork=()=>{
  const g=paint(),n=['running','failed','ready','blocked'].map(x=>g.nodes.find(t=>t.state===x)).find(Boolean)||g.nodes.at(-1);
  if(n){if(g.scale<.85)zoom(.96);focusTile(n.id);}
};
A.taskList=()=>{
  panel('任务列表',`<div class="diabody">${paint().nodes.map(n=>`<button data-action="goNode" data-task="${n.id}" class="feedrow"><span class="symbol">${n.id}</span><div><b>${e(n.title)}</b><p>${n.depends_on.length?'依赖 '+e(n.depends_on.join('、')):'可独立开始'}</p></div>${n.state?badge(n.state):''}${i('next')}</button>`).join('')}</div>`,{symbol:'list',kind:'wide'});
};
A.goNode=el=>{close();focusTile(el.dataset.task);openNode(el.dataset.task);};

function editTask(id,adding=false,defaults={}){
  const node=nodeBy(id);
  if(!node||!s.run?.active){toast('历史任务只读。可以从已交付版本创建下一轮。');return;}
  const version=s.run.plan_ref.version;
  s.editPlan={id,version,adding,run:s.run.id,request_id:key(),job:s.jobId};
  const deps=defaults.depends??(adding?[]:node.depends_on);
  const allowDeps=adding||node.phase==='development';
  const choices=s.run.nodes.filter(n=>n.phase==='development'&&(adding||n.id!==id));
  const inputs=choices.map(n=>`<label class="choice"><input type="checkbox" name="dep" value="${n.id}" ${deps.includes(n.id)?'checked':''}><span>${n.id} · ${e(n.title)}</span>${badge(n.state)}</label>`).join('');
  panel(adding?'添加任务':'调整 '+id+' 的安排',`<form data-form="planEdit" id="changeform"><div class="diabody formgrid">
    <label>任务名称<input name="title" required value="${adding?'':e(node.title)}" placeholder="要完成的具体工作"></label>
    <label>负责角色<input name="role" value="${adding?'develop':e(node.role)}" required></label>
    <label>完成条件与验证方式<textarea name="completion_condition" required rows="3" placeholder="怎样证明这个任务完成了？">${adding?'':e(node.completion_condition)}</textarea></label>
    ${allowDeps?`<fieldset><legend>前置任务</legend>${inputs||'<p class="hint">暂无其他开发任务。</p>'}<p class="hint">不勾选即可独立开始。集成节点会自动收集开发分支。</p></fieldset>`:
       '<div class="tip">合并与验收的依赖由开发分支自动计算。此处可以调整职责和验证要求。</div>'}
    <label>调整原因<input name="text" required value="${e(defaults.text||'')}" placeholder="例如，先复用已经完成的登录模块"></label>
    ${!adding&&node.temporary&&node.state!=='done'?`<div class="between"><small>临时任务可撤回，保留原分支和执行记录。</small>${b('withdrawTask','minus','撤回临时任务','small quiet danger',`data-task="${e(id)}"`)}</div>`:''}
    <div id="preview" class="tip" hidden></div>
    </div><div class="diafoot">${b('close','','取消')}${b('planPreview','graph','预览影响')}<button type="submit" class="btn primary">应用变更</button></div></form>`,
    {symbol:'graph',kind:'editing',focus:adding?'[name=title]':'[name=text]',sub:'基于编排 v'+version+' · 不更改已确认的产品要求'});
  $('#changeform').oninput=()=>{$('#preview').hidden=true;};
}
function editBody(){
  const form=$('#changeform'),{id,version,adding,request_id,run}=s.editPlan,node=nodeBy(id);
  const values=new FormData(form);
  if(!node||run!==s.run?.id)throw new Error('当前运行已改变，请重新打开编排。');
  const body={task:id,version,run,request_id,text:String(values.get('text')).trim()};
  const fields={};
  for(const k of ['title','role','completion_condition']){
    const value=String(values.get(k)).trim();if(adding||node[k]!==value)fields[k]=value;
  }
  if(adding)body.repair=fields.title;
  if(Object.keys(fields).length)body.fields=fields;
  const next=values.getAll('dep');
  if(adding||node.phase==='development'&&(next.length!==node.depends_on.length||next.some(x=>!node.depends_on.includes(x)))){
    body.depends_on=next;
  }
  if(!body.fields&&!body.repair&&!body.depends_on)throw new Error('还没有修改任务或依赖。');
  return body;
}
A.editTask=el=>editTask(el.dataset.task);
A.viewPastTask=el=>S.prompts({scope:'task',node:el.dataset.task});
A.withdrawTask=async el=>{
  const id=el.dataset.task,from=nodeBy(id),dialog=s.editPlan;
  const to=s.run.nodes.find(n=>n.depends_on.includes(id))||s.run.nodes.find(n=>n.phase==='integration');
  if(!from?.temporary||!to||!live())throw new Error('编排已变更，请重新查看。');
  const body={task:to.id,withdraw:id,version:dialog.version,run:s.run.id,request_id:key()};
  const scope=await post('preview',body);
  if(dialog!==s.editPlan||!el.isConnected)return;
  s.withdrawal=body;
  const active=scope.busy.length>0,restore=scope.tasks.filter(n=>scope.affected.includes(n.id));
  panel('撤回 '+id+' · '+from.title,`<form data-form="withdraw" class="editing"><div class="diabody formgrid">
   <p>工作台将保留本次尝试、代码与对话。撤回后，分支不会合入交付版本。${e(to.id)} 会接到你的说明。</p>
   <div class="tip"><b>重新核对</b>${restore.map(n=>`<p>${e(n.id)}　${e(n.title)} · ${n.depends_on.length?'依赖 '+e(n.depends_on.join('、')):'独立开始'}</p>`).join('')}
   <p>保留成果　${e(scope.retained.join('、')||'无其他节点')}</p></div>
   ${active?`<div class="warningbox">${e(scope.busy.join('、'))} 正在写入。请等待完成，或进入节点接管并停止本次调用。</div>`:
   `<label>撤回依据与后续安排<textarea name="text" rows="3" required placeholder="说明为何不再需要该任务，后续怎样验证。"></textarea></label>`}
   </div>${active?`<div class="diafoot">${b('close','','返回画布')}</div>`:foot('撤回并更新编排','','minus')}</form>`,
   {symbol:'graph',kind:'editing',sub:'编排 v'+body.version+' · 撤回影响预览'});
};
F.withdraw=async data=>{
  const body=s.withdrawal;
  if(!body||s.run?.id!==body.run||!data.text?.trim())throw new Error('请核对编排和调整依据。');
  await operate('amend',{...body,text:data.text.trim()});
  close();await refresh();
  toast('已撤回 '+body.withdraw+'，原记录可在变更记录查看。');
};
A.addTask=()=>editTask(s.run.nodes.find(n=>n.phase==='integration')?.id,true);
A.planPreview=async()=>{
  const scope=await post('preview',editBody());
  const box=$('#preview');if(!box)return;
  box.innerHTML=`<b>${scope.new_task?'新增 '+e(scope.new_task)+'，':''}影响 ${scope.affected.length} 个节点</b>
    <p>需要重新核对　${e(scope.affected.join('、'))}</p>
    <p>保留成果　${e(scope.retained.join('、')||'无其他节点')}</p>
    ${scope.busy.length?`<p class="danger">${e(scope.busy.join('、'))} 仍在运行，待写入结束后应用。</p>`:''}`;
  box.hidden=false;box.scrollIntoView({block:'nearest'});
};
F.planEdit=async()=>{
  const body=editBody();
  const result=await operate('amend',body);
  close();await refresh();
  toast('编排已更新，保留 '+(result.impact?.retained?.length??0)+' 个无关节点。');
  if($('#viewport'))focusTile(result.impact?.new_task||body.task);
};
A.rethink=el=>{
  if(!s.run?.active)return;
  const selected=el.dataset.task||s.run.nodes.find(n=>n.state==='failed')?.id||s.run.nodes.find(n=>n.state==='running')?.id;
  s.reviewAtOpen={request_id:key(),version:s.run.plan_ref.version,run:s.run.id};
  panel('发起技术复议',`<form data-form="review"><div class="diabody formgrid">
      <label>针对哪个节点<select name="task">${s.run.nodes.map(n=>`<option value="${n.id}" ${n.id===selected?'selected':''}>${n.id} · ${e(n.title)}</option>`).join('')}</select></label>
      <label>需要重新讨论的问题<textarea name="question" required rows="5" placeholder="说明遇到的情况、证据或想比较的替代方案…"></textarea></label>
      <div class="tip">独立评审会比较实现方案，主理人可据此更新技术规划、调整依赖或添加修复任务。若节点仍在写入，结论先保存在变更记录中。</div>
      </div>${foot('交给主理人','','send')}</form>`,{kind:'editing',symbol:'people',focus:'textarea'});
};
F.review=async data=>{
  await post('review',{...s.reviewAtOpen,...data});
  close();toast('已发起技术复议，可在执行画布的变更记录中查看。');await refresh();
};
function changeSummary(r){
  return `<div class="qa"><div class="between"><b>${e(r.task)} · ${e(r.question)}</b>${badge(r.state)}</div><small>${date(r.updated,'full')} · ${r.automatic?'主理人发起':'人工发起'}</small>
    ${r.opinion?`<details><summary>独立评审意见</summary><div class="markdown compact">${S.markdown(pretty(r.opinion)).html}</div></details>`:''}
    ${r.decision?`<p><b>技术决定　</b>${e(r.decision.agreement)}</p><p><b>执行与复验　</b>${e(r.decision.strategy)}</p>`:''}
    ${r.note?`<p>${e(r.note)}</p>`:''}
    ${r.scope?`<small>保留节点　${e(r.scope.retained?.join('、')||'无')}</small>`:''}
    ${r.state==='proposed'&&s.run.active?b('applyDecision','check','应用结论','small primary',`data-id="${e(r.uid)}"`):''}</div>`;
}
A.reviewHistory=async()=>{
  const flow=await get('workflow');s.flow=flow;
  const reviews=flow.reviews||[],changes=flow.changes||[];
  panel('变更记录',`<div class="diabody"><div class="between"><h3>技术复议</h3>${b('reviewHistory','repeat','刷新','small')}</div>
    ${reviews.map(changeSummary).join('')||'<p class="hint">本轮还没有发起复议。</p>'}
    <hr><h3>调整时间线</h3>
    ${changes.map(row=>`<div class="qa"><b>${row.kind==='plan.adjusted'?'编排 v'+row.payload.before+' → v'+row.payload.version:'修订技术规划'} · ${e(row.task)}</b>
    <p>${e(row.payload.reason)}</p>
    <small>${date(row.created,'full')} ${row.payload.new_task?'· 新增 '+e(row.payload.new_task):''}${row.payload.withdrawn?'· 撤回 '+e(row.payload.withdrawn):''}${row.payload.retained?' · 保留 '+row.payload.retained.length+' 项':''}</small>
    ${row.payload.withdrawn?b('viewPastTask','chat','查看 '+row.payload.withdrawn+' 的对话','small',`data-task="${e(row.payload.withdrawn)}"`):''}</div>`).join('')||'<p class="hint">编排尚未调整。</p>'}
   </div>`,{symbol:'history',kind:'wide'});
};
A.applyDecision=async el=>{
  const item=await post('apply',{request_id:el.dataset.id,run:s.run.id});
  if(item.state!=='applied')throw new Error(item.note||'当前无法应用。');
  close();await refresh();toast('已修订当前规划。');
};
Object.assign(S,{editTask,position});
})(Studio);
