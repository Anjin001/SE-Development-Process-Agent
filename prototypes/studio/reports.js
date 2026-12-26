/* Local usage, immutable releases, and executor preferences. */
'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,label,badge,date,button:b,ib,empty,state:s,actions:A,forms:F,views:V,key,pretty,num,duration}=S;
const {panel,close,foot,toast,get,post,request,refresh,operate,jobLink,link,go,projectRoute,download,block}=S;
const cli=()=>s.library?.providers||['codebuddy','codex'];
const options=selected=>cli().map(id=>`<option value="${id}" ${selected===id?'selected':''}>${e(label(id))}</option>`).join('');
const money=(n,currency='CNY')=>n==null?'—':(currency==='USD'?'$':'¥')+Number(n).toLocaleString('zh-CN',{maximumFractionDigits:8,minimumFractionDigits:2});
const total=t=>Object.values(t||{}).reduce((a,b)=>a+b,0);
const sum=(rows,fn)=>rows.reduce((a,r)=>a+(fn(r)||0),0);
const provider=()=>s.job?.bound_provider||s.library?.provider||'codebuddy';
const exact=r=>r.reported_calls?num(total(r.actual)):'—';
const est=r=>r.estimated_calls?'≈ '+num(total(r.estimated)):'—';
function usageHeader(job=true){
  return `<div class="pagetitle"><div><h1>${job?'项目用量':'用量与费用'}</h1>
   <p>${job?'本轮的讨论、开发、复议与验收':'本机全部项目与历史迭代'} · 以执行器实际返回的数据为准</p></div>
   <div class="row wrap">${job?b('debit','add','记一笔积分'):''}${b('rates','sliders','计价设置')}${b('exportUsage','download','导出 CSV')}</div></div>`;
}
function figures(rows){
  const all=sum(rows,r=>r.calls),done=sum(rows,r=>r.completed),nr=sum(rows,r=>r.reported_calls),ne=sum(rows,r=>r.estimated_calls);
  const metric=(name,value,note,icon,cls='')=>`<div class="card metric ${cls}"><div class="between"><span>${name}</span>${i(icon,18)}</div><strong>${value}</strong><small>${note}</small></div>`;
  const credits=rows.filter(r=>r.credits!=null),creditNote=sum(rows,r=>r.credits_calls);
  return `<div class="metrics">
   ${metric('已记录调用',num(all),num(done)+' 次有结束记录','pulse','keymetric')}
   ${metric('累计上报 Token',nr?num(sum(rows,r=>total(r.actual))):'—',nr?'来自 '+num(nr)+' 次调用，含多次请求':'尚未返回用量','chip')}
   ${metric('估算 Token',ne?'≈ '+num(sum(rows,r=>total(r.estimated))):'—',ne?num(ne)+' 次按可见文本估算':'暂无需要估算的记录','chart')}
   ${metric('已上报积分',credits.length?num(sum(credits,r=>r.credits)):'—',creditNote?'覆盖 '+num(creditNote)+' 次调用':'未上报不等于零消耗','wallet')}
   </div>`;
}
const disclaimer=`<div class="tip row usagehint">${i('info',18)}<span>未上报 Token 时，按本地可见的提示词、回复和工具往返文本长度估算。隐藏上下文和缓存可能导致误差。估算值不代表账单，手工积分与自动上报分开核对。</span></div>`;
function priceCard(id,row){
  const parts=row.actual,approx=row.estimated;
  return `<div class="card costcard"><div class="between"><h3 class="row"><span class="symbol">${i('terminal')}</span>${e(label(id))}</h3><span class="muted">${num(row.calls)} 次调用</span></div>
   <div class="pricegrid">
   ${[['原始费用报告',money(row.usd,'USD'),row.usd_calls?row.usd_calls+' 次返回金额':'执行器未提供'],
     ['上报 Token 折算',money(row.price_on_reported,row.currency),row.reported_calls?'按当前费率折算':'本轮暂无用量报告'],
     ['按可见文本估价',money(row.price_on_estimated,row.currency),row.estimated_calls?row.price_on_estimated==null?'可设置每百万 Token 单价':'仅供参考':'无估算记录'],
     ['手工登记积分',num(row.manual_credits),row.manual_credits==null?'暂无账单记录':'含冲正记录']].map(([k,v,d])=>`<div><small>${k}</small><strong>${v}</strong><small>${d}</small></div>`).join('')}
   </div>
   <div class="costsplit">${row.reported_calls?`<p>已上报　输入 ${num(parts.input)}　输出 ${num(parts.output)}　缓存读取 ${num(parts.cached)}　缓存写入 ${num(parts.cache_write)}</p>`:''}
    ${row.estimated_calls?`<p>按文本估算　输入 ${num(approx.input)}　输出 ${num(approx.output)}</p>`:''}</div></div>`;
}
function displayNode(row){
  const name=row.node||'未分组',match=s.run?.nodes?.find(n=>n.id===name);
  if(match)return name+' · '+match.title;
  if(/^race:/.test(name))return '小组 '+name.slice(5);
  return label(name);
}
function usageRows(u){
  const rows=u.nodes.slice().sort((a,b)=>b.calls-a.calls),peak=rows[0]?.calls||1;
  return `<section class="card usagetable"><div class="cardhead between"><h3>按节点查看</h3><small>点击节点可追溯原始提示词</small></div>
   <div class="scrollbox"><table><thead><tr><th>任务或阶段</th><th>执行器</th><th>调用</th><th>已上报 Token</th><th>估算 Token</th><th>上报积分</th><th>上报金额</th></tr></thead>
   <tbody>${rows.map(row=>`<tr><td><button class="usagejump" data-action="usageNode" data-provider="${e(row.provider)}" data-scope="${e(row.scope)}" data-node="${e(row.node||'')}">${e(displayNode(row))}</button></td>
    <td>${e(label(row.provider))}</td><td><div class="callcount"><span><i style="width:${100*row.calls/peak}%"></i></span>${num(row.calls)}</div></td>
    <td>${exact(row)}</td><td>${est(row)}</td><td>${num(row.credits)}</td><td>${money(row.usd,'USD')}</td></tr>`).join('')}</tbody></table></div></section>`;
}
A.usageNode=el=>{
  const row=el.dataset;
  if(row.scope==='task'&&s.run?.nodes.some(n=>n.id===row.node))return S.showTask(row.node,'chat');
  return S.prompts({scope:row.scope,provider:row.provider,node:row.node});
};
async function renderUsage(signal,keep){
  const job=s.jobId;
  const report=await get('usage',{},signal);
  if(signal?.aborted||s.jobId!==job||s.page!=='usage')return;
  s.reports=[{...report,library:s.scope||''}];s.rates=report.rates;
  const list=Object.entries(report.providers);
  const main=$('#content'),y=keep?main.scrollTop:0,x=keep?$('.usagetable .scrollbox')?.scrollLeft:0;
  main.innerHTML=`<div class="page costpage">${usageHeader()}${figures(list.map(x=>x[1]))}
   ${disclaimer}${list.map(([k,r])=>priceCard(k,r)).join('')}
   ${report.nodes.length?usageRows(report):empty('chart','还没有历史调用','执行器留下本地日志后会在此汇总。')}
   <div class="card accountlist"><div class="between"><h3>手工积分账本</h3>${b('debit','add','登记','small')}</div>
   ${report.ledger.map(c=>`<div class="feedrow"><span class="symbol">${i('wallet')}</span><div><b>${e(c.note)}</b><p>${e(label(c.provider))} · ${date(c.created,'full')}</p></div><b>${num(c.amount)} 积分</b></div>`).join('')||'<p class="hint">可对照执行器账单手工记录本轮积分，使用负数冲正。</p>'}
   </div></div>`;
  main.scrollTop=y;
  if(x&&$('.usagetable .scrollbox'))$('.usagetable .scrollbox').scrollLeft=x;
}
S.renderUsage=renderUsage;V.usage=signal=>renderUsage(signal,false);
V.cost=async signal=>{
  const jobs=s.projects.flatMap(p=>(p.versions?.length?p.versions:[p]).filter(v=>v.id).map(v=>({...v,name:p.title,library:p.library||''})));
  const reports=[];
  for(let j=0;j<jobs.length;j+=4){
    if(signal.aborted)return;
    const page=await Promise.all(jobs.slice(j,j+4).map(v=>v.library?request('/native/hub/usage/'+v.library+'/'+v.id,null,signal):get('usage',{job:v.id},signal)));
    reports.push(...page);
  }
  const rates=await get('rates',{},signal);
  if(signal.aborted)return;
  s.reports=reports.map((r,n)=>({...r,library:jobs[n].library}));s.rates=rates;
  const lines=reports.flatMap((u,n)=>Object.entries(u.providers).map(([provider,r])=>({...r,provider,job:jobs[n]})));
  $('#content').innerHTML=`<div class="page costpage">${usageHeader(false)}${figures(lines)}${disclaimer}
   ${lines.length?`<div class="card usagetable"><div class="cardhead"><h3>项目与版本</h3></div><div class="scrollbox">
   <table><thead><tr><th>项目</th><th>执行器</th><th>调用</th><th>已上报 Token</th><th>估算 Token</th><th>上报积分</th><th>手工积分</th><th>上报金额</th><th>估算费用</th></tr></thead><tbody>
   ${lines.map(r=>`<tr><td>${link(projectRoute(r.job.id,'usage',r.job.library),r.job.name+' · 第 '+r.job.phase+' 轮','','usagejump')}</td>
    <td>${e(label(r.provider))}</td><td>${num(r.calls)}</td><td>${exact(r)}</td><td>${est(r)}</td><td>${num(r.credits)}</td>
    <td>${num(r.manual_credits)}</td><td>${money(r.usd,'USD')}</td><td>${money(r.price_on_estimated,r.currency)}</td></tr>`).join('')}</tbody></table>
   </div></div>`:empty('chart','还没有用量记录','在项目中启动讨论或登记实际消耗后，可在这里比较用量。',link('projects','返回项目列表','folder','btn'))}
   </div>`;
};
A.rates=()=>{
  const rows={input:'输入',output:'输出',cached:'缓存读取',cache_write:'缓存写入'};
  panel('计价设置',`<form data-form="rates"><div class="diabody formgrid"><div class="two">
   <label>执行器<select name="provider">${options(provider())}</select></label>
   <label>币种<select name="currency"><option value="CNY">人民币 CNY</option><option value="USD">美元 USD</option></select></label></div>
   <div class="two">${Object.entries(rows).map(([k,n])=>`<label>${n} / 百万 Token<input name="${k}" type="number" step="any" min="0" placeholder="未设置"></label>`).join('')}</div>
   <div class="tip">仅用于本机估价。修改后，这个执行器的历史项目也将按新费率重新计算。缺少相应单价时不计算费用。</div>
   </div>${foot('保存费率','','save')}</form>`,{symbol:'sliders',kind:'editing'});
  const f=$('#panel form').elements;
  f.provider.onchange=()=>{const rate=s.rates[f.provider.value];for(const k of [...Object.keys(rows),'currency'])f[k].value=rate[k]??'';};
  f.provider.onchange();
};
F.rates=async data=>{await post('rates',data);close();await refresh();toast('费率已更新');};
A.debit=()=>{
  panel('手工登记积分',`<form data-form="debit"><div class="diabody formgrid"><input type="hidden" name="request_id" value="${key()}">
   <div class="two"><label>执行器<select name="provider">${options(provider())}</select></label>
   <label>消耗积分<input name="amount" type="number" required step="any" placeholder="冲正时填负数"></label></div>
   <label>账单来源或冲正原因<textarea name="note" required rows="3" maxlength="800" placeholder="例如，本轮开始和结束时的余额差额"></textarea></label>
   <small>账本只影响本轮手工记录，保留原始用量报告。</small></div>${foot('登记到账本')}</form>`,{symbol:'wallet',kind:'editing',focus:'[name=amount]'});
};
F.debit=async data=>{await post('debit',data);close();await refresh();toast('积分已登记');};
A.exportUsage=()=>{
  const quote=x=>{
    let text=String(x??'');
    if(typeof x==='string'&&/^\s*[=+@-]/.test(text))text="'"+text;
    return '"'+text.replace(/"/g,'""')+'"';
  };
  const rows=[['项目','轮次','执行器','来源','节点','开始时间 UTC','结束时间 UTC','结果','上报输入 Token','上报输出 Token','缓存读取','缓存写入','估算输入 Token','估算输出 Token','上报积分','上报金额 USD','手工积分','凭据说明']];
  for(const report of s.reports){
    const p=s.projects.find(p=>(p.library||'')===(report.library||'')&&(p.id===report.job||p.versions?.some(v=>v.id===report.job)));
    const prefix=[p?.title||report.job,p?.versions?.find(v=>v.id===report.job)?.phase||p?.phase];
    for(const c of report.calls)rows.push([...prefix,c.provider,c.scope,c.node,c.started,c.ended,c.error?'失败':c.ended?'已返回':'无结束记录',c.reported?.input,c.reported?.output,c.reported?.cached,c.reported?.cache_write,c.estimated?.input,c.estimated?.output,c.credits,c.usd,null,null]);
    for(const entry of report.ledger)rows.push([...prefix,entry.provider,'手工账单','',entry.created,...Array(10).fill(null),Number(entry.amount),entry.note]);
  }
  download('SE-Agent-用量明细.csv','\ufeff'+rows.map(v=>v.map(quote).join(',')).join('\r\n'),'text/csv;charset=utf-8');
};

const descriptions={'product-brief.md':'产品企划书','implementation-plan.md':'技术与实施规划','interface-design.md':'界面设计稿','interface-preview.html':'离线试用界面','requirement.md':'原始需求','specification.md':'已确认的规格','workflow.json':'工作流快照','task.md':'开发任务与实测记录','source.zip':'完整源码'};
const releaseURL=(r,f)=>S.scoped('/workspace/projects/')+encodeURIComponent(r.project_id)+'/releases/'+encodeURIComponent(r.release_id)+'/files/'+encodeURIComponent(f);
const canIterate=()=>s.job?.status==='completed'&&!s.card?.versions?.some(v=>!['completed','cancelled'].includes(v.status));
const currentRelease=()=>s.releases?.find(r=>r.run_id===s.job.run_id)||s.run?.releases?.find(r=>r.run_id===s.job.run_id);
function releaseRow(r,idx,all){
  const version=s.card?.versions?.find(v=>v.run===r.run_id);
  const parent=all.find(p=>p.release_id===r.parent_release);
  const current=s.job.run_id===r.run_id;
  const file=(name,title,cls='')=>`<a href="${e(releaseURL(r,name))}" download class="btn ${cls}" title="${e(name)}">${i('download',15)} ${e(title)}</a>`;
  const source=r.source_archive,proof=Object.entries(r.products||{});
  const names=r.release_files||r.files||[];
  const meta=r.result_meta||{};
  const products=proof.filter(([key])=>meta[key]?.kind==='product');
  const evidence=proof.filter(([key])=>meta[key]?.kind!=='product');
  const bundle=names.includes(r.product_archive)?r.product_archive:null;
  const delivery=bundle||products.length===1&&products[0][0];
  const ambiguous=new Set(),counts=new Map();
  products.forEach(([,name])=>counts.set(name,(counts.get(name)||0)+1));
  for(const [name,count] of counts)if(count>1)ambiguous.add(name);
  const product=([k,name])=>{
    if(!ambiguous.has(name))return file(k,name,'small');
    const item=meta[k],digest=(item?.sha256||r.hashes?.[k]||'').slice(0,8);
    return file(k,'检查 '+item?.check+' · '+name+(digest?' · '+digest:''),'small');
  };
  const attachment=([key,name],order)=>{
    const item=meta[key];
    const n=item?.check?'检查 '+item.check:'附件 '+(order+1);
    return file(key,n+' · '+name,'small');
  };
  const hash=r.git_commit||'';
  const sum=`<b>第 ${version?.phase||all.length-idx} 轮</b> <span class="assetmeta">${e(r.run_id)}</span>`;
  return `<article id="published-${idx}" tabindex="-1" class="versionitem ${current?'current':''}"><div class="versiondot">${i(current?'ok':'branch',17)}</div>
    <div class="card versionbox">
      <div class="between wrap"><div class="row wrap">${sum}${current?badge('completed','当前查看'):''}
        <small>${parent?'从 '+e(parent.run_id)+' 迭代':r.parent_release?'上版 '+e(r.parent_release):'起始版本'}</small></div>
        <div class="row wrap">${S.previewButton?.(version?.id,s.scope,r.release_id,'small primary')||''}
        ${delivery?file(delivery,bundle?'下载成品包':'下载成品','small'):''}
        ${names.includes('source.zip')&&all.some(other=>other!==r&&other.release_files?.includes('source.zip'))?b('compare','branch','对比版本','small',`data-target="${e(r.release_id)}"`):''}
        ${names.length?b('inspectRelease','folder','检查文件','small',`data-release="${e(r.release_id)}"`):''}
        ${source&&names.includes(source)?file(source,'下载源码',delivery?'small':'small primary'):''}
        ${canIterate()?b('iterate','branch','基于此版迭代','small',`data-release="${e(r.release_id)}"`):''}
        ${version?.id&&version.id!==s.jobId?link(projectRoute(version.id),'查看该轮','next','btn small'):''}</div></div>
      <h3>${e(s.title)}${version?.phase>1&&version.title?`<small>${e(version.title)}</small>`:''}</h3>
      <div class="row wrap versionline"><code title="${e(hash)}">${e(hash.slice(0,10))}</code><span>规格 v${e(r.spec_ref?.version||1)}</span><span>编排 v${e(r.plan_ref?.version||1)}</span>
        <span>变更 ${num(r.changed_paths?.length||0)} 个文件</span></div>
      ${r.source_update?`<p class="hint">本轮起点 · 接入了 ${num(r.source_update.commits)} 次外部提交，涉及 ${num(r.source_update.files)} 个文件。<code>${e(r.source_update.commit.slice(0,10))}</code></p>`:''}
      ${products.length?`<section class="deliveryset"><h4>交付成品 <small>${num(products.length)} 个文件</small></h4>
        ${ambiguous.size?'<small>同名成品来自多次检查，文件名后标注了校验值的前 8 位。</small>':''}
        <div class="row wrap">${products.map(product).join('')}</div></section>`:''}
      ${evidence.length?`<details class="evidenceset"><summary>实测附件 · ${num(evidence.length)} 份</summary>
        <div class="row wrap">${evidence.map(attachment).join('')}</div></details>`:''}
      <div class="row wrap">${names.filter(k=>!r.products?.[k]&&source!==k&&k!==bundle).map(k=>file(k,descriptions[k]||(/^release-/.test(k)?'交付清单':k),'small')).join('')}</div>
      <div class="releasepath"><div class="row"><small>已保存到本机</small>${ib('copy','copy','复制交付目录',`data-for="rpath${idx}"`)}
       ${window.chrome?.webview?b('openRelease','folder','打开目录','small quiet',`data-id="${e(r.release_id)}"`):''}</div>
       <code id="rpath${idx}">${e(r.release_directory||r.directory)}</code></div>
      <details><summary>提交、变更清单和文件校验值</summary><div class="textblock"><pre>${e(pretty({发布标识:r.release_id,分支:r.git_branch,提交:hash,基线:r.baseline,变更:r.changed_paths,'SHA-256':r.hashes}))}</pre></div></details>
    </div></article>`;
}
V.versions=async signal=>{
  const job=s.jobId;
  const related=s.card?.versions||[];
  let r=s.run;
  if(!r&&s.job.project_id&&related.some(v=>v.run))r=await S.outcome('overview',{run:related.find(v=>v.run).run},signal);
  if(signal?.aborted||s.jobId!==job||s.page!=='versions')return;
  const entries=(r?.releases||[]).slice().sort((x,y)=>y.run_id.localeCompare(x.run_id,undefined,{numeric:true}));
  if(entries.some(r=>r.products&&!r.result_meta)){
    const info=await get('result_info',{},signal).catch(()=>({}));
    if(signal?.aborted||s.jobId!==job)return;
    for(const release of entries)release.result_meta??=info[release.release_id]||{};
  }
  s.releases=entries;
  $('#content').innerHTML=`<div class="page"><div class="pagetitle"><div><h1>版本与迭代</h1>
    <p>${entries.length?'从任一已交付版本继续，保留父版本的需求、代码和验收记录。':'每次完成验收，都会在这里生成独立的交付版本。'}</p></div>
   ${entries.length&&canIterate()?b('iterate','branch','发起新一轮','primary'):jobLink('graph','查看编排','graph')}</div>
   ${related.length>1?S.lineage(related,entries):''}
   ${!entries.length?`<div class="card">${empty('box','还没有发布版本','运行期间可以查看分支文件、实测记录和当前进度。',jobLink('artifacts','查看开发产物','folder'))}</div>`:
     `<div class="versiontree">${entries.map(releaseRow).join('')}</div>`}
   </div>`;
  const focus=$('.lineagetrack .selected'),area=$('.lineagescroll');
  if(focus&&area){
    area.scrollLeft=focus.offsetLeft+focus.offsetWidth/2-area.clientWidth/2;
    area.scrollTop=focus.offsetTop+focus.offsetHeight/2-area.clientHeight/2;
  }
};
A.openRelease=el=>window.chrome?.webview?.postMessage({action:'release',library:s.scope||'',project:s.job.project_id,release:el.dataset.id});
function incomingFile(kind,label,accept,note){
  return `<section><b>${label}</b><p class="hint">${note}</p>
    <div class="row wrap"><input type="file" accept="${accept}" aria-label="${label}" data-kind="${kind}">
      <button type="button" class="btn quiet small" data-clear-history hidden>清除</button></div>
    <small role="status" aria-live="polite"></small></section>`;
}
const historyInput=()=>s.library?.desktop?`<details class="iterationHistory">
  <summary>接入外部提交或构建资料（可选）<small aria-live="polite"></small></summary>
  ${incomingFile('history','后续 Git 历史包','.bundle','仅接收同一项目的后续提交。只预检，提交需求时接入。在后续分支导出 <code>git bundle create update.bundle HEAD</code>')}
  ${incomingFile('material','本轮构建资料','.zip','选择可信的依赖或资源 ZIP，工作台会给本轮执行器提供副本。请勿放入密钥和个人资料。')}
</details>`:'';
A.evidenceFiles=el=>{
  const id=el.dataset.target||'',seq=Number(el.dataset.seq||0),path=el.dataset.path;
  const r=s.run;
  if(!r?.active||r.id!==s.job.run_id)throw new Error('请在当前开发轮查看。');
  const nodes=r.nodes.filter(x=>x.state!=='retired');
  const previous=(r.evidence_inputs||[]).slice().reverse();
  const rows=previous.map(f=>`<p class="hint"><b>${e(f.task)} · ${f.seq?'实测 #'+e(f.seq):'外部观察'}</b>　${e(f.note)}<br>
      <code title="${e(f.sha256)}">${e(f.path)}</code></p>`).join('');
  panel('补充核验资料',`<form data-form="evidenceFiles"><div class="diabody formgrid">
    <div class="tip">供本轮节点和独立复核查阅。只提供副本，不自动解压、运行或更改检查结果。已在运行的调用会在下次请求时收到资料。</div>
    <label>接收节点<select name="task" required><option value="">选择需要核验资料的任务</option>${nodes.map(x=>`<option value="${e(x.id)}" ${x.id===id?'selected':''}>${e(x.id)} · ${e(x.title)}</option>`).join('')}</select></label>
    ${seq?`<div>取回实测 #${seq} 的存档<br><b>${e(path)}</b></div>`:`<label>选择本机 ZIP<input type="file" accept=".zip" required></label>`}
    <label>来源和适用范围<textarea name="text" maxlength="1200" rows="3" required placeholder="在哪个版本、什么环境验证了什么，还有哪些需要复核？"></textarea></label>
    <small class="hint">本轮下游实测也可按引用取用。请先移除账号、密钥与个人资料。单包限 256 MB。</small>
    <small role="status" aria-live="polite"></small>
    ${rows?`<details><summary>本轮已提交 ${previous.length} 份</summary>${rows}</details>`:''}
    </div>${foot('交给节点核验','','shield')}</form>`,{symbol:'shield',kind:'editing'});
  const form=$('#panel form[data-form=evidenceFiles]');
  form.evidenceScope={project:s.job.project_id,run:r.id,seq,path};
};
F.evidenceFiles=async(data,form)=>{
  const {project,run,seq,path}=form.evidenceScope,task=data.task,scope=s.scope;
  const current=()=>form.isConnected&&s.job?.project_id===project&&s.job?.run_id===run&&scope===s.scope;
  if(!current())throw new Error('当前项目已变化，请重新选择。');
  const body={project,run,task,text:data.text};
  if(seq)Object.assign(body,{seq,path});
  else{
    const source=$('input[type=file]',form).files[0];
    if(!source||source.size>256*1024*1024)throw new Error('请选择 256 MB 以内的 ZIP。');
    const q=new URLSearchParams({project,run,task,kind:'evidence'});
    $('[role=status]',form).textContent='正在核对资料…';
    const info=await request('/workspace/iteration-source?'+q,source,undefined,scope);
    if(!current())return;
    if(!info.ticket)throw new Error('未能核实资料，请重新选择。');
    body.ticket=info.ticket;
  }
  const result=await operate('evidence',body);
  if(!current())return;
  close();await refresh();
  toast(task+(result.duplicate?' 此前已收到同一份资料。':' 将在下次核验时收到资料。'));
};
function unfinished(form){
  return [...form.querySelectorAll('input[type=file]')].some(el=>el.files.length&&!form.dataset[el.dataset.kind]);
}
function wireHistory(form,release){
  const submit=$('button[type=submit]',form),project=s.job.project_id,scope=s.scope;
  const summary=$('.iterationHistory summary small',form);
  function sync(){
    submit.disabled=unfinished(form);
    const items=[form.dataset.history&&'代码',form.dataset.material&&'构建资料'].filter(Boolean);
    summary.textContent=submit.disabled?'文件尚未核对':items.length?items.join('、')+'已核对':'';
  }
  for(const file of form.querySelectorAll('input[type=file]')){
    const section=file.closest('section'),kind=file.dataset.kind;
    const clear=$('[data-clear-history]',section),status=$('[role=status]',section);
    let pending,seq=0;
    file.onchange=async()=>{
      const version=++seq,source=file.files[0];
      pending?.abort();pending=new AbortController();
      delete form.dataset[kind];
      sync();clear.hidden=!source;status.textContent='';
      if(!source)return;
      status.textContent='正在核对文件…';
      try{
        if(source.size>256*1024*1024)throw new Error('请选择 256 MB 以内的文件。');
        const q=new URLSearchParams({project,run:release.run_id,release:release.release_id,kind});
        const info=await request('/workspace/iteration-source?'+q,source,pending.signal,scope);
        if(seq!==version||!form.isConnected||project!==s.job?.project_id||scope!==s.scope)return;
        if(!info.ticket||(kind==='history'&&info.parent!==release.git_commit))throw new Error('无法核实来源，请重新选择。');
        form.dataset[kind]=info.ticket;
        status.textContent=kind==='history'
          ?`已核对 · 起点改为 ${info.commit.slice(0,10)}。新增 ${num(info.commits)} 次提交，涉及 ${num(info.files)} 个文件，需在本轮复验。`
          :`已核对 · ${num(info.bytes)} 字节 · SHA-256 ${info.sha256.slice(0,12)}…`;
        sync();
      }catch(err){if(seq===version)status.textContent=err.message||'读取失败，请重新选择。';}
    };
    clear.onclick=()=>{file.value='';file.onchange();};
  }
}
A.iterate=el=>{
  const release=el.dataset.release?s.releases?.find(v=>v.release_id===el.dataset.release):currentRelease();
  if(!release||!canIterate())throw new Error('请查看当前版本和未完成的迭代。');
  s.iteration=release;
  panel('发起新一轮',`<form data-form="iterate"><div class="diabody formgrid">
   <div class="tip">继承 ${e(release.run_id)} · ${e(release.git_commit?.slice(0,10))} 的代码和确认过的需求。新方案确认后再开发。</div>
   <label>下一版准备改什么<textarea name="text" rows="6" required placeholder="说明希望新增、调整或移除的功能，哪些行为需要保持…"></textarea></label>
   ${S.interfaceChoice()}
   ${S.accessFields(s.job.settings?.research_mode||'local')}
   ${s.job.can_route_models?S.modelFields(s.job.settings?.task_models):''}
   ${historyInput()}
   ${S.fallbackFields()}</div>${foot('生成迭代方案','','arrow')}</form>`,
   {symbol:'branch',focus:'textarea',kind:'editing'});
  wireHistory($('#panel form[data-form=iterate]'),release);
};
async function startIteration(text,release=currentRelease(),quota_fallback=null,tickets={}){
  if(!release||!canIterate())throw new Error('当前已有其他未结束的迭代，或未找到交付版本。');
  const job=await operate('iterate',{run:release.run_id,release_id:release.release_id,text,studio:true,quota_fallback,...tickets});
  close();s.releases=null;go(projectRoute(job.id));
}
S.startIteration=startIteration;
F.iterate=(data,form)=>{
  if(unfinished(form))throw new Error('请先核对所选文件，或将它清除。');
  const tickets={ui_preview:data.ui_preview||'auto',skill_network:data.skill_network==='yes',
    research_mode:data.research_mode||'local',task_models:S.modelValues(data)};
  if(form.dataset.history)tickets.history_ticket=form.dataset.history;
  if(form.dataset.material)tickets.material_ticket=form.dataset.material;
  return startIteration(data.text,s.iteration,S.fallbackPolicy(data),tickets);
};

const config=(action='list',fields={},signal)=>request('/workspace/cli-config',{action,...fields},signal);
function checks(cap){
  const status=(v,desc)=>v===true?badge('done','通过'):v===false?badge('failed','未通过'):badge('waiting',desc);
  return `<div class="caplist">${[['login','会话登录','user'],['read','读取项目','document'],['write','写入文件','edit'],['terminal','终端执行','terminal'],['browser','浏览器实测','monitor'],...(cap?.isolation!=null?[['isolation','相邻目录隔离','shield']]:[])].map(([v,name,sym])=>`<div class="between">
     <span class="row">${i(sym,17)}${name}</span>${status(cap?.[v],'未测试')}</div>`).join('')}</div>
    ${cap?.terminal!=null?`<div class="hint">命令　${e(cap.terminal_by||'工作台代执行')}${cap.browser!=null?`<br>浏览器　${e(cap.browser_by||'工作台代执行')}`:''}</div>`:''}
    ${cap?.desktop_runtime?runtimeCard({items:[cap.desktop_runtime]}):''}
    ${cap?.node_runtime?.limited?runtimeCard({items:[cap.node_runtime]}):''}
    ${cap?.browser_error||cap?.error?`<div class="warningbox"><pre>${e(cap.error||cap.browser_error)}</pre></div>`:''}`;
}
V.settings=async signal=>{
  const result=await config('list',{},signal);
  if(signal?.aborted||s.page!=='settings')return;
  const current=result.active,available=result.tools.some(r=>r.supported&&r.key===current);
  const clients=result.tools.filter(r=>r.supported),found=clients.filter(x=>x.path);
  const first=clients.find(x=>x.key===s.configKey)||clients.find(x=>x.key===result.default)||clients.find(x=>x.key===current)||found[0]||clients[0];
  s.config=result;
  $('#content').innerHTML=`<div class="page settingspage">
    <div class="pagetitle"><div><h1>执行器设置</h1><p>选择本机 CLI，检查它在独立工作区内的实际操作能力。</p></div>
      ${b('classic','panels','原版工作台')}</div>
    <div class="settingsgrid"><div class="stack">
    <div class="card clientlist">
      <div class="between"><div><h3>本机执行器</h3><p class="hint">已找到 ${found.length} 个程序 · 可接入 ${clients.length} 家</p></div>${i('terminal',22)}</div>
      <div class="clienttiles">${clients.map(r=>`<button class="clienttile" data-action="chooseClient" data-key="${r.key}" aria-pressed="${r===first}">
        <span class="clistatus ${r.path?'located':''}"></span><span><b>${e(r.name)}</b>
        <small>${r.path?'已找到':'未检测到'}${r.key===current?' · 使用中':''}${r.key===result.default?' · 默认':''}</small></span>${i('next',14)}</button>`).join('')}</div>
      ${clients.map(r=>`<form data-form="path" data-client="${r.key}" class="formgrid clientedit" ${r===first?'':'hidden'}>
        <div class="between wrap"><h3>${e(r.name)}</h3><small>命令　<code>${e(r.commands.join(' / '))}</code></small></div>
        <input type="hidden" name="key" value="${r.key}">
        <label>程序路径<input name="path" spellcheck="false" value="${e(r.manual)}" placeholder="${e(r.path||'留空自动检测，或填写已安装的程序完整路径')}"></label>
        <label>模型标识<input name="model" spellcheck="false" value="${e(r.model)}" placeholder="${e(r.model_hint)}" ${r.model_editable?'':'disabled'}></label>
        ${r.key==='codex'?`<label>思考与执行<select name="effort">
          <option value="">沿用启动设置</option>${S.effortOptions(r.effort)}
        </select></label><p class="hint">影响常规 Codex 调用。Max 为最高思考深度，Persistent 用于持续执行，可能增加用量。只想用于一项任务时，请在执行画布为该节点设置。</p>`:''}
        <p class="hint">${r.key==='trae'?'使用 TRAE Code CLI 2.0 的 traecli 命令。':r.key==='opencode'?'模型可填写供应商和模型标识，例如 provider/model。':''}${r.model_editable?'沿用本机客户端登录。保存路径和模型不会调用模型。':'请在客户端直接选择模型。'}</p>
        <div class="row wrap"><button type="submit" class="btn small">保存设置</button>${b('connectTest','pulse','测试连接','small',`data-key="${r.key}"`)}
        ${b('prefer','check','设为默认','primary small',`data-key="${r.key}"`)}</div>
        <small class="configresult" role="status"></small>
      </form>`).join('')}
    </div>
    <div class="tip">重启应用后使用新配置，正在运行的任务保留原执行器。测试连接和完整自检会发送真实请求并消耗用量。</div>
    <div class="card pref"><h3>数据与历史</h3><p>项目的讨论、实测、接管和版本记录保存在本机。可以在原版工作台中继续查看旧版工作流。</p>
      <div class="row wrap">${b('classic','history','查看原版数据')}${window.chrome?.webview?b('dataFolder','folder','本机数据目录'):''}</div></div>
    </div><div class="stack">
    <div class="card pref"><div class="between"><h3>环境自检</h3>${available?badge('running',label(current)):badge('waiting','未接入')}</div>
    <p>${e(result.access||'请选择可用执行器。')}</p>${checks(result.capabilities)}
    <div class="hint">在临时项目读写随机内容，检查命令和浏览器的实际结果。支持项目工具的执行器会同时检查能否在对话中直接操作。</div>
    ${available?b('fullProbe','shield','执行完整自检','primary'):''}
    <div id="probeStatus" aria-live="polite"></div></div>
    <div class="card pref"><div class="between wrap"><h3>本机环境</h3>${b('localCheck','pulse','检查本机环境','small')}</div>
      <p class="hint">使用临时项目验证 Git、终端、数据库和浏览器，不调用模型。Windows 安装版与便携版还会在独立桌面实测窗口组件。</p>
      <div id="runtimeHealth" aria-live="polite">${s.runtimeHealth?runtimeCard(s.runtimeHealth):''}</div></div>
    <div class="card pref"><h3>项目权限</h3><p>各节点在独立分支中操作完整项目。接管后可修改文件、执行命令和交还复验。</p><p>在新项目的协作设置中，可按项目授权 CodeBuddy 积分耗尽后由指定的 Codex 模型继续。</p></div>
    </div></div></div>`;
};
A.dataFolder=()=>window.chrome?.webview?.postMessage({action:'data'});
A.chooseClient=el=>{
  s.configKey=el.dataset.key;
  for(const button of $$('.clienttile'))button.setAttribute('aria-pressed',button===el?'true':'false');
  for(const form of $$('.clientedit'))form.hidden=form.dataset.client!==s.configKey;
};
const readClient=el=>({key:el.dataset.key,path:el.form.elements.path.value.trim(),model:el.form.elements.model.value.trim(),effort:el.form.elements.effort?.value});
F.path=async data=>{s.configKey=data.key;await config('save',data);await refresh();toast('已保存设置，重启应用后生效。');};
A.prefer=async el=>{
  s.configKey=el.dataset.key;
  await config('select',readClient(el));
  await refresh();toast('已保存默认执行器，重启应用后生效。');
};
A.connectTest=async el=>{
  const report=$('.configresult',el.form);
  report.textContent='正在连接所选模型…';
  try{await config('probe',readClient(el));report.textContent='已收到测试回复。完整的项目读写能力请在重启后自检。';}
  catch(error){report.textContent=error.message;}
};
function runtimeCard(report){
  return `<div class="caplist">${report.items.map(r=>`<div class="healthitem"><div class="between"><strong>${e(r.label)}</strong>${r.limited?badge('waiting','部分可用'):r.ok?badge('done','通过'):r.optional?badge('waiting','可选'):badge('failed','未通过')}</div><small>${e(r.detail)}</small></div>`).join('')}</div>`;
}
A.localCheck=async()=>{
  const box=$('#runtimeHealth');
  if(!box)return;
  box.innerHTML=`<p class="row"><span class="spin"></span> 正在用临时项目实测…</p>`;
  try{
    s.runtimeHealth=await post('local_check');
    if(box.isConnected)box.innerHTML=runtimeCard(s.runtimeHealth);
  }catch(err){box.textContent=err.message;}
};
A.fullProbe=async()=>{
  const status=$('#probeStatus');
  status.innerHTML=`<span class="row muted"><span class="spin"></span> 正在进行真实自检…</span>`;
  try{
    const result=await config('project_probe');
    if(s.page==='settings')await refresh();
    toast(result.status||'自检结束',!result.capabilities?.ready||result.capabilities?.browser===false);
  }finally{status.textContent='';}
};
})(Studio);
