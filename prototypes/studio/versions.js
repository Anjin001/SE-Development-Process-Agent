/* Release ancestry and side-by-side selection. Opening a comparison never checks out a branch. */
'use strict';
((S)=>{
const {$,esc:e,icon:i,state:s,actions:A,get,panel,num,projectRoute,go}=S;

S.lineage=(versions,releases)=>{
  const nodes=versions.slice().reverse().map(v=>{
    const idx=v.run?releases.findIndex(r=>r.run_id===v.run):-1;
    return {v,idx,r:releases[idx],children:[]};
  });
  const byId=new Map(nodes.filter(n=>n.r).map(n=>[n.r.release_id,n]));
  for(const node of nodes){
    const {r,v}=node;
    const parent=byId.get(r?.parent_release||v.parent_release);
    if(parent&&parent!==node&&Number(parent.v.phase)<Number(v.phase)){
      node.parent=parent;parent.children.push(node);
    }
  }
  let row=0,cols=0;
  const place=(node,depth)=>{
    node.x=depth*200;node.y=row*78;cols=Math.max(cols,depth+1);
    if(!node.children.length)row++;
    else for(const child of node.children)place(child,depth+1);
  };
  for(const node of nodes)if(!node.parent)place(node,0);
  const dots=[],lines=[];
  for(const {v,idx,r,x,y,parent} of nodes){
    const current=v.id===s.jobId,active=current?' selected':'';
    const state=r?'已交付':S.statusLabel(v);
    const name='第 '+v.phase+' 轮';
    const caption=r?.git_commit?.slice(0,8)||'进入工作空间';
    const relation=parent?'继承第 '+parent.v.phase+' 轮':(r?.parent_release||v.parent_release?'上版未归档':'起始版本');
    const tip=name+' · '+state+' · '+relation;
    if(parent){
      const a=parent.x+164,b=parent.y+32,mid=a+17;
      lines.push(`<path d="M${a} ${b} H${mid} V${y+32} H${x}" />`);
      lines.push(`<path d="M${x-6} ${y+28} l5 4 -5 4" />`);
    }
    dots.push(`<button type="button" class="revisionchip${active}" style="top:${y}px;left:${x}px" title="${e(tip)}"
      aria-label="${e(tip+(r?'，定位交付文件':'，查看进展'))}" data-action="showVersion" data-index="${idx}" data-job="${e(v.id)}">
      <span><strong>${e(name)}</strong><em class="${r?'done':''}">${e(state)}</em></span>
      <small>${i(parent?'branch':'box',13)} ${e(caption)}</small></button>`);
  }
  return `<section class="card lineage"><div class="between wrap"><h3>版本关系</h3><small>选择已发布版本可定位交付文件</small></div>
    <div class="lineagescroll"><div class="lineagetrack" style="width:${cols*200-36}px;height:${row*78-14}px">
    <svg width="100%" height="100%" aria-hidden="true">${lines.join('')}</svg>${dots.join('')}</div></div></section>`;
};

A.showVersion=el=>{
  if(el.dataset.index==='-1')return go(projectRoute(el.dataset.job,'home'));
  const item=$('#published-'+el.dataset.index);
  if(!item)return;
  item.focus({preventScroll:true});
  item.scrollIntoView({block:'start'});
};
const kinds={changed:'修改',removed:'删除',added:'新增'};
const units=n=>n==null?'—':n<1024?num(n)+' B':n<1048576?(n/1024).toFixed(1)+' KB':(n/1048576).toFixed(1)+' MB';
function optionLabel(release){
  const version=s.card.versions.find(v=>v.run===release.run_id);
  return (version?'第 '+version.phase+' 轮':release.run_id)+' · '+release.git_commit?.slice(0,8);
}
function counts(data){
  const all=data.files;
  return `<div class="row wrap" aria-live="polite">${Object.entries(kinds).map(([key,val])=>`<span class="chg ${key}">${val} ${num(all.filter(item=>item.state===key).length)}</span>`).join('')}
    <small>未变 ${num(data.unchanged)}</small></div>`;
}
function diffView(item){
  const row=val=>{
    const code=val[0]==='+'?'added':val[0]==='-'?'removed':val[0]==='@'?'context':'';
    return `<span class="patchline ${code}">${e(val)}</span>`;
  };
  return `<header><b>${e(item.path)}</b><small>${units(item.before)} → ${units(item.after)}</small></header>
    ${item.note?`<p class="comparisonNote">${e(item.note)}</p>`:''}
    ${item.lines?.length?`<pre tabindex="0" aria-label="源码差异">${item.lines.map(row).join('')}</pre>`:''}`;
}
A.compare=el=>{
  const releases=s.releases.filter(r=>r.release_files?.includes('source.zip'));
  let next=releases.find(r=>r.release_id===el.dataset.target);
  if(!next||releases.length<2)return;
  let prior=releases.find(r=>r.release_id===next.parent_release);
  if(!prior){
    const child=releases.find(r=>r.parent_release===next.release_id);
    if(child){prior=next;next=child;}
    else prior=releases.find(r=>r!==next);
  }
  const options=value=>releases.map(r=>`<option value="${e(r.release_id)}" ${value===r?'selected':''}>${e(optionLabel(r))}</option>`).join('');
  panel('对比版本',`<div class="comparebox">
    <div class="comparisonControls"><label>从<select id="cmpBase">${options(prior)}</select></label>
      <button type="button" class="btn small quiet" title="交换两个版本" aria-label="交换两个版本" id="cmpSwap">⇄</button>
      <label>到<select id="cmpTarget">${options(next)}</select></label>
      <div id="cmpStats"></div>
    </div>
    <div class="comparisonBody" id="cmpBody"></div></div>`,
    {kind:'comparepanel',symbol:'branch',sub:'比较已归档的源码。蓝色标注差异位置，绿色为新增，红色为删除。'});
  const base=$('#cmpBase'),target=$('#cmpTarget'),stats=$('#cmpStats'),body=$('#cmpBody');
  let pending;
  const begin=()=>{pending?.abort();pending=new AbortController();return pending.signal;};
  const report=(node,err)=>{if(err?.name!=='AbortError'&&node.isConnected)node.textContent=err.message||'读取失败';};
  const request=async(path,node)=>{
    const signal=begin();
    try{
      const data=await get('compare',{base:base.value,target:target.value,path},signal);
      if(node.isConnected&&!signal.aborted)return data;
    }catch(err){report(node,err);}
  };
  const show=async()=>{
    pending?.abort();stats.innerHTML='';
    if(base.value===target.value){body.textContent='请选择两个不同的交付版本。';return;}
    body.textContent='正在校验两个源码包…';
    const data=await request(null,body);
    if(!data)return;
    stats.innerHTML=counts(data);
    if(!data.files.length){body.textContent='这两版的全部源码一致。';return;}
    body.innerHTML=`<aside aria-label="变更文件">
      <input aria-label="筛选文件" placeholder="搜索变更文件" type="search" autocomplete="off">
      <div class="compareList"></div></aside><section class="patch" aria-live="polite"></section>`;
    const filter=$('input',body),list=$('.compareList',body),patch=$('.patch',body);
    let selected='';
    const pick=async button=>{
      if(!button)return;
      list.querySelector('[aria-current]')?.removeAttribute('aria-current');
      button.setAttribute('aria-current','true');
      selected=button.dataset.path;patch.textContent='正在读取差异…';
      const result=await request(selected,patch);
      if(result){patch.innerHTML=result.files.length?diffView(result.files[0]):'所选文件内容相同。';patch.scrollTop=0;}
    };
    const draw=()=>{
      const rows=data.files.filter(f=>f.path.toLowerCase().includes(filter.value.trim().toLowerCase()));
      list.innerHTML=rows.map(f=>`<button type="button" data-path="${e(f.path)}" ${selected===f.path?'aria-current="true"':''}>
        <span class="chg ${f.state}">${kinds[f.state]}</span><span>${e(f.path)}</span></button>`).join('');
      if(!rows.length)list.textContent='没有匹配的文件';
      else if(!list.querySelector('[aria-current]'))pick(list.firstElementChild);
    };
    filter.addEventListener('input',draw);
    list.addEventListener('click',evt=>pick(evt.target.closest('[data-path]')));
    draw();
  };
  $('#cmpSwap').addEventListener('click',()=>{[base.value,target.value]=[target.value,base.value];show();});
  for(const control of [base,target])control.addEventListener('change',show);
  $('#panel').addEventListener('close',()=>pending?.abort(),{once:true});
  show();
};
})(Studio);
