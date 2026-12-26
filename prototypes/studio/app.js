'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,button:b,ib,badge,label,date,num,key,empty,state:s,actions:A,forms:F,views:V}=S;
const owner=sessionStorage.seOwner||(sessionStorage.seOwner=key());
const $panel=$('#panel'), $pop=$('#popover');
let timer=0, controller, tickBusy=false, toastTimer=0;
Object.assign(s,{owner,projects:[],filters:{scope:'all',keyword:'',view:localStorage.cardView||'grid'},generation:0});
const statusLabel=j=>j.decision_wait?'等待产品决定':j.status==='gate'?({design:j.visual_chat?.reselect?'可返回确认':'等你选稿',boundary:'等你回答',spec:'等你确认',plan:'待确认编排'}[j.gate]||'等你确认'):label(j.status);
const toast=(t,error=false)=>{
  const bar=$('#notice');if($panel.open)$panel.append(bar);else document.body.append(bar);
  bar.className=error?'show error':'show';
  bar.innerHTML=i(error?'alert':'ok',17)+'<span>'+e(t)+'</span>';
  clearTimeout(toastTimer);toastTimer=setTimeout(()=>bar.className='',error?6800:3200);
};
const params=o=>new URLSearchParams(Object.entries(o).filter(([,v])=>v!=null)).toString();
const scoped=(url,scope=s.scope)=>scope&&url.startsWith('/workspace/')?'/lib/'+scope+url:url;
async function request(url,body,signal,scope=s.scope){
  const headers={'X-Window-Id':owner};
  const file=body instanceof Blob;
  if(body)headers['Content-Type']=file?'application/octet-stream':'application/json';
  const res=await fetch(scoped(url,scope),{signal,method:body?'POST':'GET',body:file?body:body?JSON.stringify(body):undefined,headers,cache:'no-store'});
  const data=await res.json().catch(()=>({}));
  if(!res.ok||data.error?.code&&data.error?.message&&!data.id){
    const err=new Error(data.error?.message||data.message||'工作台暂时无法处理这次操作。');
    err.status=res.status;err.code=data.code;err.details=data.error?.details;throw err;
  }
  return data;
}
const get=(view,extra={},signal)=>request('/workspace/studio?'+params({view,job:s.jobId,...extra}),null,signal);
const post=(action,data={})=>request('/workspace/studio',{action,job:s.jobId,...data});
const jobRequest=(suffix,body)=>request('/workspace/steward/'+s.jobId+(suffix?'/'+suffix:''),body);
const outcome=(view,data={},signal)=>request('/workspace/outcome?'+params({view,project:s.job.project_id,run:s.runId||s.job.run_id,...data}),null,signal);
const operate=(intent,data={})=>request('/workspace/outcome',{project:s.job.project_id,run:s.runId||s.job.run_id,
  intent,owner,request_id:key(),...data});
