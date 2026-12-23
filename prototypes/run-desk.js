/* Live, version-aware workspace for the original steward view.
 * Text from repositories, users, and executors never becomes HTML.
 */
(() => {
  'use strict';
  const make=(tag,cls='',value='')=>{
    const n=document.createElement(tag);
    if(cls)n.className=cls;
    if(value!=='' && value!=null)n.textContent=String(value);
    return n;
  };
  const box=(cls,...children)=>{
    const n=make('div',cls);
    n.append(...children.filter(x=>x!=null));return n;
  };
  const txt=(value,cls='')=>make('span',cls,value);
  const title=(value,cls='')=>make('h3',cls,value);
  const p=(value,cls='')=>make('p',cls,value);
  const pre=value=>make('pre','ow-code',typeof value==='string'?value:JSON.stringify(value,null,2));
  const glyphs={
    graph:'M3 3h7v6H3zM14 15h7v6h-7zM10 6h7v9M6.5 9v8H14',
    folder:'M2 6V4h8l2 3h10v13H2zM2 10h20',
    clock:'M12 7v5l4 2M21 12a9 9 0 1 1-18 0a9 9 0 0 1 18 0',
    fork:'M7 3a2 2 0 1 1 0 4a2 2 0 1 1 0-4M7 7v10m0 0a2 2 0 1 1 0 4a2 2 0 1 1 0-4M7 15c0-6 10-1 10-8m0-4a2 2 0 1 1 0 4a2 2 0 1 1 0-4',
    chat:'M4 4h16a1 1 0 0 1 1 1v12H10l-6 4v-4H3V5a1 1 0 0 1 1-1M7 9h10M7 13h6',
    expand:'M9 3H3v6m12-6h6v6M3 15v6h6m6 0h6v-6',
    back:'M20 12H4M11 5l-7 7 7 7',next:'M4 12h16m-7-7 7 7-7 7',
    check:'M5 12l5 5L20 6', plus:'M4 12h16M12 4v16',down:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
    file:'M5 2h9l5 5v15H5zM14 2v6h5M8 12h8M8 16h6',
    pen:'M4 20l5-1L21 7l-4-4L5 15zM14 6l4 4',
    path:'M3 7h18M3 12h18M3 17h12', close:'M6 6l12 12M6 18L18 6',
    cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
    pause:'M6 5h12v14H6z',pulse:'M2 12h5l3-8 4 16 3-8h5',retry:'M4 12a8 8 0 1 1 2 6M4 5v7h7',
    grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    search:'M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0M15 15l6 6',
    config:'M3 6h7m4 0h7M3 12h2m4 0h12M3 18h12m4 0h2M10 4v4m-5 2v4m10 2v4'
  };
  function icon(key) {
    const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
    svg.setAttribute('viewBox','0 0 24 24'); svg.setAttribute('aria-hidden','true');
    svg.setAttribute('class','ow-icon');path.setAttribute('d',glyphs[key]||glyphs.file);
    svg.append(path);return svg;
  }
  function button(label,fn,cls='',symbol) {
    const n=make('button','ow-button '+cls); n.type='button';
    if(symbol)n.append(icon(symbol));
    n.append(txt(label));n.addEventListener('click',fn);return n;
  }
  const stat={waiting:'等上游',blocked:'受阻',ready:'待派发',input_required:'等补充',review:'评审中',running:'执行中',done:'已完成',
    completed:'已完成',failed:'未通过',stopped:'已停止',succeeded:'已通过',passed:'通过',active:'进行中',paused:'已暂停',
    queued:'已排队',requested:'正在停稳',held:'人工接管',applied:'已读取',verified:'复验通过',attempted:'已执行，待复验',
    returned:'已交还',transferred:'已转交',cancelled:'已取消'};
  const phases={development:'开发',integration:'集成',verification:'验收',planning:'编排',documentation:'交付',contract:'接口约定'};
  const roleNames={develop:'开发 Agent',integrate:'集成仲裁 Agent',review:'验收 Agent',steward:'项目主理人',arbiter:'仲裁 Agent',test:'测试 Agent'};
  const checks={inspect:'环境检查',setup:'依赖配置',browser:'浏览器实测',test:'功能测试',entry:'真实入口',unit_tests:'单元测试',syntax:'语法检查'};
  const intentNames={interrupt:'停止本次调用',note:'追加要求',repair:'定向修复',takeover:'接管',return:'交还复验',amend:'调整协作',write:'修改文件',delete:'移除文件',command:'执行命令',question:'提问'};
  const label=s=>stat[s]||s||'待处理';
  const pill=(s,value)=>make('span','ow-pill is-'+s,value||label(s));
  const clock=t=>t?new Date(typeof t==='number'?t*1000:t).toLocaleTimeString('zh-CN',{hour12:false}):'';
  const short=s=>String(s||'').slice(0,8);
  const json=x=>typeof x==='string'?x:JSON.stringify(x,null,2);
  const pick=(s,def='')=>{try{return typeof s==='string'?JSON.parse(s):s||def;}catch{return def;}};
  const reason=e=>pick(e)?.message||(typeof e==='string'?e:'');
  const caption=label=>make('h4','ow-caption',label);
  const empty=(msg,sub)=>box('ow-empty',icon('folder'),title(msg),sub?p(sub):null);
  function selectRow(name,values,value,handler) {
    const select=make('select','ow-select');select.setAttribute('aria-label',name);
    for(const [v,t] of values)select.append(new Option(t,v));
    select.value=value;select.onchange=()=>handler(select.value);return select;
  }
  function details(label,...items) {
    const d=make('details','ow-fold');
    d.append(make('summary','',label),...items);return d;
  }
  function field(name,placeholder='',value='',multiline=false){
    const input=make(multiline?'textarea':'input','ow-input');
    input.setAttribute('aria-label',name);input.placeholder=placeholder;input.value=value;
    if(multiline)input.rows=3;
    return input;
  }
  const uniqueId=()=>crypto.randomUUID ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint32Array(5))).join('-');
  const line=(...items)=>box('ow-line',...items);
  const between=(...items)=>box('ow-line ow-between',...items);
  const textPath=path=>String(path||'').split('/').pop();
  const selectRunKey='ow-window-id';
  let owner;
  try{owner=sessionStorage.getItem(selectRunKey)||uniqueId();sessionStorage.setItem(selectRunKey,owner);}catch{owner=uniqueId();}
  const query=params=>{
    const q=new URLSearchParams();
    for(const [k,v] of Object.entries(params))if(v!=null && v!=='')q.set(k,v);
    return '/workspace/outcome?'+q;
  };
  async function request(params,body,signal){
    const response=await fetch(body?'/workspace/outcome':query(params),{
      cache:'no-store',method:body?'POST':'GET',headers:{'X-Window-Id':owner,...(body?{'Content-Type':'application/json'}:{})},
      signal,body:body?JSON.stringify(body):undefined});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error?.message||data.message||'未能完成操作');
    return data;
  }
  function modal(name,cls=''){
    const d=make('dialog','ow-modal '+cls);
    d.setAttribute('aria-label',name);
    const body=box('ow-modal-body');
    const close=button('关闭',()=>d.close(),'ow-soft','close');
    d.append(between(title(name),close),body);
    document.body.append(d);
    d.addEventListener('close',()=>d.remove(),{once:true});
    d.showModal();
    return {dialog:d,body};
  }
  function download(url,name){
    const a=make('a','ow-button ow-soft');a.download=name;a.href=url;a.append(icon('down'),txt('下载 '+name));
    return a;
  }
  const steps=[['groups','理解需求'],['race','小组讨论'],['confirm','确认方案'],['plan','任务编排'],['develop','开发与验收'],['delivery','交付']];
  const phaseIndex=job=>job?.status==='completed'?6:({intake:0,goal:0,groups:0,race:1,evaluate:1,merge:1,discussion:1,decisions:1,confirm:2,plan:3,start:3,develop:4,delivery:5})[job?.stage]??0;
  const fact=(key,value)=>box('ow-fact',txt(key),txt(value??'—'));
  function chapter(text,sub,cls=''){
    return box('ow-chapter '+cls,title(text),sub?p(sub,'ow-muted'):null);
  }

  window.createRunDesk=function createRunDesk(api){
    const {root,home,input,compose}=api;
    const start=home.querySelector('.wb-start'),rail=home.querySelector('.wb-home-rail');
    const welcome=box('ow-welcome',icon('graph'),txt('SE-AGENT  /  工作台'));
    start.prepend(welcome);
    const track=box('ow-track');home.querySelector('.wb-chat-bar').after(track);
    const startSteps=box('ow-start-steps',caption('项目如何推进'));
    [['描述目标','说清使用场景和完成标准。'],['讨论与反问','各组独立出案，关键分歧交给你。'],['确认产品方案','确认后按依赖并行开发。'],['实测与交付','查看实测记录、源码与版本。']].forEach(([t,s],i)=>{
      startSteps.append(box('ow-start-step',txt('0'+(i+1)),box('',title(t),p(s))));
    });
    rail.prepend(startSteps);
    const recent=box('ow-recent');rail.append(recent);
    const budget=button('本轮预算',()=>editBudget(),'ow-link','clock');
    const notice=box('ow-question');compose.before(notice);
    const questionOnly=button('仅提问',()=>{
      if(!input.value.trim()){input.placeholder='在这里写下问题，再点击「仅提问」…';input.focus();return;}
      api.send(input.value,'ask');
    },'ow-link','chat');
    questionOnly.title='只读查看工作副本并回答，不派发任务';
    api.quick.prepend(budget,questionOnly);
    const specPreview=box('ow-plan-preview');
    const hero=box('ow-jump');rail.prepend(hero);
    const groupBook=box('ow-group-book');hero.after(groupBook);
    const desk=make('section','ow-page');
    desk.hidden=true;desk.setAttribute('aria-label','运行工作台');root.append(desk);
    const top=box('ow-top'),stats=box('ow-stats'),alert=box('ow-alert'),row=box('ow-tabs');
    const content=box('ow-content'),stage=box('ow-stage'),panel=box('ow-panel');
    const bar=box('ow-work-head',top,stats,row);
    content.append(stage,panel);desk.append(bar,alert,content);
    alert.hidden=true;alert.setAttribute('role','status');
    const headers={graph:'编排画布',files:'项目产物',activity:'执行记录',versions:'交付版本'};
    let job=null,selected=null,info=null,node=null,task=null,attempt=null,tab='graph',panelTab='overview',
        expanded=false,active=false,current=null,pending=null,synchronizing=false,nextRefresh,revision=0,initial=true;
    let journal=[],events=[],search='',graphFilter='all',dense=false,focusFiles='',scale=1,autoScale=true;
    let channel='note',cache={},driver=false,smallDetail=false;
    const drafts=new Map();
    let errorTimer=0;
    const showAlert=(message,bad=false)=>{
      clearTimeout(errorTimer);delete alert.dataset.holdTask;alert.hidden=false;alert.dataset.error=String(bad);
      alert.replaceChildren(txt(message),button('关闭',()=>alert.hidden=true,'ow-link'));
      if(!bad)errorTimer=setTimeout(()=>alert.hidden=true,5900);
    };
    const address=()=>({project:job?.project_id,run:selected});
    const where=()=>({...address(),task,attempt});
    const scoped=()=>[job?.id,selected,task,attempt||'live'].join('.');
    const chosen=()=>info?.nodes.find(x=>x.id===task);
    const canEdit=()=>!!(info?.active && (!attempt || attempt===chosen()?.attempt));
    const held=()=>canEdit() && node?.hold?.state==='held' && node.hold.mine;
    const get=(params,signal)=>request(params,null,signal);
    const urlState=()=>{
      const u=new URL(location.href);
      for(const k of ['ow','rid','node','panel','attempt'])u.searchParams.delete(k);
      if(active){
        u.searchParams.set('ow',tab);u.searchParams.set('rid',selected);
        if(task&&(smallDetail||expanded||!matchMedia('(max-width:930px)').matches))u.searchParams.set('node',task);
        if(panelTab!=='overview')u.searchParams.set('panel',panelTab);
        if(attempt)u.searchParams.set('attempt',attempt);
      }
      window.history.replaceState(null,'',u);
    };
    const badge=n=>n.hold?pill(n.hold.state):pill(n.state);
    const scopeName=n=>(phases[n.phase]||'任务')+' · '+n.id;
    const describe=n=>{
      if(n.hold)return n.hold.mine?'你正在接管该节点':'此节点正由另一窗口跟进';
      if(n.state==='failed')return n.issue?.title || reason(n.error)||'打开实测记录，查看失败原因。';
      if(n.state==='running')return n.activity?.at?.(-1)?.label ||n.summary||'正在独立分支处理';
      if(n.state==='done')return n.summary||'工作已完成';
      const deps=n.depends_on.map(id=>info.nodes.find(x=>x.id===id)).filter(x=>x&&x.state!=='done');
      return deps.length?'等待 '+deps.map(x=>x.title).join('、'):n.state==='ready'?'前置条件已满足，等待派发':'等待前置任务';
    };
    const runAction=async(intent,extra={},opts={})=>{
      const stamp=scoped(), currentTask=task;
      if(driver)throw new Error('上一项操作仍在进行。');
      driver=true;
      try{
        const body={...address(),task:currentTask,version:info?.plan_ref.version,attempt_id:chosen()?.attempt,
          owner,intent,request_id:uniqueId(),...extra};
        const result=await request(null,body);
        if(stamp===scoped() && active){
          if(!opts.quiet)showAlert(intent==='takeover'?(result.state==='held'?'已接管。交还后会重新验证。':'正在等待当前调用停稳。'):
            intent==='return'?'已交还，等待复验。':result.paused?'已登记，项目仍保持暂停。':'已登记 '+short(result.request_id)+'，请查看操作记录。');
          if(intent==='takeover'&&result.state!=='held')alert.dataset.holdTask=currentTask;
          if(!opts.noRefresh)reload(true);
        }
        return result;
      }finally{driver=false;}
    };
    const safe=fn=>async e=>{
      const btn=e?.currentTarget;
      if(btn?.disabled)return;
      if(btn)btn.disabled=true;
      try{return await fn(e);}catch(err){showAlert(err.message||'操作未完成',true);}
      finally{if(btn)btn.disabled=false;}
    };


    // Keep the original messages, draft and send button in one place. Only the
    // contextual material changes when the selected job moves to the next phase.
    let groupSheet=null;
    function groupUpdates(s){
      const rows=s?.groups||[],room=s?.proposal_room||{};
      const ready=rows.length&&s.execution_policy==='outcome-v1';
      groupBook.hidden=!ready;
      if(groupSheet&&groupSheet.job!==s?.id){groupSheet.dialog.close();groupSheet=null;}
      if(!ready)return;
      if(groupSheet?.dialog.open)groupSheet.paint(s);
      const signature=JSON.stringify([s.id,rows,room.drafts?.length,room.evaluations?.length,s.deliberations]);
      if(groupBook.dataset.key===signature)return;
      groupBook.dataset.key=signature;
      const list=box('ow-list');
      for(const g of rows){
        const entry=button('',()=>openGroup(g.id),'ow-group');
        const draft=room.drafts?.find(d=>d.id===g.id);
        const comment=room.evaluations?.find(d=>d.draft_id===g.id);
        entry.replaceChildren(txt(g.id,'ow-group-id'),box('ow-grow',title(g.focus||draft?.title||'独立提案'),
          p(comment?'已收到评审':draft?'草稿已提交':g.step||label(g.status),'ow-muted')),icon('next'));
        list.append(entry);
      }
      const total=between(line(icon('chat'),title('小组讨论')),txt((room.drafts?.length||0)+' / '+rows.length+' 份草稿','ow-muted'));
      if(s.run_id)groupBook.replaceChildren(details('小组讨论与决策依据 · '+rows.length+' 组',list));
      else groupBook.replaceChildren(total,list);
    }
    function openGroup(gid){
      const s=api.budget().job;
      if(!s)return;
      const m=modal(gid+' 组 · 方案与对话','ow-wide ow-group-dialog');
      const book=box('ow-group-book'),thread=box('ow-group-thread'),availability=p('','ow-readonly');
      const tool=box('ow-line');
      const draftKey='group.'+s.id+'.'+s.phase+'.'+gid;
      const input=field('向 '+gid+' 组提问','询问方案、例外或取舍的依据…',drafts.get(draftKey)||'',true);
      let requestId=uniqueId();
      input.oninput=()=>{drafts.set(draftKey,input.value);requestId=uniqueId();};
      const error=p('','ow-problem');error.hidden=true;
      const send=button('向小组提问',async()=>{
        const text=input.value.trim();if(!text){input.focus();return;}
        error.hidden=true;send.disabled=true;
        try{
          const reply=await api.askGroup(s.id,{text,group_id:gid,phase:s.phase,request_id:requestId});
          if(input.value.trim()===text){input.value='';drafts.delete(draftKey);requestId=uniqueId();}
          if(m.dialog.open){paint(reply);input.focus();}
        }catch(e){error.hidden=false;error.textContent=e.message+' 可直接重发。';}
        finally{send.disabled=false;}
      },'ow-primary','chat');
      const composer=box('ow-compose',input,between(txt('只提问，不代替产品确认。','ow-muted'),send),error);
      m.body.append(book,tool,caption('与本组的对话'),thread,composer,availability);
      async function loadPrompts(){
        const container=modal(gid+' 组 · 完整提示词与回复','ow-wide');
        try{
          const base={scope:'workflow',owner:s.id,view:'conversation'};
          let found=0;
          container.body.append(p('正在读取各阶段记录…','ow-muted'));
          for(const key of ['race:'+gid,'evaluate:'+gid,'discussion:'+gid,'decisions:'+gid,'discussion:'+gid+':questions']){
            let after=0;
            while(container.dialog.open){
              const r=await fetch('/workspace/node-cli?'+new URLSearchParams({...base,node:key,after}),{cache:'no-store'});
              const data=await r.json();
              if(!r.ok)throw Error(data.message||'找不到对应的节点记录。');
              const category=key.endsWith(':questions')?'组内答疑':({race:'出案',evaluate:'评审',discussion:'讨论',decisions:'归纳'})[key.split(':')[0]];
              for(const item of data.events||[]){
                const label=item.kind==='prompt'?'完整提示词':item.kind==='human'?'人工补充':item.kind==='error'?'错误':'回复';
                container.body.append(details(category+' · '+label+' #'+item.seq,copyButton(item.body),pre(item.body)));
                after=item.seq;found++;
              }
              if(!data.more||!data.events?.length)break;
            }
          }
          container.body.firstChild.textContent=found?'共 '+found+' 条记录，点击展开原文。':'未采集到本组的 CLI 记录。历史项目或未开始的调用可能没有记录。';
        }catch(err){container.body.firstChild.textContent=err.message;}
      }
      if(['codex','codebuddy'].includes(s.execution_backend))tool.append(button('完整提示词与回复',loadPrompts,'ow-soft','file'));
      function paint(current){
        const room=current.proposal_room||{},g=current.groups.find(x=>x.id===gid);
        if(!g||current.phase!==s.phase){m.dialog.close();return;}
        const material=room.materials?.[gid]||{};
        const draft=room.drafts?.find(d=>d.id===gid);
        const assessment=room.evaluations?.filter(d=>d.draft_id===gid)||[];
        const notes=current.deliberations?.filter(d=>d.views[gid])||[];
        const turns=room.turns?.filter(t=>t.group_id===gid)||[];
        composer.hidden=!!current.run_id||['plan','start','develop','delivery'].includes(current.stage)||['completed','cancelled'].includes(current.status);
        availability.hidden=!composer.hidden;
        availability.textContent='这个阶段已交接。后续可以到当前任务提问。';
        const stamp=JSON.stringify([material,draft,assessment,notes,g]);
        if(book.dataset.key!==stamp){
          book.dataset.key=stamp;
          book.replaceChildren(between(title(g.focus||'本组任务'),pill(g.status,g.step||label(g.status))),p(g.prompt||'按原始需求独立提出方案。'));
          for(const idea of material.ideas||[])book.append(box('ow-impact',title(idea.role),p(idea.proposal),idea.risk?p(idea.risk,'ow-muted'):null));
          if(material.challenge)book.append(chapter('组内质疑'),p(material.challenge));
          if(draft){
            book.append(caption('本组草稿 · '+draft.title),p(draft.summary,'ow-text'));
            if(draft.claims?.some(c=>c.text!==draft.summary))book.append(details('具体做法',...draft.claims.map(c=>p(c.text))));
          }
          for(const review of assessment){
            book.append(chapter('独立评审'),review.assessment?p(review.assessment,'ow-text'):details('查看历史评分和理由',pre(review)));
          }
          for(const decision of notes){
            book.append(caption(decision.question),p(decision.views[gid]),decision.choice?p('已采纳　'+decision.choice,'ow-muted'):txt(''));
          }
        }
        if(thread.dataset.key!==JSON.stringify(turns)){
          thread.dataset.key=JSON.stringify(turns);
          thread.replaceChildren();
          if(!turns.length)thread.append(p('还没有向本组提过问题。','ow-muted'));
          for(const turn of turns){
            thread.append(box('ow-bubble own',title('你'),p(turn.text)),
              box('ow-bubble',title(gid+' 组'),p(turn.answer||'正在答复…','ow-text')));
          }
        }
      }
      groupSheet={job:s.id,dialog:m.dialog,paint};
      m.dialog.addEventListener('close',()=>{if(groupSheet?.dialog===m.dialog)groupSheet=null;});
      paint(s);
    }
    function decorate(s,ctx){
      groupUpdates(s);
      const isRun=!!(s?.run_id && s.project_id);
      budget.hidden=isRun||!(s?s.execution_policy==='outcome-v1':['codex','codebuddy'].includes(api.executionBackend?.()));
      questionOnly.hidden=!(isRun&&s.execution_policy==='outcome-v1' && s.stage==='develop');
      questionOnly.disabled=ctx.busy;
      if(!budget.hidden)budget.querySelector('span').textContent=s?.resource_usage?'预算 '+s.resource_usage.calls+' / '+s.resource_usage.max_calls+' 次':'设置预算';
      const index=phaseIndex(s);
      const stamp=JSON.stringify([s?.id,index,s?.status,s?.gate,s?.boundary?.id,s?.run_id,s?.execution?.nodes?.map(n=>n.state),s?.confirmation,s?.failure,s?.activity,ctx.busy]);
      startSteps.hidden=recent.hidden=!!s;
      home.dataset.running=String(isRun);
      home.dataset.native=String(s?.execution_policy==='outcome-v1');
      home.dataset.spec=String(s?.gate==='spec');
      home.dataset.emptyQueue=String(!!s&&!s.execution?.nodes?.length&&!s.summary?.tasks?.length&&!s.groups?.length);
      const spec=s?.gate==='spec' && s?.summary?.version===s?.confirmation?.version && s?.summary?.markdown?s.summary:null;
      if(spec && s.execution_policy==='outcome-v1'){
        const scope=s.id+'.'+s.confirmation.id+'.'+spec.version;
        const messages=home.querySelector('.sw-messages');
        if(specPreview.dataset.key!==scope){
          specPreview.dataset.key=scope;
          const read=button('阅读全文',()=>{
            const m=modal('产品方案 · v'+spec.version,'ow-wide');
            m.body.append(pre(spec.markdown),copyButton(spec.markdown));
          },'ow-soft','file');
          specPreview.replaceChildren(between(line(icon('file'),title('待确认的产品方案'),pill('review','v'+spec.version)),read));
          const choices=spec.decisions||[];
          if(choices.length){
            const list=make('ol');
            for(const dec of choices.slice(0,4)){
              const li=make('li'),text=dec.scope&&dec.scope!==dec.choice?dec.scope+' · '+dec.choice:dec.choice;
              li.append(txt((text||'').length>160?text.slice(0,160)+'…':text));
              if(dec.reason)li.append(details('这样做的原因',p(dec.reason)));
              list.append(li);
            }
            specPreview.append(list);
            if(choices.length>4)specPreview.append(p('还有 '+(choices.length-4)+' 项决策，请查看全文。','ow-muted'));
          }else specPreview.append(p(spec.markdown.slice(0,300)+'…'));
          specPreview.append(p('可以直接在对话里提出修改。确认后，主理人将按这版需求编排任务。','ow-muted'));
        }
        if(messages && !messages.contains(specPreview)){
          const nearEnd=messages.scrollHeight-messages.scrollTop-messages.clientHeight<100;
          messages.append(specPreview);if(nearEnd)messages.scrollTop=messages.scrollHeight;
        }
      }else specPreview.remove();
      home.dataset.waiting=String(s?.gate==='boundary');
      home.dataset.groups=String(!!s?.groups?.length && !isRun && !s?.summary?.tasks?.length);
      if(!s){
        const items=ctx.history?.slice(0,4)||[];
        const sig=JSON.stringify(items);
        if(recent.dataset.key!==sig){
          recent.dataset.key=sig;recent.replaceChildren();
          if(items.length){
            recent.append(caption('最近对话'));
            for(const item of items){
              const b=button(item.title || item.markdown?.split('\n')[0] || '项目对话',()=>ctx.select(item.id),'ow-recent-button','chat');
              b.append(pill(item.status,({gate:'待确认',running:'进行中',failed:'待处理'})[item.status]));
              recent.append(b);
            }
          }
        }
        recent.hidden=!items.length;
      }
      if(track.dataset.key===stamp)return;
      track.dataset.key=stamp;track.hidden=!s;
      track.replaceChildren();
      if(s)steps.forEach(([key,name],i)=>{
        const entry=button(name,()=>api.openNodeActivity(key),'ow-step');
        entry.dataset.phase=i<index?'past':i===index?'now':'later';
        entry.prepend(i<index?icon('check'):txt(i+1,'ow-n'));
        entry.disabled=!['codex','codebuddy'].includes(s.execution_backend) || i>index;
        if(!entry.disabled)entry.title='查看'+name+'的提示词、回复与日志';
        track.append(entry);
      });
      hero.hidden=!isRun;hero.replaceChildren();
      if(isRun){
        const finished=s.status==='completed' && s.delivery?.release_id;
        const headline=finished?'交付已就绪':s.status==='failed'?'需要跟进':s.status==='paused'?'运行已暂停':'查看本轮工作';
        hero.append(between(line(icon(finished?'fork':'pulse'),title(headline)),txt(s.run_id,'ow-id')),
          p(finished?'查看本轮改动、实测结果及下载文件。':s.failure?.title?'已保留任务和改动。可打开节点检查，也可以接管处理。':s.activity || '打开编排，查看每个节点正在做什么。'),
          line(button(finished?'查看交付':'查看编排',()=>api.openRun(finished?'versions':'graph'),'ow-primary',finished?'down':'graph'),
            button(finished?'查看编排':'产物',()=>api.openRun(finished?'graph':'files'),'ow-soft',finished?'graph':'folder')));
      }
      notice.replaceChildren();notice.hidden=true;
      if(s?.gate==='boundary' && s.boundary){
        const q=s.boundary;
        notice.hidden=false;
        notice.append(between(line(icon('chat'),txt('小组反问','ow-kicker')),txt((q.groups||[]).join('、')+' 组','ow-muted')),
            title(q.question),q.recommendation?p('建议做法　'+q.recommendation):p('请说明你希望用户看到的结果。'));
        const actions=box('ow-line');
        for(const option of q.options||[]){
          actions.append(button(option,()=>{
            input.value=option;input.dispatchEvent(new Event('input',{bubbles:true}));input.focus();
          },'ow-choice'));
        }
        if(actions.children.length)notice.append(actions);
        notice.append(p('可在下方直接回答。答复只用于修订方案。','ow-muted'));
      }
    }
    function settings(advanced){
      const previous=advanced.parentElement,anchor=advanced.nextSibling;
      const m=modal('流程设置','ow-settings');
      m.body.append(advanced);advanced.open=true;
      m.dialog.addEventListener('close',()=>{
        advanced.open=false;
        if(previous)previous.insertBefore(advanced,anchor?.parentElement===previous?anchor:null);
      });
    }
    function paintHeader(){
      const complete=info.nodes.filter(n=>n.state==='done').length;
      const heldCount=info.nodes.filter(n=>n.hold).length;
      const running=info.nodes.filter(n=>n.state==='running').length;
      const problem=info.nodes.filter(n=>!n.hold&&n.state==='failed').length;
      const back=button('主理人',api.goHome,'ow-soft ow-back','back');
      const heading=box('ow-heading',title(job.title||job.markdown?.split('\n')[0]?.replace(/^#+\s*/,'')||'项目运行'),
        txt((selected!==job.run_id?'历史运行 · ':'')+'编排 v'+info.plan_ref.version+'  /  '+(info.outcome?.provider||job.execution_backend||'工作台'),'ow-muted'));
      const choose=selectRow('切换运行',info.runs.map(r=>[r.id,r.id+' · '+(r.id===job.run_id && info.job_status==='failed'?'待处理':r.id===job.run_id && info.job_status==='paused'?'已暂停':label(r.state))]),selected,r=>api.openRun(tab,null,r));
      const buttons=line(choose);
      if(info.active){
        const isPaused=['failed','paused'].includes(info.job_status);
        const control=button(isPaused?'继续运行':'暂停',safe(()=>api.control(isPaused?'continue':'pause')),isPaused?'ow-primary':'ow-soft');
        control.disabled=info.job_status==='pausing';
        buttons.append(control);
      }
      buttons.append(button('环境与预算',resourceDialog,'ow-soft','config'));
      top.replaceChildren(line(back,heading),buttons);
      const progress=make('progress','ow-progress');
      progress.value=complete;progress.max=info.nodes.length||1;progress.setAttribute('aria-label','节点完成进度');
      const flow=line(progress,txt(complete+' / '+info.nodes.length+' 已完成','ow-strong'));
      const status=line();
      if(running)status.append(pill('running',running+' 个执行中'));
      if(heldCount)status.append(pill('held',heldCount+' 个人工接管'));
      if(problem)status.append(pill('failed',problem+' 个待处理'));
      const checksDone=info.nodes.reduce((n,x)=>n+x.passed,0);
      const total=info.nodes.reduce((n,x)=>n+x.checks,0);
      if(total)status.append(txt('最近实测　'+checksDone+' / '+total+' 通过','ow-muted'));
      if(info.outcome)status.append(txt('调用　'+info.outcome.calls+' / '+info.outcome.max_calls,'ow-muted'));
      stats.replaceChildren(flow,status);
      const menu=line();
      Object.entries(headers).forEach(([id,name])=>{
        const b=button(name,()=>navigate(id),'ow-tab',({activity:'clock',files:'folder',versions:'fork',graph:'graph'})[id]);
        b.setAttribute('aria-pressed',String(id===tab));menu.append(b);
      });
      const right=button(info.state==='active'?'刷新进度':'刷新',()=>reload(true),'ow-link','retry');
      row.replaceChildren(menu,right);
    }
    function navigate(next){
      tab=next;expanded=false;smallDetail=false;cache.stage='';focusFiles='';
      if(tab==='files')panelTab='files';
      else if(tab==='graph')panelTab='overview';
      urlState();render();if(tab==='graph'||tab==='files')reload(true);
    }
    function selectNode(id,view='overview',full=false,aid=null){
      if(!info?.nodes.some(n=>n.id===id))return;
      if(task!==id || attempt!==aid){
        journal=[];node=null;channel='note';cache.panel='';focusFiles='';
        if(task!==id)cache.stage='';
      }
      task=id;attempt=aid;panelTab=view;expanded=full;smallDetail=true;
      if(tab==='activity'||tab==='versions')tab='graph';
      urlState();
      render();reload(true);
    }
    function shortcut(n){
      return button(n.id+' · '+n.title,()=>selectNode(n.id),'ow-link ow-ref','next');
    }
    function taskRows(nodes){
      const list=box('ow-rows');
      for(const n of nodes) {
        const item=button('',()=>selectNode(n.id),'ow-task-row');
        item.dataset.task=n.id;
        item.setAttribute('aria-pressed',String(task===n.id));
        item.replaceChildren(txt(n.id,'ow-id'),box('ow-grow',title(n.title),p(describe(n),'ow-muted')),badge(n));
        list.append(item);
      }
      return list;
    }
    function graph(){
      const toolbar=box('ow-graph-tools');
      const filter=selectRow('筛选节点',[['all','所有节点'],['running','执行中'],['failed','待处理'],['done','已完成'],['held','接管中']],graphFilter,f=>{graphFilter=f;draw();});
      const searchBox=field('查找节点','搜索名称或编号',search);
      searchBox.type='search';searchBox.oninput=()=>{search=searchBox.value;draw();};
      const graphMode=button(dense?'依赖图':'列表',()=>{dense=!dense;cache.stage='';render();},'ow-icon-btn',dense?'graph':'path');
      const zoom=box('ow-zoom');
      const zoomTo=(amount,automatic=false)=>{
        autoScale=automatic;scale=Math.max(.55,Math.min(1.5,Math.round(amount*100)/100));
        canvas.style.zoom=String(scale);scaleLabel.textContent=Math.round(scale*100)+'%';
      };
      const fit=()=>{
        if(!viewport.clientWidth||!viewport.clientHeight)return;
        const rows=[...canvas.querySelectorAll('.ow-band')];
        if(!rows.length)return;
        const style=getComputedStyle(canvas);
        const height=rows.reduce((sum,r)=>sum+r.offsetHeight,0)+parseFloat(style.rowGap)*(rows.length-1)
          +parseFloat(style.paddingTop)+parseFloat(style.paddingBottom);
        const width=Math.max(...rows.map(r=>{
          const layer=r.querySelector('.ow-layer'),cards=[...layer.children];
          return cards.reduce((sum,c)=>sum+c.offsetWidth,0)+parseFloat(getComputedStyle(layer).columnGap)*(cards.length-1);
        }))+parseFloat(style.paddingLeft)+parseFloat(style.paddingRight);
        const ratio=Math.min(1,viewport.clientHeight/height,viewport.clientWidth/width);
        zoomTo(Math.max(.80,Math.floor(100*ratio)/100),true);
      };
      const scaleLabel=button(Math.round(scale*100)+'%',fit,'ow-link');
      scaleLabel.title='自动适应画布';
      const less=button('−',()=>zoomTo(scale-.1),'ow-link'),more=button('＋',()=>zoomTo(scale+.1),'ow-link');
      less.setAttribute('aria-label','缩小画布');more.setAttribute('aria-label','放大画布');
      zoom.append(less,scaleLabel,more);
      zoom.hidden=dense;
      toolbar.append(box('ow-search',icon('search'),searchBox),filter,graphMode,zoom);
      const viewport=box('ow-viewport'),canvas=box('ow-graph');
      viewport.setAttribute('aria-label','任务依赖图');viewport.tabIndex=0;viewport.append(canvas);
      canvas.style.zoom=String(scale);
      const footer=box('ow-legend',txt('按依赖分层 · 同层可并行'),txt('点开节点查看任务与对话'));
      stage.replaceChildren(toolbar,viewport,footer);
      function draw(){
        const matches=n=>(!search || (n.title+' '+n.id).toLowerCase().includes(search.trim().toLowerCase())) &&
          (graphFilter==='all'||graphFilter==='held' && n.hold||n.state===graphFilter);
        const hit=info.nodes.filter(matches);
        graphObserver?.disconnect();
        zoom.hidden=dense||!!search||graphFilter!=='all';
        canvas.style.zoom=zoom.hidden?'1':String(scale);
        if(!hit.length){canvas.replaceChildren(empty('没有匹配的节点','可以更换筛选条件。'));return;}
        if(dense || search || graphFilter!=='all'){
          canvas.replaceChildren(taskRows(hit));canvas.classList.add('ow-list-graph');return;
        }
        canvas.classList.remove('ow-list-graph');canvas.replaceChildren();
        const depths=new Map(),ids=new Set(info.nodes.map(n=>n.id)),layers=[];
        let remaining=info.nodes.slice();
        while(remaining.length){
          const next=remaining.filter(n=>n.depends_on.every(d=>!ids.has(d)||depths.has(d)));
          if(!next.length){canvas.replaceChildren(taskRows(info.nodes));return;}
          layers.push(next);
          for(const n of next)depths.set(n.id,layers.length);
          remaining=remaining.filter(n=>!depths.has(n.id));
        }
        const boxes=new Map();
        layers.forEach((layer,index)=>{
          const band=box('ow-layer'),group=box('ow-band');
          const stageText=[...new Set(layer.map(n=>phases[n.phase]||'协作'))].join(' / ');
          group.append(txt(String(index+1).padStart(2,'0')+'　'+stageText,'ow-layer-name'),band);
          for(const n of layer){
            const card=button('',()=>selectNode(n.id),'ow-task');
            card.dataset.state=n.hold?.state||n.state;
            card.dataset.task=n.id;
            card.setAttribute('aria-pressed',String(n.id===task));
            card.setAttribute('aria-label',n.id+' '+n.title+' '+label(n.state));
            card.title=n.title+'\n'+describe(n);
            const tag=n.checks?n.passed+'/'+n.checks+' 实测':n.waiting?n.waiting+' 条待处理':n.count?'第 '+n.count+' 次':'未执行';
            card.replaceChildren(between(txt(n.id,'ow-id'),badge(n)),title(n.title),
              between(txt(roleNames[n.role]||n.role,'ow-muted'),txt(tag,'ow-muted')));
            boxes.set(n.id,card);band.append(card);
          }
          canvas.append(group);
        });
        const ns='http://www.w3.org/2000/svg',wires=document.createElementNS(ns,'svg');
        wires.setAttribute('aria-hidden','true');canvas.prepend(wires);
        const drawEdges=()=>{
          if(!wires.isConnected||!canvas.clientWidth)return;
          wires.setAttribute('viewBox','0 0 '+canvas.clientWidth+' '+canvas.clientHeight);
          wires.replaceChildren();
          const anchor=(card,output)=>{
            const a=card.getBoundingClientRect(),b=canvas.getBoundingClientRect();
            const factor=canvas.clientWidth/b.width;
            return [(a.x-b.x+a.width/2)*factor,((output?a.bottom:a.y)-b.y)*factor];
          };
          for(const n of info.nodes)for(const id of n.depends_on){
            if(!boxes.has(id))continue;
            const [sx,sy]=anchor(boxes.get(id),true),[tx,ty]=anchor(boxes.get(n.id),false);
            const wire=document.createElementNS(ns,'path');
            const mid=sy+(ty-sy)*.43;
            const skip=depths.get(n.id)-depths.get(id)>1;
            wire.setAttribute('d',skip?'M'+sx+' '+sy+' v16 H12 V'+(ty-16)+' H'+tx+' V'+ty:
              'M'+sx+' '+sy+' V'+mid+' H'+tx+' V'+ty);
            wire.setAttribute('class',n.id===task||id===task?'ow-edge hot':'ow-edge');
            wires.append(wire);
            const pointer=document.createElementNS(ns,'path');
            pointer.setAttribute('d','M'+(tx-4)+' '+(ty-6)+' l4 5 4 -5');
            pointer.setAttribute('class',wire.getAttribute('class'));wires.append(pointer);
          }
        };
        if(autoScale)fit();
        graphObserver=new ResizeObserver(entries=>{
          if(autoScale&&entries.some(e=>e.target===viewport))fit();
          drawEdges();
        });
        graphObserver.observe(viewport);graphObserver.observe(canvas);
        requestAnimationFrame(drawEdges);
      }
      draw();
    }
    let graphObserver=null;


    const panelLabels={overview:'详情',chat:'对话',files:'文件',checks:'实测',adjust:'协作'};
    const actionNames={steward_chat:'主理人对话',merge:'合并冲突',implement:'开发任务',repair:'修复与复验',review:'审查结果',question:'你的问题',diagnose:'分析失败',fix:'修复任务',correction:'纠正回复'};
    const talkName=n=>roleNames[n.role]||n.role||'节点 Agent';
    const prettySize=n=>n<1024?n+' B':n<1024*1024?Math.ceil(n/1024)+' KB':(n/1024/1024).toFixed(2)+' MB';
    const switchPanel=(key,full=expanded)=>{
      panelTab=key;expanded=full;cache.panel='';urlState();render();
    };
    const showFile=(path,record)=>preview(path,{...where(),attempt:record?.attempt || node?.attempt?.id,seq:record?.seq});
    function pendingActions(){
      const log=box('ow-stack');
      for(const act of node.actions.slice().reverse()){
        const item=box('ow-record',between(line(txt(intentNames[act.intent]||act.intent,'ow-strong'),pill(act.state)),
          txt(clock(act.created),'ow-time')),p(act.payload.text || act.actor));
        item.append(txt([act.actor,act.attempt,short(act.request_id)].filter(Boolean).join(' · '),'ow-muted'));
        log.append(item);
      }
      return log;
    }
    function impactLine(){
      const {affected=[],retained=[],busy=[]}=node.impact;
      return box('ow-impact',title('影响范围'),p('需要复验　'+(affected.join('、')||'当前节点')),
        retained.length?p('保持原结果　'+retained.join('、')):null,busy.length?p('正在执行　'+busy.join('、'),'ow-warn'):null);
    }
    function takeControl(){
      const hold=node.hold;
      const actions=line();
      if(!canEdit())return actions;
      if(held()){
        actions.append(button('文件',()=>switchPanel('files'),'ow-soft','pen'),
          button('终端',terminal,'ow-soft','cpu'),button('交还并复验',handBack,'ow-primary','check'));
      }else if(!hold || hold.state==='held'){
        actions.append(button(hold?'移交到本窗口':'接管节点',safe(async()=>{
          if(!hold && chosen().state==='done' && !confirm('接管已完成的节点后，将重新检查 '+node.impact.affected.join('、')+'。确定继续？'))return;
          if(hold && !confirm('此操作将让另一个窗口失去接管权。确定由当前窗口接管？'))return;
          await runAction('takeover',{replace:hold?.request_id});
        }),'ow-soft','pen'));
      }else{
        actions.append(pill('requested',hold.stop_pending?'正在停止本次调用':'等待当前调用停稳'));
        if(hold.mine && hold.stop_token)actions.append(button('停止本次调用',safe(async()=>{
          if(!confirm('只停止当前节点的这一次 CLI 调用。保留已写入的文件，确认停稳后再编辑或交还。'))return;
          await runAction('interrupt',{hold_id:hold.request_id,call_token:hold.stop_token},{quiet:true});
          showAlert('正在等待当前调用结束，已保留接管申请。');alert.dataset.holdTask=task;
        }),'ow-soft ow-stop','pause'));
      }
      return actions;
    }
    function dialogAction(m,fn){
      const key=scoped(),aid=chosen()?.attempt,version=info.plan_ref.version;
      const err=p('','ow-problem');err.hidden=true;m.body.append(err);
      return async e=>{
        const b=e.currentTarget;if(b.disabled)return;b.disabled=true;err.hidden=true;
        try{
          if(!active||key!==scoped()||aid!==chosen()?.attempt||version!==info?.plan_ref.version)
            throw new Error('当前运行、编排或尝试已更新。请关闭窗口，核对后再操作。');
          await fn(e);
        }catch(error){err.textContent=error.message||'请检查后再试';err.hidden=false;err.scrollIntoView({block:'nearest'});}
        finally{b.disabled=false;}
      };
    }
    function handBack(){
      const m=modal('交还 '+task+' 并复验');
      const note=field('交接说明','例如：已更正返回值，重点复查空数据的处理。','',true);
      const ok=button('交还并复验',dialogAction(m,async()=>{
        await runAction('return',{text:note.value.trim()||'请读取工作区实际改动并复验。'});
        m.dialog.close();
      }),'ow-primary','check');
      m.body.append(p('工作区会保留。Agent 将读取当前改动，再执行检查。已暂停的项目需要手动继续。'),impactLine(),caption('交接说明'),note,ok);
      note.focus();
    }
    function overview(){
      const n=chosen(),body=box('ow-scroll ow-stack'),data=node.checkpoint||{};
      const inputs=n.depends_on.map(id=>info.nodes.find(a=>a.id===id)).filter(Boolean);
      const outputs=info.nodes.filter(a=>a.depends_on.includes(n.id));
      const failed=attempt?!data.verified&&data.failure:n.state==='failed';
      const summary=attempt?(failed||data.summary):describe(n);
      if(failed){
        const issue=attempt && attempt!==n.attempt?null:n.issue;
        const problem=box('ow-result ow-attention',caption(issue?.title||'需要跟进'));
        if(!issue?.title && summary)problem.append(p(summary));
        if(issue?.guidance)problem.append(p(issue.guidance));
        if(info.active && !attempt && ['budget','quota'].includes(data.category))problem.append(button('查看环境与预算',resourceDialog,'ow-soft','config'));
        const raw=data.failure||reason(n.error);
        if(raw && (issue?.title || raw!==summary))problem.append(details('查看原始错误',pre(raw)));
        body.append(problem);
      }else if(summary)body.append(box('ow-result',caption(attempt?'当时的进展':'当前进展'),p(summary)));
      body.append(chapter('要做什么'),p(node.spec.completion_condition||n.title,'ow-text'));
      const group=(name,items,otherwise)=>{
        const row=box('ow-chips');
        for(const x of items)row.append(shortcut(x));
        if(!items.length)row.append(txt(otherwise,'ow-muted'));
        return box('ow-block',caption(name),row);
      };
      body.append(group('依赖这些工作',inputs,'可直接开始'),group('后续由谁使用',outputs,'这个节点是流程终点'));
      const results=node.paths||n.paths||[];
      const files=box('ow-block',between(caption('本次改动'),button('查看全部',()=>switchPanel('files'),'ow-link','folder')));
      for(const file of results.slice(0,4))files.append(fileLink(file));
      if(!results.length)files.append(p('还没有文件改动。','ow-muted'));
      if(results.length>4)files.append(txt('另有 '+(results.length-4)+' 个文件','ow-muted'));
      body.append(files);
      if(node.attempt || node.workspace){
        const verify=node.attempt?.validation_checks||data.last_results||[];
        const head=attempt?data.candidate:n.commit;
        body.append(box('ow-facts',fact('当前尝试',node.attempt?.id),fact('提交',head?short(head):'待提交'),
          fact('执行器',node.attempt?.provider||info.outcome?.provider),fact('最近实测',verify.length?verify.filter(x=>x.status==='passed').length+' / '+verify.length+' 通过':'尚无结果')));
        body.append(details('分支、工作区和输入版本',pre({分支:data.ref,目录:node.workspace,提交:head,基线:data.base,上游:data.inputs||node.attempt?.input_versions})));
      }
      if(node.actions.length)body.append(details('操作回执 · '+node.actions.length,pendingActions()));
      return body;
    }
    const copyButton=value=>button('复制',safe(async e=>{
      try{await navigator.clipboard.writeText(value);e.currentTarget?.setAttribute('title','已复制');showAlert('内容已复制');}
      catch{const m=modal('复制文本');const raw=field('文本','',value,true);m.body.append(raw);raw.select();}
    }),'ow-link');
    function transcript(){
      const list=box('ow-chats');
      const records=journal.slice();
      for(const a of node.actions){
        if(attempt && a.attempt!==attempt)continue;
        records.push({kind:'user',attempt:a.attempt,created:a.created,body:a});
      }
      records.sort((a,b)=>a.created-b.created);
      const checkKey=b=>JSON.stringify(b.spec||[b.kind,b.command,b.path]);
      const lastSuccess=new Map();
      for(const row of records)if(row.kind==='check'&&row.body.status==='passed')lastSuccess.set(checkKey(row.body),row.seq);
      let aid;
      for(const r of records){
        const b=r.body||{},text=b.text||'',question=b.action==='question';
        if(aid!==r.attempt && r.attempt){
          aid=r.attempt;list.append(box('ow-divider',txt('执行记录 · '+aid)));
        }
        let bubble;
        const name=b.action==='implement'?({integration:'合并与联调',verification:'按需求验收'}[chosen().phase]||'开发任务'):
          b.action==='diagnosis'?'主理人诊断':actionNames[b.action]||b.action||'任务';
        if(r.kind==='user'){
          bubble=box('ow-bubble own',between(title(b.actor+' · '+(intentNames[b.intent]||'操作')),pill(b.state)),
            p(b.payload.text||'已登记'),txt('回执 '+short(b.request_id),'ow-time'));
        }else if(r.kind==='prompt'){
          const first=b.action==='implement'?(node.spec?.completion_condition||chosen().title):String(text).split('\n')[0];
          const raw=details('查看完整提示词 · '+text.length+' 字符',copyButton(text),pre(text));
          bubble=box('ow-bubble prompt',line(icon('chat'),title((question?'用户':'主理人')+' · '+name)),
            p(b.question||first),raw);
        }else if(r.kind==='consult_request'){
          const target=b.target==='steward'?'主理人':b.target;
          bubble=box('ow-bubble prompt ow-consult',line(icon('chat'),title(b.source+' 向 '+target+' 请教')),
            p(b.question,'ow-text'),details('查看协商提示词',copyButton(b.prompt),pre(b.prompt)));
        }else if(r.kind==='consultation'||r.kind==='peer_reply'){
          const target=b.target==='steward'?'主理人':b.target;
          const other=b.source===task?b.target:b.source;
          const peer=info.nodes.find(n=>n.id===other);
          const goto=peer?button('查看 '+peer.id+' 的对话',()=>selectNode(peer.id,'chat',true),'ow-link','next'):null;
          bubble=box('ow-bubble ow-consult',line(icon('chat'),title(target+' 给 '+b.source+' 的建议')),
            r.kind==='peer_reply'?p('问题　'+b.question,'ow-muted'):null,p(b.answer,'ow-text'),
            txt('查阅 '+b.snapshot_owner+' 的提交 '+short(b.examined)+' · 建议仅供参考','ow-muted'),goto);
        }else if(r.kind==='reply'){
          const obj=pick(text,null);
          const result=obj?.summary || obj?.reason || obj?.answer || obj?.reply || obj?.instruction ||
            (obj?.consult?'先向同伴核实，再决定怎样处理。':text==='OK'?'审查通过':typeof text==='string'?text:'已返回处理方案');
          const large=result?.length>600;
          bubble=box('ow-bubble',title((b.role==='steward'?'项目主理人':talkName(chosen()))+' · '+name),
            p(large?result.slice(0,520)+'…':result,'ow-text'),
            obj||result!==text?details('原始回复',copyButton(text),pre(text)):null);
        }else if(r.kind==='manual'){
          if(b.action==='question'&&!b.error)continue;
          bubble=box('ow-bubble own',title('人工操作 · '+(intentNames[b.action]||b.action)),
            p(b.file||b.command?.join(' ')||b.error),details('操作结果',pre(b)));
        }else if(r.kind==='check'){
          const resolved=b.status!=='passed'&&lastSuccess.get(checkKey(b))>r.seq;
          bubble=box('ow-small-log',pill(b.status),resolved?pill('passed','后续复验通过'):null,txt((checks[b.kind]||b.kind)+' · '+(b.command?.join(' ')||b.path||'')),
            button('详情',()=>switchPanel('checks'),'ow-link'));
        }else if(['diagnosis','conflict','resolution','test_change','verified','change','error','restore','blocked','regression'].includes(r.kind)){
          const titleText={diagnosis:'诊断与下一步',conflict:'合并冲突',resolution:'保留人工解决结果',test_change:'调整测试的依据与替代验证',
            verified:'复验完成',change:'提交改动',error:'遇到问题',restore:'恢复候选文件',blocked:'本次尝试受阻',regression:'继承上版实测'}[r.kind];
          bubble=box('ow-small-log',details(titleText+(b.summary?' · '+b.summary:''),pre(b)));
        }
        if(bubble){
          bubble.querySelectorAll('details').forEach((el,i)=>el.dataset.persist=(r.seq||b.request_id)+'-'+i);
          bubble.append(txt(clock(r.created),'ow-time'));list.append(bubble);
        }
      }
      if(!list.children.length)list.append(empty('暂时没有对话','首次派发后，这里会保留提示词、回复和你的跟进记录。'));
      return list;
    }
    function dialogue(){
      const chat=box('ow-dialogue',transcript());
      if(!canEdit()){
        chat.append(p(attempt?'正在查阅历史尝试。选择最新进展后可继续跟进。':'此运行仅供查阅。可以在版本页选择交付并开始下一轮。','ow-readonly'));
        return chat;
      }
      const n=chosen(),options=[];
      if(!node.hold || node.hold.mine){
        if(n.state!=='done')options.push(['note','追加要求']);
        options.push(['repair','定向修复']);
      }
      if(node.checkpoint?.checkout)options.push(['question','只提问']);
      if(!options.length){chat.append(p('另一个窗口正在接管。','ow-readonly'));return chat;}
      if(!options.some(([id])=>id===channel))channel=options[0][0];
      const key=scoped()+'-'+channel;
      const input=field('给当前 Agent 发消息',channel==='question'?'询问文件、代码或执行情况…':'描述问题和期望的结果…',drafts.get(key)||'',true);
      input.oninput=()=>drafts.set(key,input.value);
      const submit=button(channel==='question'?'发送提问':'交给 Agent',safe(async()=>{
        const value=input.value.trim();if(!value){input.focus();return;}
        const now=channel;
        if(now==='repair' && n.state==='done' && !confirm('将重新检查 '+node.impact.affected.join('、')+'，确认发起修复？'))return;
        if(now==='question')showAlert('正在让 Agent 读取当前工作区副本…');
        const answer=await runAction(now,{text:value},{quiet:now==='question'});
        if(drafts.get(key)?.trim()===value){drafts.delete(key);input.value='';}
        if(key===scoped()+'-'+channel){
          if(now==='question')showAlert(answer.text?'已收到回复':'提问已结束');
          cache.panel='';render();
          const log=panel.querySelector('.ow-chats');if(log)log.scrollTop=log.scrollHeight;
        }
      }),'ow-primary','next');
      input.onkeydown=e=>{if(e.key==='Enter' && !e.isComposing && (e.metaKey||e.ctrlKey)){e.preventDefault();submit.click();}};
      const method=selectRow('消息用途',options,channel,val=>{channel=val;cache.panel='';render();});
      const hint=channel==='question'?'只读答复，使用本轮执行器与预算。':channel==='repair'?'修复并复验 '+node.impact.affected.join('、'):'下一步执行时会读取，保留当前工作。';
      chat.append(box('ow-compose',p(hint,'ow-muted'),input,between(method,submit)));
      return chat;
    }



    function fileLink(path,record){
      const b=button(path,()=>showFile(path,record),'ow-file','file');
      b.title=path;return b;
    }
    function editFile(m,f,creating=false){
      const name=field('相对路径','如 src/app.py',f.name||'');
      name.readOnly=!creating;
      const editor=field('文件内容','在这里输入 UTF-8 文本',f.content||'',true);
      editor.classList.add('ow-editor');editor.spellcheck=false;editor.wrap='off';
      const save=button(creating?'创建文件':'保存改动',dialogAction(m,async()=>{
        const path=name.value.trim();if(!path)throw new Error('请填写项目内的相对路径。');
        const content=f.content?.includes('\r\n')?editor.value.replace(/\r?\n/g,'\r\n'):editor.value;
        await runAction('write',{path,content,expected:f.sha256||''},{quiet:true});
        showAlert(path+' 已保存。交还后将复验。');m.dialog.close();
      }),'ow-primary','check');
      m.body.append(name,editor,between(txt('UTF-8 · 保存前校验当前版本','ow-muted'),save));
      (creating?name:editor).focus();
    }
    function newFile(){
      editFile(modal('在当前工作区新建文件','ow-wide'),{name:focusFiles?focusFiles+'/':''},true);
    }
    async function preview(path,params){
      const m=modal(path,'ow-wide');
      const stamp=scoped();
      m.body.append(p('正在读取文件…'));
      try{
        const f=await get({...params,view:'file',path});
        if(!m.dialog.open)return;
        const action=line();
        const allowed=!params.seq && stamp===scoped() && held() && params.attempt===node?.attempt?.id;
        const toolbar=between(txt((f.exists?prettySize(f.size):'已移除')+(f.sha256?' · '+short(f.sha256):''),'ow-muted'),action);
        m.body.replaceChildren(toolbar);
        if(params.seq)action.append(download(query({...params,view:'download',path}),textPath(path)));
        if(f.image){
          const img=make('img','ow-image');img.src=f.image;img.alt=path;m.body.append(img);
        }else if(f.content!=null){
          if(f.truncated)m.body.append(p('文件较长，只显示开头的内容。','ow-warn'));
          if(f.diff){const d=details('与上游版本对比',pre(f.diff));d.open=!f.exists;m.body.append(d);}
          const raw=pre(f.content);
          if(f.exists)m.body.append(raw);
          action.append(copyButton(f.content));
          if(allowed && f.editable){
            action.append(button(f.exists?'编辑':'恢复为新文件',()=>{
              if(stamp!==scoped()||params.attempt!==node?.attempt?.id||!held()){
                m.body.append(p('接管状态或工作区已更新，请重新打开文件。','ow-problem'));return;
              }
              m.body.replaceChildren();editFile(m,f);
            },'ow-primary','pen'));
          }
        }else m.body.append(empty('二进制或非 UTF-8 文件','可从交付归档或实测附件中查看原文件。'));
        if(allowed && f.exists)action.append(button('删除',dialogAction(m,async()=>{
          if(!confirm('确认从当前工作区移除 '+path+'？原文件会保留在本次尝试的历史记录中。'))return;
          await runAction('delete',{path,expected:f.sha256},{quiet:true});showAlert('已移除 '+path);m.dialog.close();
        }),'ow-danger'));
      }catch(e){m.body.replaceChildren(p(e.message,'ow-problem'));}
    }
    function parseCommand(value){
      const raw=value.trim();
      if(raw.startsWith('['))return JSON.parse(raw);
      const args=[];let chunk='',quote='',inArg=false;
      for(let i=0;i<raw.length;i++){
        const x=raw[i];
        if(quote){
          if(x===quote)quote='';
          else if(x==='\\' && raw[i+1]===quote)chunk+=raw[++i];
          else chunk+=x;
        }else if(x==='"'||x==="'"){quote=x;inArg=true;}
        else if(/\s/.test(x)){if(inArg){args.push(chunk);chunk='';inArg=false;}}
        else{chunk+=x;inArg=true;}
      }
      if(quote)throw new Error('命令的引号没有闭合。');
      if(inArg)args.push(chunk);
      if(!args.length)throw new Error('请输入命令。');
      return args;
    }
    function terminal(){
      if(!held() || !node.checkpoint?.checkout){showAlert('需要先有独立工作区并接管。',true);return;}
      const m=modal('执行项目命令 · '+task,'ow-wide');
      const output=box('ow-stack'),input=field('项目命令','例如 python -m unittest，也可粘贴 JSON 参数数组。','',true);
      const run=button('执行',dialogAction(m,async e=>{
        const argv=parseCommand(input.value);
        const log=box('ow-record',pre(argv.join(' ')),p('执行中…','ow-muted'));output.prepend(log);
        try{
          const res=await runAction('command',{argv},{quiet:true});
          log.replaceChildren(checkRecord(res));
        }catch(err){log.replaceChildren(pre(argv),p(err.message,'ow-problem'));}
      }),'ow-primary','next');
      input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&(e.metaKey||e.ctrlKey)){e.preventDefault();run.click();}};
      m.body.append(p('命令在这个工作区中直接执行，无交互式输入。使用本机账户权限，仅运行可信项目命令。','ow-warn'),
        details('当前工作区路径',p(node.workspace,'ow-mono')),input,between(txt('Ctrl + Enter 执行 · 命令结果会记入实测记录','ow-muted'),run),output);
      input.focus();
    }
    function filePanel(){
      const container=box('ow-scroll ow-stack');
      if(!node.workspace){
        container.append(empty('当前还没有工作区','运行开始后会自动显示分支文件，已交付的源码可以从版本页下载。'));
        return container;
      }
      const paths=node.paths||[];
      const head=between(caption('本次改动 · '+paths.length),held()?button('新建文件',newFile,'ow-link','plus'):null);
      const changes=box('ow-list');
      paths.forEach(path=>changes.append(fileLink(path)));
      container.append(head,paths.length?changes:p('本次还没有检测到改动。','ow-muted'));
      const tree=box('ow-list');
      const draw=async path=>{
        focusFiles=path;
        const up=button(path?'上一级':'刷新目录',()=>draw(path?path.split('/').slice(0,-1).join('/') :''),'ow-link',path?'back':'retry');
        tree.replaceChildren(between(caption('工作区 / '+path),up),p('正在读取…','ow-muted'));
        try{
          const result=await get({...where(),attempt:node?.attempt?.id,view:'tree',path});
          if(!tree.isConnected || path!==focusFiles)return;
          tree.lastChild.remove();
          for(const entry of result.entries){
            const link=button(textPath(entry.path),()=>entry.directory?draw(entry.path):showFile(entry.path),'ow-file',entry.directory?'folder':'file');
            if(!entry.directory)link.append(txt(prettySize(entry.size),'ow-time'));
            tree.append(link);
          }
          if(!result.entries.length)tree.append(p('空目录','ow-muted'));
        }catch(err){tree.lastChild.replaceWith(p(err.message,'ow-problem'));}
      };
      container.append(tree);draw(focusFiles);return container;
    }
    function checkRecord(check,record){
      const label=check.action==='command'?'人工命令':checks[check.kind]||check.kind||'检查';
      const cmd=Array.isArray(check.command)?check.command.join(' '):check.command||check.path||'';
      const item=box('ow-record',between(line(pill(check.status||'failed'),title(label)),
        txt(record?.attempt||short(check.commit_sha),'ow-muted')));
      if(cmd)item.append(pre(cmd));
      const meta=[check.exit_code!=null?'退出码 '+check.exit_code:'',short(check.commit_sha),clock(check.finished||record?.created)].filter(Boolean);
      if(meta.length)item.append(txt(meta.join(' · '),'ow-muted'));
      if(check.detail || check.error){
        const d=details('查看实际输出',pre(check.detail||check.error));d.open=check.status==='failed';item.append(d);
      }
      if(record)for(const f of check.files||[])item.append(fileLink(f.name,record));
      item.append(details('执行环境与原始记录',pre(check)));
      return item;
    }
    function checkPanel(){
      const body=box('ow-scroll ow-stack');
      const items=journal.filter(r=>r.kind==='check'||(r.kind==='manual'&&r.body.action==='command')).reverse();
      if(items.length){
        body.append(p('按时间倒序，保留失败和修复前的实测记录。','ow-muted'));
        for(const r of items)body.append(checkRecord(r.body,r));
      }else if(node.attempt?.validation_checks?.length){
        for(const c of node.attempt.validation_checks)body.append(checkRecord(c));
      }else body.append(empty('还没有实测记录','执行命令后会显示退出码、实际输出和生成的结果文件。'));
      return body;
    }
    function coordination(){
      const body=box('ow-scroll ow-stack',impactLine());
      if(canEdit()&&(!node.hold || node.hold.mine)){
        const choices=[['amend','补充内部约定'],['repair','派发临时修复'],['role','重新分配角色']];
        if(chosen().phase==='development')choices.push(['depends','调整上游依赖']);
        const key=scoped()+'-coordination',state=drafts.get(key)||{};
        const edits=box('ow-stack');
        const kind=selectRow('协作方式',choices,state.kind||'amend',v=>{draw(v);save();});
        const note=field('调整依据','说明问题、新约定或期望修复的结果。',state.note||'',true);
        const name=field('临时任务名称','描述这个修复任务',state.name||'');
        const role=field('接手角色','例如主理人、数据迁移工程师',state.role||'');
        const upstream=state.version===info.plan_ref.version && state.deps?state.deps:chosen().depends_on;
        if(state.version && state.version!==info.plan_ref.version)
          body.append(p('编排已更新。文字草稿仍在，请按当前依赖核对调整。','ow-warn'));
        const tick=box('ow-stack');
        for(const n of info.nodes.filter(x=>x.id!==task&&x.phase==='development')){
          const c=make('input');c.value=n.id;c.type='checkbox';c.checked=upstream.includes(n.id);c.onchange=save;
          const l=make('label','ow-line');l.append(c,txt(n.id+' · '+n.title));tick.append(l);
        }
        function draw(v){edits.replaceChildren();if(v==='repair')edits.append(name);if(v==='depends')edits.append(tick);if(v==='role')edits.append(role);}
        function save(){
          drafts.set(key,{version:info.plan_ref.version,kind:kind.value,note:note.value,role:role.value,name:name.value,
            deps:[...tick.querySelectorAll(':checked')].map(c=>c.value)});
        }
        for(const input of [note,name,role])input.oninput=save;
        draw(kind.value);
        const ok=button('应用调整',safe(async()=>{
          if(!note.value.trim()){note.focus();return;}
          const extra={text:note.value.trim()};
          if(kind.value==='role'){if(!role.value.trim()){role.focus();return;}extra.role=role.value.trim();}
          if(kind.value==='repair'){
            if(!name.value.trim()){name.focus();return;}
            extra.repair=name.value.trim();
          }else if(kind.value==='depends')extra.depends_on=[...tick.querySelectorAll(':checked')].map(c=>c.value);
          const sent=drafts.get(key);
          const res=await runAction('amend',extra);
          if(sent===drafts.get(key)){
            drafts.delete(key);
            note.value='';name.value='';role.value='';
            if(key===scoped()+'-coordination')cache.panel='';
          }
          if(res.impact?.new_task)showAlert('已插入临时修复任务 '+res.impact.new_task);
        }),'ow-primary','check');
        body.append(caption('调整本轮工作'),kind,edits,note,p('只调整执行方法，已确认的用户需求仍然有效。','ow-muted'),ok);
      }
      body.append(caption('操作回执'));
      if(node.actions.length)body.append(pendingActions());
      else body.append(p('当前没有人工操作。','ow-muted'));
      return body;
    }



    function paintPanel(){
      const n=chosen();
      if(!n||!node){panel.replaceChildren(empty(n?'正在读取节点…':'请选择节点'));return;}
      const tabs=box('ow-panel-tabs');
      for(const [key,t] of Object.entries(panelLabels)){
        const b=button(t,()=>switchPanel(key),'ow-tab');
        b.setAttribute('aria-pressed',String(panelTab===key));tabs.append(b);
      }
      const attempts=[['','最新进展'],...node.task.attempts.slice().reverse().map(a=>[a.id,'第 '+a.number+' 次 · '+label(a.state)])];
      const select=selectRow('选择尝试',attempts,attempt||'',v=>selectNode(task,panelTab,expanded,v||null));
      const header=box('ow-panel-head',
        between(line(txt(scopeName(n),'ow-kicker'),badge(n)),line(select,button(expanded?'返回画布':'展开',()=>switchPanel(panelTab,!expanded),'ow-link',expanded?'back':'expand'))),
        between(title(n.title),txt(talkName(n),'ow-muted')));
      const listBack=button(tab==='files'?'返回产物':'返回画布',()=>{expanded=false;smallDetail=false;cache.panel='';urlState();render();},'ow-link ow-small-back','back');
      header.prepend(listBack);
      const entry=panelTab==='chat'?null:button('进入对话',()=>switchPanel('chat',true),'ow-primary','chat');
      const actions=takeControl();
      if(entry)actions.prepend(entry);
      if(['codex','codebuddy'].includes(job.execution_backend) && selected===job.run_id){
        actions.append(button('实时日志',()=>api.openNodeActivity(task,true,selected,info.nodes),'ow-link','pulse'));
      }
      if(actions.children.length)header.append(actions);
      if(node.hold)header.append(p(node.hold.mine?'本窗口正在跟进。'+(held()?'完成后请交还复验。':'当前调用正在停稳。'):'已由其他窗口接管。','ow-warn'));
      panel.replaceChildren(header,tabs,({overview,chat:dialogue,files:filePanel,checks:checkPanel,adjust:coordination})[panelTab]());
    }
    function artifacts(){
      const list=box('ow-scroll ow-stack');
      const total=new Set(info.nodes.flatMap(n=>n.paths||[])).size;
      list.append(chapter('各分支的产物',total+' 个变更路径 · 工作区会随执行更新，最终文件见交付版本。'));
      for(const n of info.nodes){
        const b=button('',()=>selectNode(n.id,'files'),'ow-product');
        b.dataset.task=n.id;
        b.setAttribute('aria-pressed',String(task===n.id));
        b.replaceChildren(between(line(txt(n.id,'ow-id'),title(n.title)),badge(n)),
          p([n.paths?.length||0,'个文件',n.commit?'· '+short(n.commit):''].join(' '),'ow-muted'));
        const chips=box('ow-chips');
        for(const name of (n.paths||[]).slice(0,5))chips.append(txt(name,'ow-file-tag'));
        if(n.paths?.length>5)chips.append(txt('另有 '+(n.paths.length-5)+' 个','ow-muted'));
        b.append(chips);list.append(b);
      }
      stage.replaceChildren(list);
    }
    const eventText={
      'run.started':'本轮开始','run.completed':'本轮完成','task.dispatched':'分配任务','task.failed':'任务未通过',
      'task.retry':'发起修复','task.retried':'重新派发','task.started':'执行任务','worker.check_finished':'实测结束',
      'worker.progress':'工作进展','worker.repair_scope':'确认改动范围','worker.failed':'执行失败','artifact.approved':'成果已采纳',
      'node.consultation':'节点协商','node.coordination':'主理人已调整分工','node.change':'工作区产生改动','node.diagnosis':'诊断失败原因','node.conflict':'合并遇到冲突','node.restore':'恢复中断前的文件',
      'node.resolution':'人工解决冲突','node.test_change':'调整测试','plan.adjusted':'修改依赖或编排','task.reopened':'重新验证受影响的任务',
      'node.verified':'完成复验','node.manual':'人工操作','node.blocked':'当前节点受阻','artifact.submitted':'提交成果','release.completed':'交付已生成','budget.adjusted':'调整预算','executor.authorized':'授权备用执行器',
      'executor.revoked':'撤回备用授权','executor.switched':'切换执行器','plan.amended':'调整任务编排','run.paused':'暂停派发','run.resumed':'恢复派发'
    };
    let logFilter='all',logAttempt='all',logCategory='all',logSearch='',following=true,shownEvents=100;
    const eventClass=ev=>{
      const bad=['node.blocked','task.failed','worker.failed','node.diagnosis','node.conflict'].includes(ev.type)
        ||['failed','blocked','error'].includes(ev.payload?.status);
      return bad?'problem':ev.type==='worker.check_finished'?'test':
        ev.type.startsWith('operator.')||['node.manual','node.resolution','node.test_change','plan.adjusted'].includes(ev.type)?'action':'work';
    };
    const shortProblem=value=>{
      const lines=String(value||'').trim().split('\n').map(x=>x.trim()).filter(Boolean);
      if(lines[0]?.startsWith('验证文件有变动，请用 test_change'))return '测试已修改，正在核对修改依据和替代验证。'+(lines[0].split('。')[1]||'');
      const issue=lines.findLast(x=>/^\w*(Error|Exception|Failure)\b|^error\b|^错误/.test(x));
      const useful=lines.filter(x=>!/^(\^+|Traceback|File |命令退出码|at |.*se-agent-inspect-)/.test(x));
      return String(issue||useful.at(-1)||lines.at(-1)||'未返回诊断信息').slice(0,280);
    };
    const eventSummary=(ev,n)=>{
      const d=ev.payload||{},version=d.version?' v'+d.version:'';
      switch(ev.type){
        case 'release.completed':return '版本 '+short(d.release_id)+' 已归档，来自提交 '+short(d.commit)+'。';
        case 'run.started':return '已载入确认方案'+(d.plan_ref?.version?'，按编排 v'+d.plan_ref.version+' 开始':'')+'。';
        case 'artifact.approved':return '本次成果'+version+' 已可供下游使用。';
        case 'artifact.submitted':return '已提交候选成果'+version+'，等待核对。';
        case 'task.dispatched':return (roleNames[n?.role]||'Agent')+' 已收到任务，正在准备工作区。';
        case 'node.verified':return (d.summary||'检查通过')+(d.commit?' · 提交 '+short(d.commit):'');
        case 'node.change':return [d.summary,d.files?.length?d.files.length+' 个路径发生变化':null,d.commit?'提交 '+short(d.commit):null].filter(Boolean).join(' · ');
        case 'node.coordination':return (d.new_task?'新增 '+d.new_task+'，':'')+(d.role==='steward'?'主理人接手 ':'交给 ')+d.target+' 继续处理\n'+d.strategy;
        case 'node.consultation':return d.source+' 向 '+(d.target==='steward'?'主理人':d.target)+' 提问　'+d.question+'\n答复　'+d.answer;
        case 'node.conflict':return '文件冲突　'+(d.files||[]).join('、');
        case 'node.diagnosis':return [d.strategy?'处理思路　'+d.strategy:'',shortProblem(d.problem)].filter(Boolean).join(' · ');
        case 'node.resolution':return '已保留人工解决的冲突，将继续联调。'+(d.files||[]).join('、');
        case 'node.manual':return d.action==='interrupt'?'已申请停止这一条调用，保留本次工作。':(intentNames[d.action]||'人工操作')+'　'+(d.file||d.command?.join?.(' ')||d.error||'');
        case 'task.failed':
        case 'node.blocked':
          if(n?.attempt===ev.attempt_id && n.issue?.title)return n.issue.title+'。'+n.issue.guidance;
          return d.reason||d.error?.message?shortProblem(d.reason||d.error.message):'该次尝试未通过，可打开节点查看上下文和后续实测。';
        case 'worker.check_finished':
          return [checks[d.kind]||'实测',d.command?.join?.(' ')||d.path,d.exit_code!=null?'退出码 '+d.exit_code:null].filter(Boolean).join(' · ');
        case 'plan.adjusted':return '更新为编排'+version+(d.new_task?'，新增 '+d.new_task:'')+'。'+(d.reason||'');
        case 'run.paused':return '暂停派发新任务，保留已有分支和工作进展。';
        case 'run.resumed':return '从当前运行继续。';
      }
      return d.message||d.text||d.command?.join?.(' ')||d.paths?.join?.('、')||d.reason||d.summary||d.error?.message||d.problem||d.file||d.files?.join?.('、')||d.release_id||'';
    };
    function historyLog(){
      const list=box('ow-scroll ow-history');
      const count=txt('','ow-muted');
      const reset=()=>{shownEvents=100;list.scrollTop=0;draw();};
      const select=selectRow('按节点筛选',[['all','全部节点'],...info.nodes.map(n=>[n.id,n.id+' · '+n.title])],logFilter,v=>{
        logFilter=v;logAttempt='all';updateAttempts();reset();
      });
      const attempts=selectRow('按尝试筛选',[],logAttempt,v=>{logAttempt=v;reset();});
      function updateAttempts(){
        const ids=[...new Set(events.filter(ev=>ev.task_id===logFilter&&ev.attempt_id).map(ev=>ev.attempt_id))];
        attempts.hidden=logFilter==='all'||!ids.length;
        attempts.replaceChildren(new Option('全部尝试','all'),...ids.map((id,i)=>new Option('第 '+(i+1)+' 次',id)));
        attempts.value=logAttempt;
      }
      updateAttempts();
      const term=field('搜索执行记录','搜索命令、文件或错误',logSearch);
      term.type='search';term.oninput=()=>{logSearch=term.value;reset();};
      const order=button(following?'最新在前':'最早在前',()=>{following=!following;order.querySelector('span').textContent=following?'最新在前':'最早在前';reset();},'ow-soft','clock');
      const facets=line();
      const problemN=events.filter(ev=>eventClass(ev)==='problem').length;
      for(const [id,name] of [['all','全部'],['problem','异常与冲突'],['test','实测'],['action','人工与协作']]){
        const b=button(name,()=>{logCategory=id;reset();},'ow-filter');
        b.dataset.facet=id;
        if(id==='problem'&&problemN)b.title='包括已经解决的历史异常';
        facets.append(b);
      }
      const filters=box('ow-graph-tools ow-log-tools',box('ow-search',icon('search'),term),select,attempts,order);
      stage.replaceChildren(filters,box('ow-line ow-between ow-log-controls',facets,count),list);
      function draw(){
        const needle=logSearch.trim().toLowerCase();
        const visible=events.filter(ev=>{
          if((logFilter!=='all'&&ev.task_id!==logFilter)||(logAttempt!=='all'&&ev.attempt_id!==logAttempt))return false;
          if(logCategory!=='all' && (logCategory==='test'?ev.type!=='worker.check_finished':logCategory!==eventClass(ev)))return false;
          if(!needle)return true;
          const n=info.nodes.find(x=>x.id===ev.task_id);
          return [eventText[ev.type],n?.title,eventSummary(ev,n),JSON.stringify(ev)].some(s=>String(s||'').toLowerCase().includes(needle));
        });
        if(following)visible.reverse();
        facets.querySelectorAll('button').forEach(btn=>btn.setAttribute('aria-pressed',String(btn.dataset.facet===logCategory)));
        count.textContent=visible.length+' 条记录'+(logCategory==='problem'?' · 包含已解决的问题':'');
        list.replaceChildren();
        for(const ev of visible.slice(0,shownEvents)){
          const d=ev.payload||{},kind=ev.type.split('.');
          const titleText=eventText[ev.type] || (kind[0]==='operator'?intentNames[kind[1]]:null) || ev.type;
          const n=info.nodes.find(x=>x.id===ev.task_id);
          const summary=eventSummary(ev,n);
          const toggle=details('原始记录',pre(ev));toggle.dataset.persist='ev-'+ev.seq;
          const check=ev.type==='worker.check_finished';
          const head=line(title(titleText),d.status?pill(d.status):null);
          if(n?.state==='done' && eventClass(ev)==='problem')head.append(pill('passed','该节点后续已通过'));
          if(n)head.append(button(n.id+' · '+n.title,()=>selectNode(n.id,check?'checks':'chat',true,ev.attempt_id),'ow-link'));
          if(ev.attempt_id)head.append(txt('第 '+ev.attempt_id.split('.').at(-1)+' 次','ow-muted'));
          if(ev.type==='release.completed')head.append(button('查看交付',()=>{versionFocus=d.release_id;navigate('versions');},'ow-link','down'));
          const lineItem=box('ow-event',box('ow-event-time',txt(clock(ev.created_at)),txt('#'+ev.seq,'ow-muted')),
            box('ow-event-main',head,summary?p(String(summary).slice(0,320)):null,
              check && d.status!=='passed'?p(shortProblem(d.detail),'ow-problem'):null,toggle));
          lineItem.dataset.key=ev.seq;lineItem.dataset.category=eventClass(ev);list.append(lineItem);
        }
        if(!visible.length)list.append(empty('没有匹配的执行记录','可以更换关键词、节点或事件类型。'));
        else if(visible.length>shownEvents)list.append(button('再显示 '+Math.min(100,visible.length-shownEvents)+' 条',()=>{
          const y=list.scrollTop;
          const open=[...list.querySelectorAll('details[open]')].map(e=>e.dataset.persist);
          shownEvents+=100;draw();list.querySelectorAll('details').forEach(e=>{if(open.includes(e.dataset.persist))e.open=true;});
          list.scrollTop=y;
        },'ow-soft'));
      }
      draw();
    }
    const fileTitles={'requirement.md':'原始需求','specification.md':'产品方案','task.md':'任务安排','workflow.json':'执行流程','source.zip':'项目源码'};
    function newIteration(r){
      const m=modal('从这个版本开始下一轮');
      const goal=field('下一轮目标','说明想新增的能力，或要解决的实际问题。','',true);
      const start=button('开始讨论',dialogAction(m,async()=>{
        if(!goal.value.trim()){goal.focus();return;}
        const next=await runAction('iterate',{release_id:r.release_id,text:goal.value.trim()},{quiet:true,noRefresh:true});
        m.dialog.close();await api.iterate(next);
      }),'ow-primary','next');
      m.body.append(p('将从 '+r.run_id+' 的提交 '+short(r.git_commit)+' 开始，保留已有交付和分支。新方案还会交给你确认。'),goal,start);goal.focus();
    }
    let versionFocus=null;
    function versions(){
      const releases=info.releases;
      if(!releases.length){
        stage.replaceChildren(empty('还没有交付版本','完成集成和最终验收后，会在这里保留源代码、实测产物和版本关系。'),
          button('先看工作区产物',()=>navigate('files'),'ow-soft','folder'));return;
      }
      const r=releases.find(x=>x.release_id===versionFocus)||releases.find(x=>x.run_id===selected)||releases[0];
      const lineage=box('ow-lineage',chapter('版本记录','选择记录查看来源和成果'));
      const seen=new Set();
      function add(item,level=0){
        if(seen.has(item.release_id))return;
        seen.add(item.release_id);
        const entry=button('',()=>{versionFocus=item.release_id;cache.stage='';render();},'ow-version');
        entry.style.setProperty('--depth',Math.min(level,5));
        entry.setAttribute('aria-pressed',String(r===item));
        const parent=releases.find(x=>x.release_id===item.parent_release);
        entry.replaceChildren(icon('fork'),box('ow-grow',title(item.run_id+(item.rebuild_of?' · 重建':'')),
          p(parent?'从 '+parent.run_id+' 继续':item.parent_release?'继承 '+short(item.parent_release):'首个交付','ow-muted'),
          txt(short(item.git_commit||item.release_id),'ow-id')));
        lineage.append(entry);
        releases.filter(x=>x.parent_release===item.release_id).forEach(x=>add(x,level+1));
      }
      for(const item of releases.slice().reverse())if(!releases.some(a=>a.release_id===item.parent_release))add(item);
      for(const item of releases)add(item);
      const body=box('ow-version-detail');
      const ref=r.run_id===selected;
      const go=button('查看本轮编排',()=>api.openRun('graph',null,r.run_id),'ow-soft','graph');
      const buttons=line(go);
      if(r.hashes&&r.git_commit&&ref)buttons.append(button('基于此版迭代',()=>newIteration(r),'ow-primary','plus'));
      if(!ref)buttons.append(button('切到此运行',()=>api.openRun('versions',null,r.run_id),'ow-soft','next'));
      body.append(between(chapter(r.run_id+' · 项目交付','版本 '+r.release_id),buttons));
      const path='/workspace/projects/'+encodeURIComponent(job.project_id)+'/releases/'+encodeURIComponent(r.release_id)+'/files/';
      const downloads=box('ow-downloads'),aux=box('ow-downloads');
      const files=r.release_files||r.files||[];
      const names=[...new Set([...Object.keys(r.products||{}),r.source_archive,...files].filter(v=>v&&files.includes(v)))];
      for(const file of names){
        const product=r.products?.[file];
        const basename=product?.split('/').pop()||file;
        const a=download(path+encodeURIComponent(file),basename);
        const head=product||fileTitles[file]||(file.startsWith('release-')?'交付清单':file);
        a.className='ow-download';
        const hint=product?('验收产物 · '+(basename.includes('.')?basename.split('.').pop().toUpperCase():'文件')):file;
        a.replaceChildren(icon(file===r.source_archive?'folder':'file'),box('ow-grow',title(head),txt(hint,'ow-muted')),icon('down'));
        (product||file===r.source_archive?downloads:aux).append(a);
      }
      if(downloads.children.length)body.append(caption('交付物'),downloads);
      if(aux.children.length)body.append(caption('随附文档与记录'),aux);
      const meta=box('ow-facts',fact('提交',short(r.git_commit)||'未记录'),fact('来源',short(r.baseline)||'初始版本'),
        fact('需求版本',r.spec_ref?.version),fact('编排版本',r.plan_ref?.version));
      body.append(meta);
      if(r.changed_paths)body.append(details('与来源相比 · '+r.changed_paths.length+' 个路径有变动',pre(r.changed_paths.join('\n'))));
      body.append(details('本机目录、分支与校验信息',pre({交付目录:r.release_directory,分支:r.git_branch,提交:r.git_commit,文件摘要:r.hashes})));
      if(ref&&r.hashes&&info.state==='completed'){
        const rebuild=button('重建交付',safe(async()=>{
          if(!confirm('将从已验收的提交和实测记录重新打包，保留原目录。确定重建？'))return;
          const data=await runAction('rebuild',{release_id:r.release_id},{quiet:true});
          versionFocus=data.release_id;showAlert('已重建交付 '+short(data.release_id));
        }),'ow-link','retry');
        body.append(details('重新打包',p('需要恢复文件时，可从原提交和实测记录重建交付，保留原版本。','ow-muted'),rebuild));
      }
      stage.replaceChildren(lineage,body);
    }



    function editBudget(){
      const {job:s,limits}=api.budget();
      const m=modal(s?'本轮总预算':'新需求预算');
      const calls=field('总调用次数','',limits.max_calls),seconds=field('总执行秒数','',limits.max_seconds);
      for(const n of [calls,seconds]){n.type='number';n.min='1';n.step='1';}
      const err=p('','ow-problem');err.hidden=true;
      const save=button(s?'更新预算':'设置预算',async()=>{
        save.disabled=true;
        try{
          if(![calls,seconds].every(n=>n.valueAsNumber>=1 && Number.isInteger(n.valueAsNumber)))throw Error('请填写正整数。');
          const updated={max_calls:calls.valueAsNumber,max_seconds:seconds.valueAsNumber};
          await api.changeBudget(s?.id||null,s?{...updated,phase:s.phase,run_id:s.run_id,previous:limits}:updated);
          m.dialog.close();
        }catch(e){err.textContent=e.message;err.hidden=false;}finally{save.disabled=false;}
      },'ow-primary','check');
      m.body.append(chapter('讨论、编排和开发共用预算','已调用 '+(limits.calls||0)+' 次，累计执行 '+Math.ceil(limits.seconds||0)+' 秒。'),
        box('ow-facts',box('ow-block',caption('总调用次数'),calls),box('ow-block',caption('总执行秒数'),seconds)),
        p('达到上限后会保留进度，停止发起下一次调用。调整预算不会自动启动任务。','ow-muted'),err,save);
    }
    function resourceDialog(){
      const m=modal('执行环境与预算');
      const config=info.outcome||{},env=info.environment;
      const name=config.provider||job.execution_backend||'未记录';
      if(env){
        const cap=box('ow-facts');
        for(const [k,caption] of Object.entries({read:'读取文件',write:'写入文件',terminal:'终端',browser:'浏览器'})){
          cap.append(fact(caption,env[k]?env[k+'_by']||'已验证':'尚未验证'));
        }
        m.body.append(chapter('本轮执行器 · '+name,'记录来自本轮实际自检。'),cap,details('自检记录',pre(env)));
      }else m.body.append(chapter('执行器 · '+name,'本次运行没有保留环境自检记录。'));
      if(info.outcome){
        if(config.stop_reason)m.body.append(p(config.stop_reason,'ow-problem'));
        m.body.append(chapter('总预算','已使用 '+config.calls+' 次调用，累计 '+Math.ceil(config.seconds)+' 秒。'));
        if(info.active){
          const a=field('总调用次数','',config.max_calls),b=field('总执行秒数','',config.max_seconds);
          for(const item of [a,b]){item.type='number';item.min='1';item.step='1';}
          const ok=button('更新总预算',dialogAction(m,async()=>{
            if(![a,b].every(x=>Number.isInteger(x.valueAsNumber)&&x.valueAsNumber>0))throw new Error('请填写正整数。');
            await runAction('budget',{max_calls:a.valueAsNumber,max_seconds:b.valueAsNumber,previous:{max_calls:config.max_calls,max_seconds:config.max_seconds}},{quiet:true});
            m.dialog.close();showAlert('本轮预算已更新。若处于暂停状态，请点击继续运行。');
          }),'ow-soft','check');
          m.body.append(box('ow-facts',box('ow-block',caption('总调用次数'),a),box('ow-block',caption('总执行秒数'),b)),ok);
          const list=[['','停用备用执行器'],['codex','Codex'],['codebuddy','CodeBuddy']].filter(([k])=>k!==name);
          const backup=selectRow('备用执行器',list,info.fallback||'',()=>{});
          const standby=button('设置备用执行器',dialogAction(m,async()=>{
            if(backup.value && !confirm('允许 '+backup.value+' 在本轮读取并修改这个项目，执行能力自检，并在当前执行器额度耗尽后使用其额度？'))return;
            const res=await runAction('fallback',{provider:backup.value,authorized:!!backup.value},{quiet:true});
            showAlert(res.fallback?'已授权本轮备用执行器 '+res.fallback:'已取消本轮备用授权');m.dialog.close();
          }),'ow-soft','config');
          m.body.append(chapter('备用执行器',info.fallback?(info.fallback_ready?'自检已通过，额度耗尽后可切换。':'重启后需重新自检。'):'默认关闭。授权只在当前运行生效。'),line(backup,standby));
        }else m.body.append(p('上限 '+config.max_calls+' 次 · '+config.max_seconds+' 秒。','ow-muted'));
      }
    }

    function preserve(parent,paint,key){
      const scrollers=['.ow-scroll','.ow-viewport','.ow-chats','.ow-version-detail','.ow-lineage'];
      const memory=scrollers.map(selector=>{
        const el=parent.querySelector(selector);
        return el?{selector,x:el.scrollLeft,y:el.scrollTop,end:el.scrollHeight-el.scrollTop-el.clientHeight<36}:null;
      }).filter(Boolean);
      const savedKey=parent.dataset.key,context=key===savedKey;
      const els=[...parent.querySelectorAll('details')];
      const remembered=(e,i)=>e.dataset.persist||('section-'+i);
      const opened=new Set(context?els.flatMap((e,i)=>e.open?[remembered(e,i)]:[]):[]);
      const before=parent.querySelector('.ow-history');
      const baseline=before?.getBoundingClientRect().top;
      const anchor=context && before?.scrollTop>25 && [...before.querySelectorAll('.ow-event')].find(e=>e.getBoundingClientRect().bottom>=baseline);
      const top=anchor?anchor.getBoundingClientRect().top:0;
      const prior=document.activeElement;
      const focus=context&&parent.contains(prior)?prior.getAttribute('aria-label'):null;
      const pos=focus&&prior.selectionStart!=null?[prior.selectionStart,prior.selectionEnd]:null;
      paint();parent.dataset.key=key;
      const after=parent.querySelectorAll('details');
      after.forEach((el,i)=>{if(opened.has(remembered(el,i)))el.open=true;});
      if(focus){
        const next=[...parent.querySelectorAll('[aria-label]')].find(x=>x.getAttribute('aria-label')===focus);
        if(next){next.focus({preventScroll:true});if(pos)next.setSelectionRange(...pos);}
      }
      const log=parent.querySelector('.ow-chats');
      if(log&&!context)log.scrollTop=log.scrollHeight;
      if(context)for(const {selector,x,y,end} of memory){
        const el=parent.querySelector(selector);if(!el)continue;
        el.scrollTop=end && el===log?el.scrollHeight:y;el.scrollLeft=x;
        if(anchor && el.classList.contains('ow-history')){
          const match=[...el.querySelectorAll('.ow-event')].find(e=>e.dataset.key===anchor.dataset.key);
          if(match)el.scrollTop+=match.getBoundingClientRect().top-top;
        }
      }
    }
    function render(){
      if(!active||!info)return;
      if(alert.dataset.holdTask&&!alert.hidden){
        const waiting=info.nodes.find(n=>n.id===alert.dataset.holdTask);
        if(waiting?.hold?.state==='held'&&waiting?.hold?.mine)showAlert(waiting.title+' 已停稳，可以检查文件或执行项目命令。');
      }
      const split=tab==='graph'||tab==='files';
      content.dataset.detail=String(smallDetail||expanded);
      content.dataset.tab=tab;content.dataset.expanded=String(expanded);content.dataset.chosen=String(!!task);
      stage.hidden=split&&expanded;panel.hidden=!split||!task;
      const basic=[selected,info.state,info.plan_ref,info.job_status,info.active,info.runs,info.nodes];
      const signature=JSON.stringify([...basic,tab,info.outcome]);
      if(cache.head!==signature){
        paintHeader();cache.head=signature;
      }
      const sig=JSON.stringify([tab,task,...basic,tab==='versions'?[info.releases,versionFocus]:null,tab==='activity'?events.at(-1)?.seq:null]);
      if(!stage.hidden && sig!==cache.stage){
        graphObserver?.disconnect();
        preserve(stage,({graph,files:artifacts,activity:historyLog,versions})[tab],tab);
        cache.stage=sig;
      }
      const detailKey=scoped()+'.'+panelTab;
      const fingerprint=JSON.stringify([detailKey,chosen(),info.active,info.job_status,info.plan_ref,
        node?.paths,node?.attempt?.id,node?.busy,node?.hold,node?.impact,node?.actions,journal.at(-1)?.seq,expanded]);
      if(!panel.hidden && cache.panel!==fingerprint){
        preserve(panel,paintPanel,detailKey);cache.panel=fingerprint;
      }
    }
    function schedule(ms){
      clearTimeout(nextRefresh);
      if(active && current?.visible && current.mode==='run')nextRefresh=setTimeout(()=>reload(),ms);
    }
    function stopPoll(){
      clearTimeout(nextRefresh);nextRefresh=null;pending?.abort();pending=null;revision++;synchronizing=false;
    }
    async function reload(force=false){
      if(!active||!job?.project_id||!selected)return;
      if(synchronizing&&!force){schedule(500);return;}
      stopPoll();synchronizing=true;
      pending=new AbortController();
      const signal=pending.signal,gen=revision,ref=address(),wasTask=task;
      const unchanged=()=>gen===revision&&active&&task===wasTask;
      try{
        let overview,extra=[];
        let after=events.at(-1)?.seq||0;
        do{
          overview=await get({...ref,after},signal);
          if(!unchanged())return;
          extra.push(...overview.events.items);
          if(!overview.events.has_more||overview.events.next_after<=after||extra.length>=900)break;
          after=overview.events.next_after;
        }while(true);
        if(!unchanged())return;
        info=overview;events.push(...extra);
        if(!chosen()){
          task=(info.nodes.find(n=>n.hold||n.state==='failed')||info.nodes.find(n=>n.state==='running')||info.nodes[0])?.id||null;
          attempt=null;node=null;journal=[];urlState();
        }
        const key=scoped();
        if(task && ['graph','files'].includes(tab)){
          if(!node)render();
          const rows=[];
          let cursor=journal.at(-1)?.seq||0,batch;
          do{
            batch=await get({...where(),view:'task',after:cursor},signal);
            if(gen!==revision||key!==scoped())return;
            rows.push(...batch.journal);
            if(!batch.more||!batch.journal.length||rows.length>=600)break;
            cursor=rows.at(-1).seq;
          }while(true);
          node=batch;journal.push(...rows);
          if(batch.more)cache.immediate=true;
        }
        if(gen!==revision)return;
        render();
        cache.immediate=cache.immediate||info.events.has_more;
      }catch(err){
        if(err.name==='AbortError'||gen!==revision)return;
        if(attempt&&!node){
          showAlert('无法读取所选尝试，已切回最新进展。'+err.message,true);
          attempt=null;urlState();cache.immediate=true;
        }else{
          if(!info)stage.replaceChildren(empty('无法读取这次运行',err.message),line(button('返回主理人',api.goHome,'ow-soft','back'),button('重试',()=>reload(true),'ow-primary','retry')));
          showAlert(err.message,true);
        }
      }finally{
        if(gen===revision){
          pending=null;synchronizing=false;
          const urgent=cache.immediate;cache.immediate=false;
          schedule(urgent?60:document.hidden?12000:info?.active||info?.job_status==='running'?1800:10000);
        }
      }
    }
    const originalRoute=new URLSearchParams(location.search);
    function show(s,opts={}){
      const deep=initial&&originalRoute.has('ow')&&originalRoute.get('discussion')===s.id;
      const nextRun=opts.run||s.run_id;
      if(!active||nextRun!==selected||job?.id!==s.id){
        stopPoll();cache={};info=null;node=null;events=[];journal=[];task=null;attempt=null;versionFocus=null;
        graphFilter=logFilter=logAttempt=logCategory='all';shownEvents=100;logSearch=search=focusFiles='';scale=1;autoScale=true;
        top.replaceChildren(button('主理人',api.goHome,'ow-soft','back'),title('读取运行信息…'));
        stats.replaceChildren();row.replaceChildren();panel.replaceChildren();
        panel.hidden=true;stage.hidden=false;stage.replaceChildren(empty('正在读取编排…'));
        alert.hidden=true;
      }
      active=true;job=s;selected=nextRun;
      tab=Object.hasOwn(headers,opts.tab)?opts.tab:'graph';
      panelTab=deep&&Object.hasOwn(panelLabels,originalRoute.get('panel'))?originalRoute.get('panel'):tab==='files'?'files':'overview';
      const nextTask=opts.task||task;
      if(task!==nextTask||attempt){node=null;journal=[];}
      task=nextTask;attempt=deep?originalRoute.get('attempt'):null;
      if(Object.hasOwn(panelLabels,opts.panel))panelTab=opts.panel;
      expanded=panelTab==='chat';smallDetail=!!opts.task;
      initial=false;current={...current,mode:'run',visible:true};desk.hidden=false;urlState();render();reload(true);
    }
    function update(s,ctx){
      current=ctx;decorate(s,ctx);
      if(!ctx.visible)return;
      if(initial&&s?.run_id&&originalRoute.get('discussion')===s.id&&originalRoute.get('ow')){
        queueMicrotask(()=>{if(initial && current.visible)api.openRun(originalRoute.get('ow'),originalRoute.get('node'),originalRoute.get('rid'));});
      }
      if(active&&job?.id===s?.id&&ctx.mode==='run'){
        job=s;if(!synchronizing&&!nextRefresh)reload();
      }
    }
    function suspend(){stopPoll();nextRefresh=null;graphObserver?.disconnect();}
    function close(){
      suspend();active=false;desk.hidden=true;urlState();
    }
    return {update,show,suspend,close,settings,jobId:()=>job?.id};
  };
})();
