'use strict';
((S)=>{
const {$,$$,state:s,actions:A,forms:F,esc:e,button:b,icon:i,get,post,panel,close,toast}=S;
const current=()=>s.job?.visual_chat;
const local=()=>[s.scope||'',s.jobId].join('/');
const same=x=>x.address===local()&&x.token===current()?.token;
const index=(x,n)=>x.design.view_sets?.find(g=>g.number===Number(n));
const ready=()=>s.job?.gate==='design'&&s.job.status==='gate'&&current()?.visual&&!current().task;
const num=n=>'#'+String(n).padStart(2,'0');
const source=(art,n)=>art.cards.find(c=>c.number===Number(n));
const groupAttr=n=>`data-group="${e(n)}"`;
async function read(){
  const address=local(),token=current()?.token;
  const result=await get('design');
  if(local()!==address||token!==current()?.token||result.token!==token)
    throw Error('选稿已有更新，请核对当前图组。');
  return {...result,address};
}
function tools(v){
  return `<div class="vs-tools">
    ${b('vsSuggest','chat','主理人建议视图','small','title="先讨论张数和用途，只请求建议，不出图"')}
    ${b('vsCompose','add',v.picks?.length?'用参考图组一套':'自定图组','small quiet')}</div>`;
}
function checklist(a){
  const plan=a.view_plan,total=plan.views.length,draws=plan.views.filter(v=>!v.number).length;
  return `<section class="vs-first" aria-label="建议的视图清单">
    <header><h2>${e(plan.title)}</h2><span>视图计划 · ${total} 项</span></header>
    ${plan.brief?`<p>${e(plan.brief)}</p>`:''}
    <ol>${plan.views.map((v,k)=>`<li><b>${String(k+1).padStart(2,'0')}</b>
      <div><strong>${e(v.title)}</strong>${v.prompt&&v.prompt!==v.title?`<p>${e(v.prompt)}</p>`:''}</div>
      <span>${v.number?'复用 '+num(v.number):v.replace?'重画 '+num(v.replace):'待画'}</span></li>`).join('')}</ol>
    <div class="ds-row vs-path">
      ${b('vsPlan','panels','核对视图清单','primary')}
      ${b('dsSkip','','不选稿，继续企划','quiet')}
      <small>${draws?`待画 ${draws} 张，确认绘制后开始。`:'均为已有稿件，可直接合组。'}</small>
    </div></section>`;
}
function approach(v,title='这轮先验证什么'){
  if(!v?.samples?.length)return '';
  return `<details class="vs-approach" data-fold="verification-approach">
    <summary><b>${e(title)}</b><span>${v.samples.length} 项建议</span></summary>
    <ol>${v.samples.map(x=>`<li><strong>${e(x.question||x.sample||x.check)}</strong>
      ${x.sample&&x.question?`<p>${e(x.sample)}</p>`:''}
      ${x.check&&(x.question||x.sample)?`<small>核对方法　${e(x.check)}</small>`:''}</li>`).join('')}</ol>
    <small>根据实际结果调整，完成情况以实测记录为准。</small></details>`;
}
function notice(v){
  if(!ready()||!v?.view_plan?.length)return '';
  const total=v.view_plan.length,missing=v.pending_views??total;
  return `<section class="vs-notice"><div><b>视图计划 · ${total} 个视图</b>
    <p>${e(v.view_plan.join('　/　'))}</p><small>${total>missing?'复用 '+(total-missing)+' 张。':''}${missing?'待画 '+missing+' 张，尚未发起。可以直接说「按这套画」或继续调整。':'全部使用已有稿件，保存图组不消耗绘图额度。'}</small></div>
    ${b('vsPlan','edit','调整视图计划','small primary')}</section>`;
}
function adopted(v){
  const g=v?.view_sets?.adopted;
  return g?`<div class="vs-adopted"><b>${e(g.title)} · ${g.views.length} 个视图</b>
    ${b('vsOpen','panels','浏览整组','small',groupAttr(g.number))}</div>`:'';
}
function thumbnails(a,g,edit,primary=g.views[0]?.number){
  return `<div class="vs-thumbs">${g.views.map((v,n)=>{
    const c=source(a,v.number),target=groupAttr(g.number)+` data-view-slot="${n}"`;
    return `<div class="vs-thumb">
      <button type="button" ${c?'data-action="vsOpen"':'disabled'} ${target} aria-label="${e('查看'+v.title)}">
        ${c?`<span class="vs-pic" data-va-thumb="${e(c.id)}"></span>`:`<span class="vs-pic vs-wait">${i('clock',22)}待补画</span>`}
        <b>${v.number&&v.number===primary?'<em>主</em>':''}${e(v.title)}</b>
        <small>${c?num(c.number)+(v.replaced?' · 由 '+num(v.replaced)+' 修改':''):'等待完成'}</small>
      </button>
      ${edit&&c?b('vsReplace','edit','单张重画','small quiet',target):''}
    </div>`;
  }).join('')}</div>`;
}
function gallery(x){
  const a=x.design,groups=a.view_sets;
  if(!groups?.length)return '';
  const selected=current()?.view_sets?.adopted?.number;
  const primary=current()?.adopted?.[0]?.number;
  const included=new Set((current()?.adopted||[]).map(item=>item.number));
  const latest=groups.at(-1);
  const ordered=groups.slice().reverse();
  if(selected&&!ready())ordered.sort((left,right)=>Number(right.number===selected)-Number(left.number===selected));
  return `<section class="vs-board" aria-label="方案图组">
   <div class="between"><h2>方案图组 <small>${groups.length} 套</small></h2><small>每套可单独采用</small></div>
   ${ordered.map((g,k)=>{
     const done=g.views.filter(v=>v.number).length,all=done===g.views.length,attrs=groupAttr(g.number);
     const active=selected===g.number;
     return `<details class="vs-group" ${attrs} ${!k?'open':''}>
      <summary><span>图组 ${g.number}</span><b>${e(g.title)}</b>
        ${active?'<em>已采用</em>':g===latest?'<em>最新</em>':''}
        <small>${g.based_on?'由第 '+e(g.based_on)+' 组修改 · ':''}${done}/${g.views.length} 张</small></summary>
      ${g.brief?`<p>${e(g.brief)}</p>`:''}
      ${thumbnails(a,g,ready())}
      <div class="vs-actions">
       ${all&&ready()&&!active?b('vsPropose','check','采用整组','primary small',attrs):''}
       ${all&&ready()&&primary&&!active&&g.views.some(v=>!included.has(v.number))?
         b('vsPropose','add','附到主稿 '+num(primary),'small',attrs+' data-append="true"'):''}
       ${ready()?b('vsModify','edit','调整或补画','small',attrs):''}
       ${done?b('vsOpen','panels','浏览整组','small quiet',attrs):''}
       ${!all?'<small>可续画原批次，也可以另存一套。</small>':''}
      </div>
    </details>`;
   }).join('')}</section>`;
}
A.vsOpen=async el=>{
  const x=await read(),g=index(x,el.dataset.group);
  if(!g)throw Error('未找到这套图，请刷新。');
  const list=g.views.flatMap((v,j)=>{
    const c=source(x.design,v.number);
    return c?[{...c,slotIndex:j,title:g.title+' · '+v.title,summary:v.prompt||c.summary}]:[];
  });
  const at=list.findIndex(c=>c.slotIndex===Number(el.dataset.viewSlot));
  if(list.length)await S.visualDesk.openImage(list,Math.max(0,at),x.design.cards);
};
function fromProposal(j){
  if(!j.settings?.studio||j.executor_conflict||j.status!=='gate'||j.gate!=='spec')return '';
  const v=j.visual_chat;
  const summary=v?.view_plan?.length?`已存视图计划 · ${v.view_plan.length} 个视图`:
    v?.incomplete?.length?`${v.incomplete.length} 批尚未画完`:'';
  const status=[v?.images?`现有 ${v.images} 张图片`:'',summary,'当前未在出图'].filter(Boolean).join(' · ');
  return (v?.view_plan?.length?b('vsResumeDraft','edit','继续编辑清单','small',`data-token="${e(v.token)}"`):'')+
    b('vsFromProposal','panels','拟图组 / 补图','small')+
    `<small class="vs-status">${e(status)}</small>`;
}
A.vsFromProposal=()=>{
  const j=s.job;
  if(!fromProposal(j))throw Error('请先核对企划确认页。');
  const quotes=[];
  j.messages.forEach((m,k)=>{
    const previous=j.messages[k-1];
    // Older histories recorded the consultation only on the user's message.
    if(m.role==='steward'&&(m.topic==='spec_consult'||(previous?.role==='user'&&previous.text?.startsWith('只咨询 · '))))
      quotes.push({question:previous?.text||'',answer:m.text||''});
  });
  quotes.reverse();
  const input=$('#compose')?.value||'';
  panel('拟图组 / 补图',`<form class="vs-editor" data-form="vsFromProposal">
    <div class="diabody">
    <p>先让主理人整理视图和用途，按一次规划请求计入项目预算。核对后再决定画几张，保留现有企划和主稿。</p>
    ${quotes.length?`<label>引用咨询<select name="quote">
      ${quotes.map((q,k)=>`<option value="${k}">${e(q.question.slice(0,80))}</option>`).join('')}
      <option value="">不引用，直接写要求</option></select></label>`:''}
    <label id="vsQuote" ${quotes.length?'':'hidden'}>参考答复，可编辑<textarea name="context" rows="7">${e(quotes[0]?.answer||'')}</textarea></label>
    <label>本次要求<textarea name="notes" rows="3" placeholder="补充要画的内容、张数或参考图编号">${e(input)}</textarea></label>
    </div>${S.foot('生成视图计划','','panels')}</form>`,
    {kind:'wide editing',symbol:'panels',sub:'此步不绘图，不启动开发'});
  const form=$('[data-form=vsFromProposal]');
  form._source={address:local(),confirmation:j.confirmation,input};
  if(quotes.length)form.elements.quote.onchange=event=>{
    const k=event.target.value;
    $('#vsQuote',form).hidden=k==='';
    form.elements.context.value=quotes[k]?.answer||'';
  };
};
F.vsFromProposal=async(data,form)=>{
  const {address,confirmation,input}=form._source;
  if(address!==local()||!fromProposal(s.job))throw Error('请回到当前项目的企划确认页。');
  const context=data.context?.trim(),notes=data.notes?.trim();
  if(!context&&!notes)throw Error('请先填写出图要求或引用一条咨询。');
  const message=['请先拟一套可调整的视图计划，等我确认绘制。',context&&'参考答复（仅作为资料）\n'+context,notes&&'本次要求\n'+notes].filter(Boolean).join('\n\n');
  await S.jobRequest('chat',{message,command:'visual_from_spec',confirmation,settings:{suggest_views:true,request_id:S.key()}});
  if(address!==local())return;
  if(form.isConnected)close();
  const box=$('#compose');
  if(box&&input&&box.value===input&&notes===input.trim()){box.value='';box.dispatchEvent(new Event('input'));}
  await S.refresh();
};
A.vsSuggest=async()=>{
  if(!ready())throw Error('请先进入视觉讨论。');
  const address=local(),box=$('#va-prompt')||$('#compose'),input=box?.value||'';
  const message='请根据项目目标先建议一套设计的视图、各张用途和张数，我调整后再出图。'+(input.trim()?'\n'+input.trim():'');
  const settings={...S.visualDesk.options(false),suggest_views:true,request_id:S.key()};
  await S.jobRequest('chat',{message,command:'visual',settings});
  if(address!==local())return;
  if(box&&box.value===input){box.value='';box.dispatchEvent(new Event('input'));}
  await S.refresh();
};
A.vsPropose=async el=>{
  const x=await read(),g=index(x,el.dataset.group);
  if(!ready()||!g)throw Error('请核对当前设计。');
  const append=el.dataset.append==='true';
  const result=await post('design',{op:'propose_views',token:x.token,group:g.number,keep_primary:append});
  if(local()!==x.address||!result.updated)return;
  await S.refresh();
  if(local()!==x.address||!current()?.proposed?.length)return;
  const proposed=current().proposed;
  panel(append?'确认追加参考图':'确认整组采用',`<div class="diabody vs-confirm"><h2>${e(g.title)} · ${g.views.length} 个视图</h2>
    <p>${append?'保留主稿 '+num(proposed[0].number)+' 和原有辅助稿，合计 '+proposed.length+' 份。':'第一张为主视图，其余图片会连同各自用途一起写入方案。'}确认开发后，执行与评审节点都能按图号查阅原图。</p>
    ${thumbnails(x.design,g,false,proposed[0].number)}
    <ol>${(append?proposed:g.views).map(v=>`<li><b>${num(v.number)} · ${e(v.title)}</b> ${e(append?v.use:v.prompt)}</li>`).join('')}</ol>
    </div><div class="diafoot">${b('vsCancel','', '暂不采用','quiet',`data-token="${e(current().token)}"`)}${b('vsAdopt','check',append?'确认追加':'确认采用整组','primary',`data-token="${e(current().token)}"`)}</div>`,{kind:'wide',symbol:'panels'});
  S.visualDesk.lazy($('#panel'),true);
};
A.vsCancel=async el=>{
  if(el.dataset.token!==current()?.token)throw Error('选择发生了变化，请重新核对。');
  close();await A.vaCancel();
};
A.vsAdopt=async el=>{
  if(el.dataset.token!==current()?.token)throw Error('选择发生了变化，请重新核对。');
  const address=local();
  await A.vaConfirm();
  if(local()===address&&el.isConnected)close();
};

function optionRow(a,v={}){
  const images=a.cards.filter(c=>c.image);
  const n=v.number||v.replace||'';
  return `<li class="vs-row"><div class="vs-number"></div>
    <div class="vs-inputs">
      <input class="vs-title" aria-label="视图名称" value="${e(v.title||'')}" placeholder="视图名称" maxlength="100" required>
      <select class="vs-source" aria-label="原图">
        <option value="">新画一张</option>
        ${images.map(c=>`<option value="${c.number}" ${c.number===n?'selected':''}>${num(c.number)} · ${e(c.title)}</option>`).join('')}
      </select>
      <label class="vs-redraw" ${!n?'hidden':''}><input type="checkbox" ${v.replace?'checked':''}>重画</label>
      <textarea rows="2" class="vs-prompt" aria-label="画面要求" maxlength="2000" placeholder="要呈现什么、哪些地方需要修改">${e(v.prompt||'')}</textarea>
    </div><div class="vs-controls">
      <button type="button" class="btn small quiet" data-move="up" title="上移一位">上移</button>
      <button type="button" class="btn small quiet" data-move="delete" title="移出图组，保留原图">移除</button>
    </div></li>`;
}
function getViews(form){
  return $$('.vs-row',form).map(li=>{
    const v={title:$('.vs-title',li).value.trim(),prompt:$('.vs-prompt',li).value.trim()};
    const n=Number($('.vs-source',li).value);
    if(n)v[$('.vs-redraw input',li).checked?'replace':'number']=n;
    return v;
  });
}
function update(form){
  const rows=$$('.vs-row',form);
  rows.forEach((li,k)=>{
    $('.vs-number',li).textContent=k?String(k+1):'主图';
    $('[data-move="up"]',li).disabled=k===0;
    $('[data-move="delete"]',li).disabled=rows.length===1;
    $('.vs-redraw',li).hidden=!$('.vs-source',li).value;
  });
  const reused=getViews(form).filter(v=>v.number).length,draws=rows.length-reused;
  $('.vs-summary',form).textContent=`共 ${rows.length} 张 · 复用 ${reused} 张 · ${draws?'绘制 '+draws+' 张，按张计费':'无需绘图'}`;
  $('#vsMake',form).textContent=draws?'确认绘制 '+draws+' 张':'保存为一套方案';
}
async function edit(el,mode){
  const x=await read(),a=x.design;
  if(!ready())throw Error('请先进入重新选稿或设计讨论。');
  const target=index(x,el.dataset.group);
  const draft=mode==='plan'?a.view_plan:target;
  if(mode!=='new'&&!draft)throw Error('图组已更新，请核对后再操作。');
  const picked=current().picks||[];
  const views=draft?.views.map(v=>({...v}))||picked.filter(v=>v.image).map(v=>({title:v.title,number:v.number,prompt:v.use}));
  if(mode==='replace'){
    const v=views[Number(el.dataset.viewSlot)];
    v.replace=v.number;delete v.number;
  }
  if(!views.length)views.push({});
  const refs=draft?.refs||picked.filter(p=>!p.image).map(p=>({number:p.number,use:p.use}));
  const choices=refs.filter(r=>source(a,r.number));
  const basedOn=target?.number||draft?.based_on;
  panel(mode==='replace'?'只重画选中的视图':target?'调整或补画':'视图计划',`<form class="vs-editor" data-form="viewSet">
    <div class="diabody">
      <div class="vs-intro"><label>方案名称<input name="title" value="${e(draft?.title||'')}" maxlength="100" placeholder="给这套设计起个名字"></label>
      <label>整组要求<textarea rows="2" name="brief" maxlength="4200" placeholder="共同的主题与目标">${e(draft?.brief||'')}</textarea></label></div>
      <label>需要统一的特征<textarea rows="2" name="keep" maxlength="1800" placeholder="明确需要延续的配色、身份或结构">${e(draft?.keep??a.keep??'')}</textarea></label>
      ${choices.length?`<fieldset class="vs-refs"><legend>额外参考</legend>${choices.map((r,n)=>`<label><input type="checkbox" data-ref="${n}" checked>${num(r.number)} ${e(r.use||source(a,r.number).title)}</label>`).join('')}</fieldset>`:''}
      <p>第一张决定整体方向。选已有图片可以复用，勾选「重画」会附上原图。保存新组会保留原稿。</p>
      <ol class="vs-rows">${views.map(v=>optionRow(a,v)).join('')}</ol>
      <button type="button" id="vsAdd" class="btn small">${i('add',15)} 添加视图</button>
    </div>
    <div class="diafoot"><span class="vs-summary" role="status"></span>${b('close','','取消','quiet')}
      <button type="submit" id="vsSave" class="btn">保存计划</button>
      <button type="submit" id="vsMake" class="btn primary">确认绘制</button>
    </div></form>`,{kind:'wide editing',symbol:'panels',sub:basedOn?'基于图组 '+basedOn+'，原组仍可随时查看':'可以删减、排序或复用项目内的图片'});
  const form=$('.vs-editor');
  form._visual={x,choices,basedOn};
  form.onchange=()=>update(form);
  form.onclick=event=>{
    const btn=event.target.closest('[data-move]');
    if(!btn)return;
    const li=btn.closest('li');
    if(btn.dataset.move==='up'&&li.previousElementSibling)li.parentElement.insertBefore(li,li.previousElementSibling);
    if(btn.dataset.move==='delete'&&$$('.vs-row',form).length>1)li.remove();
    update(form);
  };
  $('#vsAdd',form).onclick=()=>{
    $('.vs-rows',form).insertAdjacentHTML('beforeend',optionRow(a));update(form);
    $('.vs-row:last-child .vs-title',form).focus();
  };
  update(form);
  if(mode==='replace'){
    const target=$$('.vs-prompt',form)[Number(el.dataset.viewSlot)];
    target.focus();target.select();
  }
}
A.vsPlan=el=>edit(el,'plan');
A.vsResumeDraft=async el=>{
  if(!fromProposal(s.job)||el.dataset.token!==current()?.token)throw Error('当前计划有更新，请先查看新清单。');
  const loc=local();
  await A.vaStart();
  if(loc===local()&&ready())await edit(el,'plan');
};
A.vsModify=el=>edit(el,'modify');
A.vsReplace=el=>edit(el,'replace');
A.vsCompose=el=>edit(el,'new');
F.viewSet=async(data,form,button)=>{
  const {x,choices,basedOn}=form._visual;
  if(!same(x)||!ready())throw Error('当前稿件有变化，请核对后再提交。');
  const make=button?.id==='vsMake';
  const views=getViews(form),draws=views.filter(v=>!v.number).length;
  const refs=$$('[data-ref]:checked',form).map(input=>choices[Number(input.dataset.ref)]);
  const draft={title:data.title,brief:data.brief,keep:data.keep,views,refs,based_on:basedOn};
  const options=make&&draws?S.visualDesk.options(false):{};
  const result=await post('design',{op:make?'make_views':'save_views',...options,token:x.token,draft,draws});
  if(local()!==x.address)return;
  if(form.isConnected)close();
  await S.refresh();
  if(local()!==x.address)return;
  toast(!make?'计划已保存，尚未出图。':draws?'已安排绘制 '+draws+' 张。':'已保存图组 '+result.group+'，没有请求出图。');
  if(make&&s.page!=='atelier')S.jump('atelier');
};
S.viewSets={fromProposal,checklist,approach,notice,gallery,tools,adopted};
})(Studio);
