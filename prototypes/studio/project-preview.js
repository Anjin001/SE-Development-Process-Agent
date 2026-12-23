/* Project previews are explicit, release-bound choices. Polling and navigation never launch a product. */
'use strict';
((S)=>{
const {$,state:s,esc:e,button:b,icon:i,panel,actions:A,request}=S;
const bridge=window.chrome?.webview;
const labels={app:'Windows 程序',page:'网页',pdf:'PDF',guide:'使用说明与示例',server:'本地网站'};
const buttons={app:'打开程序',page:'打开网页',pdf:'查看 PDF',guide:'查看示例',server:'启动并打开'};
const source={product:'成品',bundle:'成品包',source:'源码包',local:'本机文件'};
const call=(op,ctx,props={})=>request('/native/project-preview',{op,...ctx,...props});
const units=n=>n>=1048576?(n/1048576).toFixed(1)+' MB':Math.max(1,Math.round(n/1024))+' KB';
let current;
S.previewButton=(job,library='',release='',cls='small')=>!job||!bridge?'':b('projectPreview','play','预览项目','projectPreview '+cls,
  `data-job="${e(job)}" data-library="${e(library||'')}" data-release="${e(release)}" title="选择版本，直接打开成品"`);
const alive=x=>x===current&&x.body.isConnected&&$('#panel').open;
const context=(x,v)=>({library:x.ctx.library,job:v.job,release:v.release,original:v.kind==='release'});
const loading=text=>`<div class="pv-wait" role="status"><span class="spin"></span>${e(text)}</div>`;
const errorView=message=>`<div class="pv-warning">${i('alert',17)}<span>${e(message)}</span></div>`;
function row(v,n){
  const status=v.kind==='local'?'本机预览':v.kind==='release'?'已交付':'尚未交付';
  const goal=v.goal?.split(/[。！？\n]/)[0]?.trim()||'';
  const time=v.created&&Number.isFinite(+v.created)?new Date(v.created*1000).toLocaleString('zh-CN',
    {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}):'';
  const detail=v.kind==='local'?v.label:v.kind==='release'?(time?time+' 发起':v.commit||v.release):'可添加本机成品';
  return `<button type="button" class="pv-version" aria-pressed="false" data-action="previewPick" data-index="${n}" title="${e(v.goal||detail)}">
   <span><strong>第 ${e(v.phase)} 轮</strong><em class="pv-${v.kind}">${status}</em></span>
   ${goal?`<span class="pv-goal">${e(goal)}</span>`:''}
   <small>${e(detail)}</small></button>`;
}
async function list(x,focus){
  x.body.innerHTML=loading('读取可预览版本…');
  try{
    const {versions}=await call('versions',x.ctx);
    if(!alive(x))return;
    x.versions=versions;
    if(!versions.length)throw new Error('没有找到当前项目，请刷新项目列表。');
    const chosen=focus||x.ctx;
    const hit=versions.findIndex(v=>v.job===chosen.job&&(!chosen.release||v.release===chosen.release)&&
      (!chosen.kind||chosen.kind===v.kind));
    x.body.innerHTML=`<nav class="pv-list" aria-label="预览版本"><div class="pv-eyebrow">选择版本</div>${versions.map(row).join('')}</nav>
       <div class="pv-main" tabindex="-1" aria-live="polite"></div>`;
    await pick(x,Math.max(0,hit));
  }catch(err){
    if(alive(x))x.body.innerHTML=errorView(err.message)+b('previewReload','repeat','重试','small');
  }
}
function entryCard(v,n,hasPackage=false){
  const title=v.entry.split('/').at(-1)||v.package;
  const isWeb=['page','server'].includes(v.kind);
  const desc=`${source[v.origin]}${v.zipped?' · 自动解压':''} · ${units(v.size)}${v.check?' · 检查 '+v.check:''}`;
  const info=[v.entry,v.package].filter(Boolean).join('  ·  ');
  const attr=`data-index="${n}"`;
  return `<section class="pv-entry"><div class="pv-entry-title"><span class="pv-icon">${i(v.kind==='guide'?'document':isWeb?'panels':'box',21)}</span>
    <div><strong title="${e(info)}">${e(title)}</strong>
    <div class="pv-kind">${labels[v.kind]}${v.matched?'<span>与交付包一致</span>':''}${v.running?'<span class="pv-live">运行中</span>':v.preferred?'<span>上次打开</span>':''}</div>
    ${v.observed?`<details class="pv-proof"><summary>${i('ok',14)} 验收时运行过此入口</summary>
      <small>${e(v.entry)} · ${v.observed.archive?'整包和入口均匹配':'入口文件匹配'}</small>
      ${v.observed.archive?`<small>整包校验值 ${e(v.digest)} · ${e(v.package)}</small>`:''}
      <small>检查 ${e(v.observed.check_id.slice(0,10))} · 提交 ${e(v.observed.commit.slice(0,10))} · 入口校验值 ${e(v.observed.entry_sha256.slice(0,12))}</small>
      <small>此记录说明该入口在验收时被打开过。启动参数、使用环境和本次预览可能不同。</small></details>`
      :['app','page','server'].includes(v.kind)?'<small class="pv-unverified">没有匹配的入口实测记录</small>':''}
    ${v.zipped?`<small class="pv-package">${e(v.package)}</small>`:''}
    <small>${e(desc)} · <code>${e(v.digest)}</code></small>
    ${hasPackage&&!v.zipped?'<small class="pv-package">单独的程序文件可能需要配套资源，可选择同名压缩包入口。</small>':''}
    <div class="row wrap">${b('previewOpen','play',v.running?(isWeb?'重新打开':'查看运行状态'):v.kind==='app'?'打开 '+title:buttons[v.kind],'primary small',attr)}
    ${v.running&&isWeb?b('previewStop','pause','停止预览','small',attr):''}
    ${b('previewFolder','folder','所在目录','small quiet',attr)}</div>
    <div class="pv-result" aria-live="polite"></div></section>`;
}
function entryGroups(options){
  // Only group names within this selected release. Every individual hash,
  // entry ID and link remains selectable, even for an older build.
  const key=v=>JSON.stringify([v.origin,v.kind,v.package,v.entry]);
  const archives=new Map(),groups=new Map();
  for(const v of options){
    if(v.origin!=='product'||v.kind!=='app'||!v.zipped)continue;
    const name=v.entry.split('/').at(-1);
    if(!archives.has(name))archives.set(name,new Set());
    archives.get(name).add(key(v));
  }
  options.forEach((v,n)=>{
    const peers=v.origin==='product'&&v.kind==='app'&&!v.zipped&&archives.get(v.entry);
    const id=peers?.size===1?[...peers][0]:key(v);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(n);
  });
  return [...groups.values()].map(indices=>{
    const [first,...rest]=indices;
    const hasPackage=indices.some(n=>options[n].zipped);
    const card=n=>entryCard(options[n],n,hasPackage);
    if(!rest.length)return card(first);
    const active=rest.some(n=>options[n].running||options[n].matched||options[n].preferred);
    return `<div class="pv-family">${card(first)}
      <details class="pv-alts" ${active?'open':''}><summary>其他同名构建 · ${rest.length} 份</summary>
        <p class="pv-sub">同名文件的内容可能不同，可按检查编号和校验值选择。</p>
        ${rest.map(card).join('')}</details></div>`;
  }).join('');
}
function footer(x){
 const v=x.v;
 const notice=v.kind==='local'?'本机入口只对这一版生效。':v.kind==='pending'?'尚未发布，可添加可用的本机试用版。':'预览不会重新开发或改变验收记录。';
 x.footer.innerHTML=`<small class="grow">${notice}</small>
    ${v.kind==='local'?b('previewUnlink','','移除入口','small quiet'):''}
    ${b('previewBind','folder',v.kind==='local'?'更换文件':'添加本机成品','small')}`;
}
async function pick(x,n){
  const v=x.versions[n];
  if(!v||x.busy)return;
  const ticket=++x.seq;
  x.v=v;x.options=[];x.request=null;
  for(const el of x.body.querySelectorAll('.pv-version'))el.setAttribute('aria-pressed',String(+el.dataset.index===n));
  $('.pv-version[aria-pressed=true]',x.body)?.scrollIntoView({block:'nearest',inline:'nearest'});
  const main=$('.pv-main',x.body);
  main.innerHTML=loading('核对本轮成品和启动入口…');
  footer(x);
  try{
    const info=await call('inspect',context(x,v));
    if(!alive(x)||ticket!==x.seq)return;
    x.options=info.choices.sort((a,b)=>Number(!!b.observed)-Number(!!a.observed)||Number(!!b.running)-Number(!!a.running)||Number(!!b.matched)-Number(!!a.matched)
      ||Number(!!b.preferred)-Number(!!a.preferred)||Number(!!b.zipped)-Number(!!a.zipped)||b.check-a.check);
    const caption=v.kind==='local'?'本机预览':v.kind==='pending'?'本轮进度':'已归档版本';
    const warning=info.issue||info.note||(v.kind==='local'&&!v.release?'此版本尚未完成全部验收。':'');
    const runNotice=x.options.some(c=>['app','server'].includes(c.kind))?
       '程序将在本机运行。只打开你信任的成品。':
       x.options.some(c=>c.kind==='page')?'将在系统浏览器打开，保留当前工作台。':'';
    main.innerHTML=`<div class="pv-heading"><h3>第 ${e(v.phase)} 轮 · ${caption}</h3>
      <small>${v.kind==='release'?e([v.release,v.commit?.slice(0,10)].filter(Boolean).join(' · ')):''}</small></div>
      <div class="pv-provenance"><b>${v.kind==='release'?'正式交付':'临时试用'}</b> · ${
        x.options.some(c=>c.observed?.archive)?'有与整包匹配的入口实测':x.options.some(c=>c.observed)?'有入口文件实测':'暂无匹配的入口实测'}
        <small>预览沿用现有文件，不重新打包，验收结论保持不变。</small></div>
      ${warning?errorView(warning):''}
      ${runNotice?`<p class="pv-sub">${runNotice}</p>`:''}
      ${x.options.length>1&&x.options.some(c=>c.matched)?'<p class="pv-sub">已标出与原交付包内容一致的入口，其他构建也可试用。</p>':''}
      ${entryGroups(x.options)||(!info.issue?`<div class="pv-none">${i('box',32)}<strong>这一轮还没有可直接打开的成品</strong>
        <small>可以选择其他轮次，或添加已生成的 ZIP、EXE、HTML 或 PDF。添加入口不会把这轮标记为通过。</small></div>`:'')}`;
    main.scrollTop=0;
  }catch(err){if(alive(x)&&ticket===x.seq)main.innerHTML=errorView(err.message)+b('previewReload','repeat','重试','small');}
}
function showGuide(x,guide){
 const main=$('.pv-main',x.body);
 const tabs=guide.examples.map((t,n)=>`<button type="button" class="btn small" data-example="${n}">${e(t.name.split('/').at(-1))}</button>`).join('');
 main.innerHTML=`<div class="between"><h3>使用说明与示例</h3>${b('previewBack','back','返回入口','small quiet')}</div>
   <p class="pv-sub">本工具没有独立窗口。以下是包内示例，未执行命令。</p>
   ${tabs?`<div class="row wrap pv-samples">${tabs}</div><div class="pv-table"></div>`:''}
   ${guide.text?S.readText('README.md',guide.text,'preview-guide'):`<pre>${e(guide.files.join('\n'))}</pre>`}`;
 function example(n){
   const t=guide.examples[n];
   for(const btn of main.querySelectorAll('[data-example]'))btn.setAttribute('aria-pressed',String(+btn.dataset.example===n));
   $('.pv-table',main).innerHTML=`<table>${t.rows.map(row=>`<tr>${row.map(c=>`<td>${e(c)}</td>`).join('')}</tr>`).join('')}</table>`;
 }
 for(const btn of main.querySelectorAll('[data-example]'))btn.onclick=()=>example(+btn.dataset.example);
 if(tabs)example(0);
 main.scrollTop=0;
}
function observe(x,el,entry,msg,result,count=0){
  if(!msg.isConnected||!alive(x)||!result.observation)return;
  const {state,message}=result.observation;
  entry.running=!!result.running;
  const kind=el.closest('.pv-entry').querySelector('.pv-kind');
  const live=kind.querySelector('.pv-live');
  if(!entry.running)live?.remove();
  else if(!live)kind.insertAdjacentHTML('beforeend','<span class="pv-live">运行中</span>');
  el.innerHTML=i('play',16)+(entry.running?'查看运行状态':'重新打开');
  msg.textContent=message;
  if(!state||state==='responding'||!entry.running||count>=5)return;
  const token=entry.watch;
  setTimeout(async()=>{
    if(!msg.isConnected||!alive(x)||token!==entry.watch)return;
    try{
      const next=await call('status',context(x,x.v),{entry:entry.id});
      if(token===entry.watch)observe(x,el,entry,msg,next,count+1);
    }catch{ /* The first observation remains valid, even if the host has since closed. */ }
  },[450,900,1400,2200,3500][count]);
}
async function run(el,op){
  const x=current,entry=x?.options[+el.dataset.index];
  if(!entry||!alive(x)||x.busy)return;
  if(op==='open'&&entry.kind==='app'&&entry.running)op='status';
  const wrap=el.closest('.pv-entry'),msg=$('.pv-result',wrap);
  x.busy=true;x.root.setAttribute('aria-busy','true');
  entry.watch=(entry.watch||0)+1;
  msg.innerHTML=loading(op==='status'?'正在核对预览状态…':op==='stop'?'正在停止预览…':entry.zipped?'校验成品并准备本地副本…':'准备本轮成品…');
  try{
    const result=await call(op,context(x,x.v),{entry:entry.id,confirm:op==='open'});
    if(!alive(x)||!msg.isConnected)return;
    if(op==='stop'){
      x.busy=false;await pick(x,x.versions.indexOf(x.v));return;
    }
    if(op==='folder'){msg.textContent='已请求打开所在目录。';return;}
    if(result.guide){showGuide(x,result.guide);return;}
    if(result.url){
      msg.innerHTML=`<div class="pv-good">${i('ok',16)}本地服务已启动 · <code>${e(result.url)}</code></div><small>请在浏览器查看页面。关闭面板后仍可使用，停止预览或退出工作台会关闭服务。</small>`;
      if(!entry.running){
        entry.running=true;el.innerHTML=i('play',16)+'重新打开';
        el.insertAdjacentHTML('afterend',b('previewStop','pause','停止预览','small',`data-index="${el.dataset.index}"`));
      }
      if(result.temporary_port)msg.insertAdjacentHTML('beforeend',errorView('原地址正被占用，已用临时地址打开。浏览器里上次保存的进度可能暂时不可见，原记录仍在原地址。'));
    }else if(entry.kind==='app'&&result.observation){
      observe(x,el,entry,msg,result);
    }else if(entry.kind==='app'&&result.running){
      // Historical desktop hosts can only report process state. Do not poll them.
      observe(x,el,entry,msg,{running:true,observation:{message:'程序已启动，窗口状态与功能尚未核实。'}});
    }else{
      msg.textContent='已请求系统打开此成品。';
    }
  }catch(err){
    if(alive(x))msg.innerHTML=errorView(err.message);
  }finally{x.busy=false;x.root.removeAttribute('aria-busy');}
}
A.projectPreview=async el=>{
  const {job,library='',release=''}=el.dataset;
  const card=s.projects.find(t=>(t.library||'')===library&&(t.id===job||t.versions?.some(v=>v.id===job)));
  panel('预览项目','<div class="pv-layout"></div><div class="diafoot pv-footer"></div>',
    {kind:'project-preview',symbol:'play',sub:card?.title||s.title||'选择要打开的版本'});
  current={root:$('#panel'),body:$('.pv-layout'),footer:$('.pv-footer'),ctx:{job,library,release},seq:0,busy:false};
  await list(current,release?{job,release,kind:'release'}:undefined);
};
A.previewPick=el=>pick(current,+el.dataset.index);
A.previewOpen=el=>run(el,'open');
A.previewFolder=el=>run(el,'folder');
A.previewStop=el=>run(el,'stop');
A.previewBack=()=>pick(current,current.versions.indexOf(current.v));
A.previewReload=()=>list(current,current.v);
A.previewUnlink=async()=>{
  const x=current;if(x.busy)return;
  await call('unlink',context(x,x.v));
  if(alive(x))await list(x,{job:x.v.job,release:x.v.release});
};
A.previewBind=()=>{
  const x=current;if(x.busy||!x.v)return;
  x.request=crypto.randomUUID();
  bridge.postMessage({action:'previewChoose',request:x.request,job:x.v.job,release:x.v.release,library:x.ctx.library});
};
bridge?.addEventListener('message',async ev=>{
 const x=current,m=ev.data;
 if(!x||!alive(x)||m?.action!=='previewChosen'||m.request!==x.request)return;
 x.request=null;
 if(m.error){S.toast(m.error,true);return;}
 if(m.bound)await list(x,{job:x.v.job,release:x.v.release,kind:'local'});
});
})(Studio);