const go=route=>{if(route===location.hash.slice(1))routeNow();else location.hash=route;};
const projectRoute=(id,part='home',scope=s.scope)=>'w/'+id+'/'+(scope?scope+'/':'')+part;
const cardRoute=(c,part='home')=>projectRoute(c.id,part,c.library||'');
const sameCard=(c,id,scope)=>(c.library||'')===(scope||'')&&(c.id===id||c.versions?.some(v=>v.id===id));
const mount=(id,signal)=>id?request('/native/hub/activate/'+id,{},signal):Promise.resolve();
const forCard=async(scope,action,data)=>{
  await mount(scope);
  return request('/workspace/studio',{action,...data},null,scope);
};
const link=(route,name,symbol='',cls='',attrs='')=>`<a class="${cls}" href="#${e(route)}" ${attrs}>${i(symbol)}<span>${e(name)}</span></a>`;
const jump=(part,from=s.jobId)=>go(projectRoute(from,part));
const download=(name,text,mime='text/plain;charset=utf-8')=>{
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text],{type:mime}));a.download=name.replace(/[<>:"/\\|?*\x00-\x1f]/g,'_');
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),20000);
};
function popup(el,html){
  $pop.hidden=false;$pop.innerHTML=html;const r=el.getBoundingClientRect();
  $pop.style.left=Math.max(8,Math.min(innerWidth-$pop.offsetWidth-12,r.right-$pop.offsetWidth))+'px';
  $pop.style.top=Math.max(8,r.bottom+$pop.offsetHeight+12<innerHeight?r.bottom+6:r.top-$pop.offsetHeight-6)+'px';
  $('button, a',$pop)?.focus();
}
function panel(title,html,{kind='',symbol='',focus='',sub=''}={}){
  S.stopCompare?.(s.inspector);
  s.modalId=null;
  if($panel.contains($('#notice')))document.body.append($('#notice'));
  $panel.className=kind;
  $panel.innerHTML=`<div class="diahead"><div class="row gap12">${symbol?`<div class="symbol">${i(symbol,20)}</div>`:''}<div><h2 id="diatitle">${e(title)}</h2>${sub?`<small>${e(sub)}</small>`:''}</div></div>${ib('close','close','关闭')}</div>${html}`;
  if(!$panel.open)$panel.showModal();
  $('#notice').className='';
  if(focus)$(focus,$panel)?.focus();
}
const close=()=>{S.stopCompare?.(s.inspector);if($panel.contains($('#notice')))document.body.append($('#notice'));if($panel.open)$panel.close();$panel.className='';$panel.replaceChildren();s.modalId=null;};
const foot=(submit='保存',extra='',ico='')=>`<div class="diafoot">${extra}${b('close','','取消','quiet')}<button class="btn primary" type="submit">${i(ico,17)}${e(submit)}</button></div>`;
const messageError=err=>{
  if(err?.name==='AbortError')return;
  const text=err?.message||String(err);
  if($panel.open){
    let note=$('.validation',$panel);
    if(!note){note=document.createElement('div');note.className='validation';$('.diahead',$panel)?.after(note);}
    note.textContent=text;
  }else toast(text,true);
};
function activate(target,operation){
  if(target?.dataset.working==='1')return;
  if(target){target.dataset.working='1';target.setAttribute('aria-busy','true');target.disabled=true;}
  return Promise.resolve().then(operation).catch(messageError).finally(()=>{
    if(target){target.disabled=false;delete target.dataset.working;target.removeAttribute('aria-busy');}
  });
}
document.addEventListener('click',event=>{
  const el=event.target.closest('[data-action]');
  if(!event.target.closest('#popover')||el)$pop.hidden=true;
  if(!el||el.disabled)return;
  const fn=A[el.dataset.action];
  if(!fn)return;
  event.preventDefault();
  activate(el,()=>fn(el,event));
});
document.addEventListener('submit',event=>{
  const form=event.target,fn=F[form.dataset.form];event.preventDefault();
  if(!fn||form.dataset.working==='1')return;
  form.dataset.working='1';const data=Object.fromEntries(new FormData(form));
  activate(event.submitter||$('[type=submit]',form),()=>fn(data,form,event.submitter)).finally(()=>delete form.dataset.working);
});
$panel.addEventListener('cancel',ev=>{ev.preventDefault();close();});
$panel.addEventListener('click',ev=>{if(ev.target===$panel&&!$panel.classList.contains('editing')){
  const r=$panel.getBoundingClientRect();if(ev.clientX<r.left||ev.clientY<r.top||ev.clientX>r.right||ev.clientY>r.bottom)close();
}});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape'){$pop.hidden=true;}
  const ctr=event.ctrlKey||event.metaKey;
  if(ctr&&event.key.toLowerCase()==='k'&&!$panel.open){event.preventDefault();searchAll();}
  if(ctr&&event.key==='Enter'&&event.target.form){event.preventDefault();event.target.form.requestSubmit();}
  if(event.key==='Enter'&&event.target.matches('textarea[data-send]')&&!event.shiftKey&&!event.isComposing&&!ctr){
    event.preventDefault();event.target.form.requestSubmit();
  }
});
function branding(){
  return `<a class="brand" href="#projects" title="项目列表"><img src="/desktop/mark.svg" alt="" width="35" height="35"><div>SE-Agent<small>研发工作台</small></div></a>`;
}
const topNav=[['projects','项目列表','grid'],['activity','最近动态','history'],['cost','用量与费用','chart']];
const subNav=[['home','项目概览','home'],['atelier','视觉与技能','panels'],['proposal','企划与规划','document'],['graph','执行画布','graph'],['artifacts','产物与测试','folder'],['versions','版本与迭代','branch'],['knowledge','资料与经验','panels'],['usage','项目用量','chart']];
function shell(){
  const sub=!!s.jobId, entries=sub?subNav:s.unified?[topNav[0],['progress','进度总览','pulse'],...topNav.slice(1)]:topNav;
  const recent=s.projects.filter(c=>c.id&&!c.archived).slice(0,5);
  const cli=s.library?.provider;
  const route=p=>sub?projectRoute(s.jobId,p):p;
  const title=entries.find(x=>x[0]===s.page)?.[1]||'执行器设置';
  const settings=s.scope?'settings/'+s.scope:'settings';
  if(s.unified)window.chrome?.webview?.postMessage({action:'libraryTitle',name:sub?s.title+' · '+title:'研发工作台 · '+title});
  $('#rail').innerHTML=branding()+`<div class="navbody">${sub?
    `${link('projects','全部项目','back','backlink')}<div class="navlabel">工作空间</div>`:
    `<div class="railcreate">${b('new','add','新建项目','primary')}</div>`}
    <div class="navstack">${entries.map(([id,name,ic])=>link(route(id),name,ic,'navitem'+(s.page===id?' chosen':''),s.page===id?'aria-current="page"':'')).join('')}</div>
    ${sub?`<div id="railstatus"></div>`:recent.length?`<div class="navlabel split">最近项目</div><div class="recent">${recent.map(c=>link(cardRoute(c),c.title,c.pinned?'star':'folder','navitem',`title="${e(c.title)}"`)).join('')}</div>`:''}
    </div>
    <div class="railbottom">${link(settings,s.scope?'当前项目库设置':'执行器设置','settings','navitem '+(s.page==='settings'?'chosen':''))}
    <button class="profile" type="button" data-action="environment" title="查看能力自检及本机配置"><div class="cli-icon">${i('terminal',19)}</div><div><strong>${e(cli?label(cli)+' CLI':'尚未接入 CLI')}</strong>
    <small><i class="dot ${s.library?.capabilities?.ready?'green':''}"></i>${s.library?.capabilities?.ready?'已通过自检':cli?'本机执行器':'查看设置'}</small></div>${i('next',14)}</button></div>`;
  $('#top').innerHTML=`<div class="row crumb">${ib('rail','panels','展开或收起导航')}<span class="vline"></span>${sub?
    `${link('projects','项目')}${i('next',14)}<b title="${e(s.title)}">${e(s.title)}</b>${i('next',14)}<span>${e(title)}</span>`:
    `<span>本地工作台</span>${i('next',14)}<b>${e(title)}</b>`}</div>
    <div class="row gap12">${sub?S.previewButton?.(s.jobId,s.scope,'','small topPreview')||'':''}<button class="quick" data-action="search">${i('search',15)}<span>搜索项目</span><kbd>Ctrl K</kbd></button>
    <div id="topactions"></div>${s.catalog&&window.chrome?.webview?ib('monitor','pulse','进度总览 · 查看各项目库'):''}${ib('refresh','repeat','刷新数据')}</div>`;
  document.title=(sub?s.title+' · ':'')+title+' · SE-Agent';
}
function projectSummary(){
  const visible=s.projects.filter(c=>!c.archived);
  const busy=visible.filter(c=>['running','pausing'].includes(c.status)).length;
  const decisions=visible.filter(c=>c.choices?.length||['gate','paused','failed'].includes(c.status)).length;
  const divider='<span class="middot">·</span>';
  return visible.length?`共 ${visible.length} 个项目${divider}${busy} 个执行中${divider}${decisions} 个待处理`:s.catalog?.recent?.length?'打开已有项目，或新建项目开始讨论。':'从一个需求开始，跟进从讨论到交付的每一步。';
}
function nextAction(c){
  if(!c.id)return '';
  let target='home',title='进入工作空间',symbol='next';
  if(c.choices?.length)return link(cardRoute(c),'参与讨论','people','nextproject choice-link','data-action="cardDecision" data-job="'+e(c.id)+'" data-library="'+e(c.library||'')+'"');
  if(c.status==='completed'){target='versions';title='查看交付';symbol='box';}
  else if(c.gate==='design'){target='atelier';title='查看提案';symbol='panels';}
  else if(c.gate==='spec'){target='proposal';title='阅读方案';symbol='document';}
  else if(c.gate==='boundary'){title='回答反问';symbol='chat';}
  else if(['paused','failed','gate'].includes(c.status)){title='查看原因';symbol='pulse';}
  else if(c.run){target='graph';title='跟进画布';symbol='graph';}
  return link(cardRoute(c,target),title,symbol,'nextproject',`title="${e(c.title)} · ${title}"`);
}
function card(c,idx,view=s.filters.view){
  const d=`data-job="${e(c.id)}" data-library="${e(c.library||'')}"`;
  const p=c.progress||{},total=Object.values(p).reduce((a,v)=>a+v,0),done=p.done||0;
  const desc=c.description?.replace(/^(#+\s*|-\s+)/gm,'').replace(/\s+/g,' ').trim();
  const route=c.id?cardRoute(c):'';
  const dest=c.id?`href="#${route}"`:`data-action="legacy" data-project="${e(c.project)}" href="#"`;
  const hue=['blue','azure','indigo','teal'][idx%4];
  const phase=c.status==='completed'?'已建立版本':c.gate==='boundary'?'小组反问':c.gate==='spec'?'方案确认':label(c.stage);
  const tag=c.choices?.length?badge('gate',c.choices.length+' 项等你决定'):c.status==='running'?badge(c.status,'自动处理中'):badge(c.status,statusLabel(c));
  const pins=`<div class="cardoptions">${c.id?ib('projectMenu','more','项目操作',d):''}</div>`;
  const work=c.status==='running'?(c.active_tasks||[]):[];
  const active=c.choices?.length?c.choices.map(x=>x.task).join('、')+' · 产品取舍':work.length?work[0].title:phase;
  const more=work.length>1?`<span class="morework">+${work.length-1}</span>`:'';
  const about=work.map(t=>t.id+' · '+t.title).join('\n')||c.activity||phase;
  const meter=total?`<span>${done} / ${total} 项</span>`:'';
  const count=total?`<progress max="${total}" value="${done}" aria-label="任务完成进度"></progress>`:'';
  const clock=`<span>${i('clock',14)}${e(date(c.updated))}</span>${c.pinned?i('star',14):''}`;
  return `<article class="card projectcard ${view} ${hue}" data-library="${e(c.library||'')}">
    <div class="uniticon">${i(c.status==='completed'?'box':'folder',23)}</div>
    <div class="cardname"><h3><a ${dest} title="${e(c.title)}">${e(c.title)}</a></h3><small>${c.phase?'第 '+c.phase+' 轮':'历史库'}${c.provider?' · '+e(label(c.provider)):''}</small></div>
    ${view==='grid'?`${pins}
      <p class="excerpt" title="${e(desc)}">${e(desc||'用户需求')}</p>
      <div class="cardprogress" title="${e(about)}"><div class="between">
        <div class="row">${tag}<span class="phase">${e(active||'查看历史')}</span>${more}</div>${meter}</div>${count}</div>
      <div class="cardbottom">${clock}<span class="grow"></span>${nextAction(c)}${S.previewButton?.(c.id,c.library)||''}</div>`:
    `<div class="badgerow">${c.choices?.length?nextAction(c):tag}</div>
      <div class="cardprogress"><div class="between"><span class="phase">${e(phase||'查看历史')}</span>${meter}</div>${count}</div>
      <div class="cardbottom">${clock}${S.previewButton?.(c.id,c.library)||''}</div>${pins}`}</article>`;
}
function renderCards(){
  const {scope,keyword,view}=s.filters;
  const cards=s.projects.filter(c=>{
    if(scope==='archived'?!c.archived:c.archived)return false;
    if(scope==='pinned'&&!c.pinned)return false;
    if(scope==='running'&&!['running','pausing'].includes(c.status))return false;
    if(scope==='gate'&&!c.choices?.length&&!['gate','paused','failed'].includes(c.status))return false;
    if(scope==='completed'&&c.status!=='completed')return false;
    return (c.title+' '+c.description).toLowerCase().includes(keyword.trim().toLowerCase());
  });
  const main=$('#cards');if(!main)return;
  main.className='cards '+view;
  $('#projectSummary').innerHTML=projectSummary();
  const html=cards.length?cards.map((c,n)=>card(c,n)).join(''):empty('search','没有符合条件的项目','换个关键词或查看其他分组。',b('clearFilters','repeat','清除筛选'));
  if(main._list!==html){
    const current=document.activeElement;
    const active=main.contains(current)?[current.getAttribute('href'),current.dataset.job]:[];
    main.innerHTML=html;main._list=html;
    if(active.length){
      const next=$$('a,button',main).find(el=>active[0]?el.getAttribute('href')===active[0]:active[1]&&el.dataset.job===active[1]);
      next?.focus({preventScroll:true});
    }
  }
  $$('#filters button').forEach(el=>el.classList.toggle('active',el.dataset.scope===scope));
  $$('[data-view]').forEach(el=>el.classList.toggle('active',el.dataset.view===view));
}
function currentLibrary(){
  const catalog=s.catalog;
  if(!catalog){
    if(!s.library?.selected_library)return '';
    return `<div class="tip row wrap"><strong>${e(s.library.selected_library)}</strong><span class="grow">工作台将更改保存在所选库中。${s.library.library_backup?'打开前已自动备份。':''}</span>${s.library.library_backup?b('dataFolder','folder','查看备份位置','small'):''}</div>`;
  }
  if(s.unified)return s.unavailable?.length?`<div class="tip row wrap">${i('alert',15)} 有 ${s.unavailable.length} 个旧库暂时不可用，其他项目仍可使用。${b('manageLibraries','folder','查看位置','small')}</div>`:'';
  const title=catalog.external?'当前项目库':'本机默认项目库';
  return `<div class="librarypath">
    <div class="row wrap"><strong>${title}</strong>
    ${s.library.library_backup?`<span class="backupstatus">${i('ok',14)} 已自动备份</span>`:''}
    <span class="grow"></span>
    ${catalog.external?b('defaultLibrary','home','返回默认库','small quiet'):''}
    ${s.library.library_backup?b('dataFolder','history','查看备份位置','small quiet'):''}
    ${b('currentFolder','folder','所在文件夹','small quiet')}${ib('copyLibrary','copy','复制主数据库完整路径')}</div>
    <div class="dbpath" title="${e(catalog.path)}">${e(catalog.path)}</div>
    ${catalog.notice?`<small>${e(catalog.notice)}</small>`:''}</div>`;
}
function libraryLink(item){
  const attrs=`data-id="${e(item.id)}"`;
  const brief=item.path.split(/[\\/]/).slice(-2).join(' / ');
  return `<div class="libitem${item.available?'':' missing'}">
    <button class="libopen" type="button" data-action="${item.available?'openRecent':'library'}" ${attrs} title="${e(item.path)}">
      <span class="symbol">${i(item.available?'folder':'alert',20)}</span>
      <span><strong>${e(item.name)}</strong><small>${item.available?e(brief):'文件已移动或暂不可用，重新选择'}</small></span>
      ${i('next',16)}</button>${ib('libraryMenu','more','管理快捷入口 · '+item.name,attrs)}</div>`;
}
function recentLibraries(){
  if(s.unified)return '';
  const list=s.catalog?.recent;
  if(!list?.length)return '';
  return `<section class="otherlibs" aria-labelledby="libheading">
      <div class="row"><h2 id="libheading">其他项目库</h2><span class="libcount">${list.length}</span></div>
      <p>在独立窗口打开，保留各自的对话、任务和版本。恢复运行中的任务可能使用执行器额度。</p>
      <div class="libgrid">${list.map(libraryLink).join('')}</div>
    </section>`;
}
const libraryMatches=keyword=>s.unified?'':(s.catalog?.recent||[]).filter(c=>(c.name+' '+c.path).toLowerCase().includes(keyword)).map(libraryLink).join('');
V.progress=()=>{
  if(!s.unified){go('projects');return;}
  $('#content').innerHTML='<iframe title="进度总览" id="progress-frame" src="/desktop/overview"></iframe>';
};
let pendingDecision=null,projectPosition=0;
A.cardDecision=el=>{
  const {job,library:scope}=el.dataset;
  pendingDecision={job,scope};
  go(projectRoute(job,'home',scope));
};
let pendingIssue=null;
function openTarget(target){
  const match=typeof target==='string'&&/^(default|[a-f0-9]{24}):([a-f0-9]{32}):(project|task|workflow|cli):(0|[1-9][0-9]{0,14})$/.exec(target);
  if(!match)return;
  const [,library,job,kind,seq]=match,scope=library==='default'?'':library;
  if((kind==='project')!==(seq==='0'))return;
  if($panel.open||$$('textarea').some(el=>el.value.trim())||
      $$('input').some(el=>el.type!=='hidden'&&el.value!==el.defaultValue&&el.matches(':focus'))){
    toast('已保留当前面板和输入。完成后关闭面板，再从进度总览定位。');return;
  }
  const card=s.projects.find(c=>sameCard(c,job,scope));
  const route=projectRoute(job,kind==='project'&&card?.run?'graph':'home',scope);
  pendingIssue=kind==='project'?null:{job,scope,kind,seq:Number(seq)};
  go(route);
}
window.addEventListener('message',event=>{
  if(event.origin!==location.origin||event.source!==$('#progress-frame')?.contentWindow)return;
  if(event.data?.action==='openTarget')openTarget(event.data.target);
});
async function enterLibrary(id){
  if(id&&!/^[a-f0-9]{24}$/.test(id))throw new Error('请重新选择本机项目。');
  const generation=s.generation;
  const other=id?await request('/native/hub/projects'):await request('/workspace/studio?view=projects',null,null,'');
  if(s.generation!==generation)return;
  const items=other.projects.filter(c=>(c.library||'')===(id||'')&&!c.archived&&c.id);
  if(items.length===1)return go(cardRoute(items[0]));
  s.filters.scope='all';s.filters.keyword='';
  go('projects');
  if(!items.length&&id)toast('这里没有可用的活跃项目。可以在已归档或项目位置里查看。');
}
A.manageLibraries=()=>panel('项目位置',`<div class="diabody stack">
  <p>新建项目保存在默认库。已加入的旧项目直接读写原库，打开前自动备份。移除入口不会删除记录。</p>
  <div class="librarypath"><div class="row wrap"><strong>默认项目库</strong><span class="grow"></span>
    ${b('currentFolder','folder','所在文件夹','small quiet')}${ib('copyLibrary','copy','复制默认数据库路径')}</div>
    <div class="dbpath">${e(s.catalog?.path)}</div></div>
  <div class="libgrid">${(s.catalog?.recent||[]).map(libraryLink).join('')}</div>
  </div><div class="diafoot">${b('library','folder','加入已有项目','primary')}</div>`,{symbol:'folder'});
V.projects=()=>{
  const total=s.projects.filter(c=>!c.archived).length;
  const has=s.projects.length>0;
  const linked=!s.unified&&!!s.catalog?.recent?.length;
  const filters=[['all','全部'],['pinned','已置顶'],['running','执行中'],['gate','待处理'],['completed','已交付'],['archived','已归档']];
  $('#content').innerHTML=`<div class="page library"><div class="pagetitle"><div><h1>我的项目</h1>
    <p id="projectSummary">${projectSummary()}</p></div>
    <div class="row wrap">${s.unified?b('manageLibraries','settings','项目位置','quiet'):''}${window.chrome?.webview?b('library','folder',s.unified?'打开已有项目':'打开历史库'):''}${has||linked?b('new','add','新建项目','primary large'):''}</div></div>
    ${currentLibrary()}
    ${!total&&!linked?`<div class="welcome">
    <div><small>SE-AGENT  /  WORKSPACE</small><h2>从这里开始第一个项目</h2><p>把目标告诉主理人。小组会讨论方案、提出关键问题，等你确认后自动开发、联调和验收。</p>
    <div class="row">${b('new','add','创建项目','primary large')}${b('environment','terminal','检查执行器','large')}</div></div>
    <img src="/desktop/diagram.svg" alt=""></div>
    <div class="intro">${[['chat','讨论产品','在项目对话中提出目标，回答影响范围与体验的问题。'],['document','核对方案','阅读企划与技术规划，有界面时可试用关键页面。'],['graph','跟进与迭代','沿画布查看分支、运行结果和交付版本，随时介入。']].map(([ic,title,detail])=>`<article class="card"><span class="symbol">${i(ic,21)}</span><h3>${title}</h3><p>${detail}</p></article>`).join('')}</div>`:''}
    ${has?`<div class="toolbar"><div class="tabs" id="filters">${filters.map(([k,n])=>b('filter','',n,'tab',`data-scope="${k}"`)).join('')}</div>
      <div class="row"><label class="inputsearch">${i('search',16)}<input id="localfilter" value="${e(s.filters.keyword)}" placeholder="筛选项目" aria-label="筛选项目"></label>
      <div class="seg">${ib('view','grid','卡片视图','data-view="grid"')}${ib('view','list','列表视图','data-view="list"')}</div></div></div><div id="cards"></div>`:''}
    ${recentLibraries()}
  </div>`;
  if(has){$('#localfilter').oninput=ev=>{s.filters.keyword=ev.target.value;renderCards();};renderCards();}
};
V.activity=()=>{
  const jobs=s.projects.filter(c=>c.id).sort((a,b)=>b.updated-a.updated);
  $('#content').innerHTML=`<div class="page"><div class="pagetitle"><div><h1>最近动态</h1><p>每个项目最近一次状态变化</p></div></div><div class="card activity">${jobs.length?jobs.map(c=>`<a class="feedrow" href="#${cardRoute(c)}"><span class="symbol">${i('pulse')}</span><div><b>${e(c.title)}</b><p>${e(c.activity)}</p></div>${badge(c.status,statusLabel(c))}<small>${e(date(c.updated))}</small>${i('next')}</a>`).join(''):empty('clock','暂无项目活动','开始项目后，主理人会在这里同步最近进展。')}</div></div>`;
};
function searchAll(){
  panel('搜索项目',`<div class="diabody"><label class="inputsearch wide">${i('search')}<input id="searchbox" placeholder="项目名或需求关键词" autocomplete="off" aria-label="搜索项目"></label><div id="matches"></div></div>`,{kind:'searchpanel',focus:'#searchbox'});
  const update=()=>{$('#matches').innerHTML=s.projects.filter(c=>c.id&&(c.title+' '+c.description).toLowerCase().includes($('#searchbox').value.toLowerCase())).map(c=>`<a class="feedrow" href="#${cardRoute(c)}" data-action="follow"><span class="symbol">${i('folder')}</span><div><b>${e(c.title)}</b><p>${e(c.description)}</p></div>${badge(c.status,statusLabel(c))}</a>`).join('')+libraryMatches($('#searchbox').value.toLowerCase())||empty('search','没有匹配项目');};
  $('#searchbox').oninput=update;$('#searchbox').onkeydown=ev=>{if(ev.key==='Enter')$('#matches a,#matches .libopen')?.click();};update();
}
S.interfaceChoice=()=>`<label>设计与专业技能<select name="ui_preview">
  <option value="adaptive">由主理人按项目安排设计和验证方式</option>
  <option value="auto">先写企划 · 按需补充界面试用</option>
  <option value="concept">先比较软件界面 · 推荐技能与可点击候选</option>
  <option value="art">先选视觉方向 · 对话出图、多图参考与连续改稿</option>
  <option value="skills">只推荐技能 · 跳过视觉提案</option><option value="on">生成可点击的关键页面</option><option value="off">只写企划与技术规划</option>
  </select><small>主理人会根据最需要验证的体验安排对照图、可点击试用或开发中的实测。可在对话中调整。不会自动花费绘图额度或确认开发。</small></label>
  <label class="ds-permit"><input type="checkbox" name="skill_network" value="yes"> 允许推荐技能时用主理人拟定的技术关键词搜索 GitHub。也可稍后手动搜索。</label>`;
function newProject(){
  const provider=(s.homeLibrary||s.library)?.provider;
  panel('新建项目',`<form data-form="new" class="dialogform">
    <div class="diabody formgrid">
    <label>项目名称 <small>可选</small><input name="title" maxlength="180" placeholder="例如，实验室设备预约系统"></label>
    <label>你想做什么<textarea name="goal" required rows="6" placeholder="描述要解决的问题、使用者和你期望看到的结果。可以暂时保留不确定的问题。"></textarea></label>
    <div class="row gap12 tip">${i('graph',19)}<span>小组讨论并反问，生成企划书和技术规划。你确认产品方案后，团队自动开发和验收。</span></div>
    ${S.interfaceChoice()}
    ${S.accessFields()}
    ${provider==='codex'?S.modelFields(null):''}
    <details><summary>协作、预算与项目位置</summary><div class="formgrid detailsbody">
    <div class="two"><label>讨论小组 <small>可选</small><input type="number" name="groups" placeholder="由主理人决定" min="2" step="1"><small>组间独立互评，数量受本轮预算约束</small></label>
    <label>同时开发的任务<select name="parallel"><option value="0">自动</option>${[1,2,3,4,5,6].map(n=>`<option value="${n}">${n} 项</option>`).join('')}</select></label></div>
    ${budgetFields({max_calls:160,max_seconds:14400})}
    ${fallbackFields()}
    <label>对技术或产品的偏好 <small>可选</small><textarea name="guidance" rows="2" placeholder="仅写你已有的偏好，其他交给主理人决定"></textarea></label>
    <label>项目来源<select name="intent"><option value="new">从空目录开始</option><option value="existing">在已有的本地 Git 仓库上迭代</option></select></label>
    <label>代码目录 <small>新建项目可留空，已有仓库请填写绝对路径</small><div class="row"><input name="directory" autocomplete="off" placeholder="默认使用独立的项目目录">${nativeButton('directory')}</div></label>
    <label>交付目录 <small>可选</small><div class="row"><input name="delivery" autocomplete="off" placeholder="项目以外的交付目录">${nativeButton('delivery')}</div></label>
    </div></details>
    <div class="hint">工作台会在本机调用 CLI、创建独立分支并运行程序。只使用你信任的代码和依赖。</div></div>
    ${provider?foot('开始讨论',`<span class="grow muted row">${i('terminal',16)} ${e(label(provider))} CLI</span>`,'arrow'):
    `<div class="diafoot"><small class="grow">需要先接入可运行的 CLI。</small>${b('environment','settings','配置执行器','primary')}</div>`}
    </form>`,{symbol:'folder',kind:'newproject editing',focus:'[name=goal]'});
  $('select[name=intent]',$panel).onchange=ev=>{$('[name=directory]',$panel).required=ev.target.value==='existing';};
}
function fallbackFields(){
  return s.library?.provider==='codebuddy'?`<div class="switchbox">
    <label><input name="use_backup" type="checkbox"> 本轮 CodeBuddy 积分用完后，允许 Codex 接续项目</label>
    <div class="backupoptions"><label>备用模型<input name="backup_model" value="gpt-6.2-sol" spellcheck="false"></label>
    <small>仅在额度耗尽后调用。届时会向本机 Codex CLI 提供项目内容、执行真实自检并使用该账户用量。沿用本轮总预算。</small></div></div>`:'';
}
function fallbackPolicy(data){
  if(!data.use_backup)return null;
  const model=data.backup_model?.trim();
  if(!model)throw new Error('请指定备用模型。');
  return {provider:'codex',model,authorized:true};
}
function nativeButton(field){
  return window.chrome?.webview?ib('chooseFolder','folder','选择文件夹',`data-field="${field}"`):'';
}
function budgetFields(limits){
  return `<div class="two"><label>调用上限（次）<input required type="number" min="1" max="2147483647" name="max_calls" value="${e(limits.max_calls)}"></label>
    <label>累计时间上限（分钟）<input required type="number" min="1" max="35791394" name="minutes" value="${Math.ceil(limits.max_seconds/60)}"></label></div>
    <small class="hint">并行任务的时间分别计入预算，达到上限后保留现场。</small>`;
}
F.new=async(data,form)=>{
  if(!data.goal.trim())throw new Error('请描述你想完成的项目。');
  if(data.intent==='existing'&&!data.directory.trim())throw new Error('请指定已有 Git 仓库的绝对路径。');
  const settings={studio:true,mode:'real',engine:'outcome',gates:['spec'],discussion_mode:'poker',ui_preview:data.ui_preview||'auto',skill_network:data.skill_network==='yes',
    research_mode:data.research_mode||'local',task_models:S.modelValues(data),
    max_calls:Number(data.max_calls),max_seconds:Number(data.minutes)*60,parallel:Number(data.parallel),
    quota_fallback:fallbackPolicy(data),group_count:Number(data.groups),guidance:data.guidance.trim(),directory:data.directory.trim(),
    repository_intent:data.intent,delivery_directory:data.delivery.trim()};
  const job=await request('/workspace/steward',{markdown:data.goal.trim(),settings},null,'');
  try{if(data.title.trim())await forCard('','project',{title:data.title,job:job.id});}
  catch(err){toast('项目已创建，名称可在列表中修改。',true);}
  close();s.filters.scope='all';s.filters.keyword='';go(projectRoute(job.id,'home',''));
};
A.projectMenu=el=>{
  const c=s.projects.find(c=>sameCard(c,el.dataset.job,el.dataset.library));
  if(!c)return;
  const item=(op,sym,text)=>b('projectAction',sym,text,'menuitem',`data-job="${e(c.id)}" data-library="${e(c.library||'')}" data-op="${op}"`);
  popup(el,item('title','edit','重命名')+item('pinned','star',c.pinned?'取消置顶':'置顶项目')+
    item('archived','archive',c.archived?'移回项目列表':'归档项目'));
};
A.projectAction=async el=>{
  const {job,op,library}=el.dataset;const c=s.projects.find(c=>sameCard(c,job,library));
  if(op==='title'){
    panel('项目名称',`<form data-form="rename"><div class="diabody"><input name="job" type="hidden" value="${e(job)}"><input name="library" type="hidden" value="${e(library||'')}"><input name="title" required maxlength="180" value="${e(c.title)}" aria-label="项目名称"></div>${foot()}</form>`,{kind:'compact editing',focus:'[name=title]'});return;
  }
  await forCard(library,'project',{job,[op]:!c[op]});await refresh();
  if(op==='archived')toast(c.archived?'项目已移回列表':'项目已归档，运行状态和历史记录保持不变。');
};
F.rename=async ({library,...data})=>{await forCard(library,'project',data);close();await refresh();};
function locationState(){
  const route=location.hash.slice(1).split('/');
  const work=route[0]==='w'&&/^[a-f0-9]{32}$/.test(route[1]);
  const scopedPage=work&&route.length===4||route[0]==='settings'&&route.length===2;
  const scope=scopedPage?route[work?2:1]:'';
  if((scopedPage&&!/^[a-f0-9]{24}$/.test(scope))||(work&&route.length>4))return {scope:'',job:null,page:'projects'};
  const view=route[scope?3:2];
  return {scope,job:work?route[1]:null,page:work?(subNav.some(([k])=>k===view)?view:'home'):
    (V[route[0]]&&['settings','projects','progress','activity','cost'].includes(route[0])?route[0]:'projects')};
}
function showError(error){
  if(error.code==='occupied'){
    const c=s.projects.find(v=>sameCard(v,s.jobId,s.scope));
    if(c&&s.unified&&s.scope&&s.jobId){
      s.card=c;s.title=c.title||'项目进度';s.job=null;
      shell();
      $('#rail').innerHTML=branding()+'<div class="navbody">'+link('projects','全部项目','back','backlink')+
        '<div class="navlabel">只读查看</div><div class="navstack">'+link('progress','进度总览','pulse','navitem')+
        link('cost','项目用量','chart','navitem')+'</div></div>';
      $('#top .crumb span:last-child').textContent='实时进度 · 只读';
      $('#topactions').innerHTML=(window.chrome?.webview?b('wakeOwner','external','回到完整工作台','small primary'):'')+
        b('retryOpen','repeat','重新连接','small');
      document.title=s.title+' · 实时进度 · SE-Agent';
      const content=$('#content');
      content.className='view-progress';
      const frame=document.createElement('iframe');
      frame.id='progress-frame';frame.title='项目实时进度';
      frame.src='/desktop/overview?'+params({library:s.scope,job:s.jobId});
      content.replaceChildren(frame);
      return;
    }
    $('#content').innerHTML=empty('history',c?.title||'项目已在旧版运行',error.message,
      link('projects','全部项目','back','btn')+b('monitor','pulse','查看进度')+b('retryOpen','repeat','重试','primary'));
    return;
  }
  $('#content').innerHTML=empty('alert','暂时无法读取工作台',error.message,link('projects','全部项目','back','btn')+b('retryOpen','repeat','重新载入'));
}
async function loadProjects(signal,scope=s.scope){
  const read=(view,lib='')=>request('/workspace/studio?view='+view,null,signal,lib);
  const home=await read('projects');
  if(signal?.aborted)return;
  const unified=!!home.unified;
  const [catalog,extra]=await Promise.all([
    home.has_catalog&&(unified||window.chrome?.webview)?read('libraries'):null,
    unified?request('/native/hub/projects',null,signal):null
  ]);
  if(signal?.aborted)return;
  const all=[...home.projects,...(extra?.projects||[])].sort((a,b)=>
    Number(!!b.pinned)-Number(!!a.pinned)||(b.updated||0)-(a.updated||0));
  s.unified=unified;s.projects=all;s.catalog=catalog;s.unavailable=extra?.issues||[];s.library=home;s.homeLibrary=home;
  if(scope){
    if(!unified||!catalog?.recent.some(v=>v.id===scope))throw new Error('找不到这个项目的位置。请在项目列表重新选择工作台主数据库。');
    await mount(scope,signal);
    if(signal?.aborted)return;
    const selected=await read('projects',scope);
    if(signal?.aborted)return;
    s.library=selected;
  }
  if(!unified&&catalog&&(catalog.external||home.projects.length)){
    const name=home.projects.length===1?home.projects[0].title:catalog.path.split(/[\\/]/).slice(-2).join(' / ');
    window.chrome.webview.postMessage({action:'libraryTitle',name});
  }
}
async function routeNow(){
  const old=s.jobId,oldScope=s.scope;
  const generation=++s.generation;
  clearTimeout(timer);controller?.abort();controller=new AbortController();const signal=controller.signal;
  close();$pop.hidden=true;S.disposeView?.();S.disposeView=null;S.visualDesk?.dispose();
  const route=locationState();
  if(s.page==='projects')projectPosition=$('#content').scrollTop;
  const decision=pendingDecision;
  pendingDecision=null;
  const issue=pendingIssue;
  pendingIssue=null;
  s.jobId=route.job;s.scope=route.scope;s.page=route.page;s.routeError=false;
  if(old!==s.jobId||oldScope!==s.scope){
    s.runId=null;s.job=null;s.run=null;s.docs=null;s.graphState=null;s.docKind=null;s.files=null;
    s.docOpen=null;s.releases=null;s.currentGroup=null;s.flow=null;s.inspector=null;s.card=null;
  }
  $('#content').innerHTML='<div class="boot"><span class="spin"></span> '+(s.scope?'正在打开原项目，保留已有记录…':'读取中…')+'</div>';
  try{
    await loadProjects(signal,s.scope);if(signal.aborted)return;
    s.card=s.projects.find(c=>sameCard(c,s.jobId,s.scope));s.title=s.card?.title||'项目工作空间';
    shell();
    $('#content').className='view-'+s.page;$('#content').scrollTop=0;
    $('#content').innerHTML='<div class="boot"><span class="spin"></span> 读取中…</div>';
    if(s.jobId)await S.loadWorkspace(signal);
    if(signal.aborted)return;
    await V[s.page](signal);
    if(!signal.aborted&&s.page==='projects')$('#content').scrollTop=projectPosition;
    if(!signal.aborted&&decision?.job&&decision.job===s.jobId&&decision.scope===(s.scope||'')&&!$panel.open){
      if(s.job?.decisions_waiting?.length)await S.openDiscussion();
      else toast('这项讨论已处理。');
    }
    if(!signal.aborted&&issue&&issue.job===s.jobId&&issue.scope===(s.scope||'')&&s.page==='home'&&!$panel.open)
      await S.revealIssue(issue.kind,issue.seq);
  }catch(err){
    if(!signal.aborted){s.routeError=true;shell();showError(err);}
  }finally{
    if(generation===s.generation&&!s.routeError)schedule();
  }
}
function schedule(){
  clearTimeout(timer);
  const active=s.job&&['running','pausing'].includes(s.job.status);
  timer=setTimeout(()=>tick(false),document.hidden?15000:active?3200:8400);
}
async function tick(force){
  const current=s.generation;
  if(tickBusy&&!force){schedule();return;}
  tickBusy=true;
  try{
    if(s.jobId){
      await S.updateWorkspace(controller.signal,force);
    }else if(['projects','activity'].includes(s.page)){
      if(!force&&(!$pop.hidden||$panel.open))return;
      const old=s.projects,prior=s.catalog;await loadProjects(controller.signal);if(current!==s.generation)return;
      if(!force&&(!$pop.hidden||$panel.open)){s.projects=old;s.catalog=prior;return;}
      const changed=JSON.stringify(prior)!==JSON.stringify(s.catalog);
      if(force||changed||JSON.stringify(old)!==JSON.stringify(s.projects)){
        if(s.page==='projects'&&$('#cards')&&!changed&&!force&&s.projects.length&&old.filter(c=>!c.archived).length===s.projects.filter(c=>!c.archived).length){
          if($pop.hidden&&!$panel.open)renderCards();
        }else if(!$panel.open&&document.activeElement?.id!=='localfilter'){
          shell();V[s.page]();
        }
      }
    }else if(force)await routeNow();
    document.body.classList.remove('disconnected');
  }catch(err){
    if(err.name!=='AbortError'){
      if(force||!document.body.classList.contains('disconnected'))messageError(err);
      document.body.classList.add('disconnected');
    }
  }finally{tickBusy=false;if(current===s.generation)schedule();}
}
const refresh=()=>tick(true);
Object.assign(A,{
  new:newProject, search:searchAll, close, follow:el=>{close();go(el.hash.slice(1));},
  rail:()=>{document.body.classList.toggle('mini');localStorage.mini=document.body.classList.contains('mini')?'1':'0';},
  retryOpen:()=>routeNow(),environment:()=>{close();go(s.scope?'settings/'+s.scope:'settings');},refresh:()=>s.routeError||$('.boot')||(!s.job&&s.jobId)?routeNow():refresh(),
  filter:el=>{s.filters.scope=el.dataset.scope;renderCards();},
  view:el=>{localStorage.cardView=s.filters.view=el.dataset.view;renderCards();},
  clearFilters:()=>{s.filters.scope='all';s.filters.keyword='';V.projects();},
  library:()=>s.unified?panel('打开已有项目',`<div class="diabody stack">
    <p>选择旧工作台的 <b>workbench.sqlite3</b>。库里的项目会和现有项目一起显示在这里，保留各自的对话、任务和历史版本。</p>
    <div class="tip">仅选择你信任的本机文件。进入工作空间前会自动备份，未完成的任务可能恢复执行并使用额度。</div>
    <p>如果手中只有源代码，请新建项目并选择「已有 Git 仓库」。</p>
    </div><div class="diafoot">${b('chooseLibrary','folder','选择主数据库','primary')}</div>`,{symbol:'folder'}):panel('打开历史工作台',`<div class="diabody stack">
    <p>选择旧版工作台的主数据库，通常叫 <b>workbench.sqlite3</b>。源码、项目文件和已交付的版本会保留在原来的位置。</p>
    <div class="tip">新窗口会先在本机备份数据库与配套 CLI 记录，再继续读写原库。可以恢复的任务会自动接着运行，可能使用执行器额度。请先退出占用这个库的旧程序，只选可信的工作台文件。</div>
    <p class="muted">如果你要继续开发已有代码，请在新建项目时选择已有 Git 仓库。</p>
    </div><div class="diafoot">${b('chooseLibrary','folder','选择主数据库','primary')}</div>`,{symbol:'history'}),
  monitor:()=>s.unified?go('progress'):window.chrome?.webview?.postMessage({action:'monitor'}),
  wakeOwner:()=>{if(s.scope&&s.unified)window.chrome?.webview?.postMessage({action:'wakeOwner',id:s.scope});},
  currentFolder:()=>window.chrome?.webview?.postMessage({action:'currentFolder'}),
  defaultLibrary:()=>window.chrome?.webview?.postMessage({action:'defaultLibrary'}),
  copyLibrary:async el=>{
    const path=el.dataset.id?s.catalog?.recent.find(v=>v.id===el.dataset.id)?.path:s.catalog?.path;
    if(!path)throw new Error('请刷新后重新选择。');
    await navigator.clipboard.writeText(path);toast('已复制主数据库路径');
  },
  openRecent:el=>{
    const id=el.dataset.id;
    close();if(s.unified)return enterLibrary(id);
    window.chrome?.webview?.postMessage({action:'recentLibrary',id});
  },
  libraryMenu:el=>{
    const d=`data-id="${e(el.dataset.id)}"`;
    const buttons=b('copyLibrary','copy','复制数据库路径','quiet',d)+b('forgetLibrary','minus','只移除快捷入口','quiet',d);
    if($panel.open)panel('管理快捷入口',`<div class="diabody stack">${buttons}</div>`);
    else popup(el,buttons);
  },
  forgetLibrary:async el=>{
    const updated=await post('forget_library',{id:el.dataset.id});
    close();s.catalog=updated;await refresh();
    toast('已移除入口，原库和项目文件都保留在原位置。');
  },
  chooseLibrary:()=>{close();window.chrome?.webview?.postMessage({action:'library'});},
  chooseFolder:el=>window.chrome?.webview?.postMessage({action:'folder',field:el.dataset.field}),
  legacy:el=>{location.href='/?project='+encodeURIComponent(el.dataset.project);},
  classic:()=>{if(s.scope)return toast('当前是历史库，使用「全部项目」进入同一库的其他项目。');location.href='/'+(s.jobId?'?discussion='+encodeURIComponent(s.jobId):'');},
  copy:async el=>{const node=document.getElementById(el.dataset.for);await navigator.clipboard.writeText(node.value??node.textContent);toast('已复制');},
});
window.chrome?.webview?.addEventListener('message',({data})=>{
  if(data?.action==='ownerStatus'){
    if(data.id===s.scope&&$('#progress-frame'))toast(data.ok?'已通知原工作台显示窗口':'没有找到运行中的编辑窗口。可继续查看进度，后台退出后点「重新连接」。');
    return;
  }
  if(data?.action==='openTarget'){openTarget(data.target);return;}
  if(data?.action==='openLibrary'){
    if($panel.open||$$('textarea').some(el=>el.value.trim())){
      toast('已收到打开请求。当前编辑内容保留，返回全部项目查看。');return;
    }
    enterLibrary(data.id).catch(messageError);return;
  }
  if(data?.action==='folder'){
    const el=$panel.querySelector('input[name="'+CSS.escape(data.field)+'"]');
    if(el&&data.path)el.value=data.path;
  }
});
document.body.classList.toggle('mini',localStorage.mini==='1');
window.addEventListener('hashchange',routeNow);
Object.assign(S,{get,post,scoped,link,go,projectRoute,jump,request,operate,outcome,params,jobRequest,popup,panel,close,foot,toast,refresh,
  messageError,activate,statusLabel,download,budgetFields,routeNow,nativeButton,fallbackFields,fallbackPolicy});
})(Studio);
