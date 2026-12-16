/* Primary workspace: one conversation, with inspectable execution milestones. */
window.createStewardLink = function ({q,el,action,get,post,open,modelMode,executionBackend,limits,qaPlanReviewEnabled,existingProject,pickerNavigationEpoch,runEvidence,visibleConfirmation,openProject,openTaskThread,openDocument,editSpec,openLocations,openModelSettings,onJobChange,canContinue,notify,startNew,views,dialog}) {
  const small = message => el('p',message,'text-xs text-slate-600 leading-relaxed');
  const strong = message => el('strong',message,'text-sm text-slate-900');
  const line = (...items) => {const node=el('div',null,'flex flex-wrap items-center gap-2'); node.append(...items); return node;};
  const field = (label, initial, multiline=false) => {
    const wrap=el('label',label,'block text-xs text-slate-700 space-y-1');
    const input=el(multiline?'textarea':'input',null,'w-full bg-white border border-slate-300 rounded-md px-3 py-2 text-sm text-slate-900');
    input.value=initial || ''; wrap.append(input); return [wrap,input];
  };
  function viewportProfileHint(job) {
    if (job?.status !== 'failed' || job.stage !== 'plan' ||
        job.failure?.failure_code !== 'PROJECT_PROFILE_UNSUPPORTED' ||
        !/^需求指定 node，/i.test(job.error || '') || typeof job.markdown !== 'string') return '';
    const text = job.markdown;
    // Match the known viewport wording case, not a second product-type classifier.
    if (!/单文件\s*静态(?:网页|页面)/.test(text) || !/file:\/\//i.test(text) ||
        !/桌面(?:浏览器)?\s*(?:和|与|及|、)\s*\d{2,4}\s*px\s*(?:宽的?)?\s*手机(?:浏览器)?\s*(?:都|均)(?:能|可)\s*(?:读|阅读|查看|看清|显示)[^。\n；;]{0,16}(?:完整|结果)/i.test(text)) return '';
    if (!/(?:测试(?:文件)?|单测|\btests?\/[\w.-]+\.m?js\b)[^。\n；;]{0,58}\bnode:test\b|\bnode:test\b[^。\n；;]{0,36}(?:测试|单测)/i.test(text)) return '';

    const testOnly = /(?<![\w.])(?:node(?:\.js)?\s*(?:的\s*)?(?:内置|自带)的?\s*)?node:test(?![\w:-])/gi;
    const rest = text.replace(testOnly, '测试工具');
    if (text === rest || /桌面(?:软件|程序|应用)|命令行工具|终端工具|后端服务|接口服务|微服务|\b(?:desktop app|cli|node(?:\.js)?|npm|express|electron|tkinter|pyqt[56]?|pyside[26]?|react|vue|typescript|java|go|golang|rust|swift|flutter|kotlin|exe)\b|c\+\+|c#|\.net/i.test(rest)) return '';
    return '如果“桌面”只是指浏览器窗口，可在新对话把阅读要求写成“在宽屏和手机宽度的浏览器视口中可读”。原需求不会自动修改。';
  }
  const phases = [
    ['groups','分组'],['race','出案'],['evaluate','评审'],['merge','整合'],['discussion','讨论收敛'],
    ['decisions','定规则'],['confirm','需求规格'],['plan','编排'],['start','开工'],['develop','开发'],['delivery','交付'],
  ];
  const statuses = {running:'运行中',pausing:'正在收尾',paused:'已暂停',gate:'等待你的确认',
                    failed:'执行遇到问题',completed:'已完成',cancelled:'已停止'};
  const gateLabels = {spec:'发布需求规格前',plan:'开始开发前',verification:'集成验收时',delivery:'交付前',discussion:'讨论检查点'};


  let selected=null, busy=false, syncing=false, visible=false, refreshFailed=false, history=[], shown=null;
  const query = new URLSearchParams(location.search);
  const linkedDiscussion=query.get('discussion');
  let picked=linkedDiscussion || '', jobFingerprint='', canReplan=false;
  const defaultGates = ['spec','plan'];
  const initialGates=()=>['codex','codebuddy'].includes(executionBackend?.())?['spec']:[...defaultGates];
  let gatesCustomized=false,runDesk=null;
  const emptyLocations = {directory:'',delivery_directory:'',repository_intent:null};
  const cfg = {engine:'auto',max_calls:160,max_seconds:14400,gates:initialGates(),group_count:0,parallel:0,race_parallel:3,prompts:[],mode:'auto',guidance:'',...emptyLocations};
  const buttons=el('div',null,'sw-project-actions');
  function remember(id){
    picked=id;
    const url=new URL(location.href);
    if(id){url.searchParams.set('discussion',id);url.searchParams.delete('new');}
    else {url.searchParams.delete('discussion');url.searchParams.set('new','1');}
    window.history.replaceState(null,'',url);
  }
  // Do not accidentally send a draft from one project to another. These drafts
  // are intentionally limited to the current browser tab and never sent on switch.
  const messageDrafts = new Map();
  const staleApprovalDrafts = new Map();
  const editorDrafts = new Map();
  let conversationEpoch = 0;
  function switchDraft(nextId) {
    const lastId = selected?.id || '';
    if (nextId === lastId) return;
    conversationEpoch++;
    if(lastId && editFor && editReference && editText.trim()){
      const drafts=editorDrafts.get(lastId) || new Map();
      drafts.set(editReference,{issue:editFor,text:editText,reference:editReference,version:JSON.parse(editReference)[3]});
      editorDrafts.set(lastId,drafts);
    }
    editFor='';editFocus='';editText='';editReference='';
    if((typedQuestion || typedReference) && input.value)scopedAnswerDrafts.set(lastId,{question:typedQuestion,reference:typedReference});
    else scopedAnswerDrafts.delete(lastId);
    if (input.value) messageDrafts.set(lastId,input.value);
    else messageDrafts.delete(lastId);
    input.value = messageDrafts.get(nextId) || '';
    const binding=input.value ? scopedAnswerDrafts.get(nextId) : null;
    typedQuestion=binding?.question || '';
    typedReference=binding?.reference || '';
    scopedAnswerDrafts.delete(nextId);
    messageDrafts.delete(nextId);
    if(returnDraftRef && messageDrafts.has(lastId))scopedReturnDrafts.set(lastId,returnDraftRef);
    else scopedReturnDrafts.delete(lastId);
    returnDraftRef=scopedReturnDrafts.get(nextId) || '';
    scopedReturnDrafts.delete(nextId);
  }
  function resetChat(){
    switchDraft('');
    conversationEpoch++;
    actionFeedback('');
    selection++;selected=null;gatesCustomized=false;cfg.gates=initialGates();Object.assign(cfg,emptyLocations,{engine:'auto',max_calls:160,max_seconds:14400});
    remember('');messageContent('');refreshFailed=false;
    switchView(home ? 'home' : 'board');render();
  }
  const newButton=action('新对话',startNew);
  const historyPicker=el('select',null,'text-xs border border-slate-200 bg-white rounded-md px-2 py-2 max-w-xs');
  historyPicker.setAttribute('aria-label','历史对话');
  historyPicker.onchange=()=> { if(historyPicker.value) select(historyPicker.value); };
  const adopt=action('接管当前项目',()=>send('接管当前项目',null,true));
  const discussButton=action('用当前草案开始讨论',()=>startFromDrafts());
  const mapPanel=el('section',null,'sw-empty-canvas');
  const emptyTitle=el('h2','还没有方案版本');
  const mapHint=small('');
  const waitingMap=el('ol',null,'sw-empty-flow');
  for(const label of ['独立出案','讨论收敛','方案定稿']) waitingMap.append(el('li',label));
  const begin=action('输入项目需求',()=>{if(home)switchView('home');focusSteward();},true);
  const emptyContent=el('div',null,'sw-empty-content');
  emptyContent.append(emptyTitle,mapHint,waitingMap,begin);
  mapPanel.append(emptyContent);
  buttons.append(historyPicker,newButton,action('代码仓库与交付位置',()=>openLocations(selected?.project_id || null)),
    adopt,discussButton);
  const progress=el('section',null,'sw-progress');
  const locationSummary=el('details',null,'sw-location-summary');
  locationSummary.hidden=true;
  const log=el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  const eventView=el('ul',null,'ml-4 mt-2 list-disc space-y-1');
  log.append(el('summary','执行记录','font-semibold cursor-pointer'), eventView);
  const overview=el('div',null,'sw-stages');
  let overviewKey='';
  let activeKey='';
  const activity=el('div',null,'space-y-1');
  activity.setAttribute('role','status');
  const taskList=el('div',null,'text-xs text-slate-600 space-y-1');
  const controls=line();
  const returnCard=el('section',null,'rounded-lg border border-amber-300 bg-amber-50 p-4 space-y-2');
  returnCard.setAttribute('aria-label','任务分解给方案主理人的反馈');
  let displayedReturn='', displayedMessages='';
  let displayedMessageScope = null, displayedMessageKeys = [];
  const counts=el('div',null,'sw-runtime-counts');
  counts.append(taskList);
  const conversation=el('section',null,'sw-conversation');
  const msgs=el('div',null,'sw-messages');
  msgs.style.overflowAnchor='auto';
  conversation.append(msgs);
  const {row:compose, input, button:sendBtn}=views.composer(value=>send(value));
  const alert=el('p',null,'text-sm text-rose-700'); alert.setAttribute('role','alert'); alert.hidden=true;
  const composeArea=el('div',null,'sw-compose');
  input.rows=3;
  compose.classList.add('sw-compose-row');
  composeArea.append(compose,alert);
  conversation.append(composeArea);
  let uncertainCreate = false;
  const uncertainPanel=el('div',null,'rounded-lg border border-amber-300 bg-amber-50 p-2 text-xs');
  uncertainPanel.hidden=true;
  const uncertainStatus=small('提交结果未知，项目可能已经建立。草稿仍在。请先核对历史对话，不要重复发送。');
  uncertainStatus.setAttribute('role','status');
  const recoveredPicker=el('select',null,'max-w-full rounded border bg-white px-2 py-1');
  recoveredPicker.setAttribute('aria-label','核对到的历史对话');
  recoveredPicker.hidden=true;
  const recoveryCreatedAt = new Intl.DateTimeFormat('zh-CN',{
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'
  });
  function recoveryHistoryLabel(item){
    const label=historyLabel(item);
    if(typeof item.created!=='number' || !Number.isFinite(item.created) || item.created<=0)return label;
    const created = new Date(item.created*1000);
    return Number.isFinite(created.getTime()) ? '创建于 '+recoveryCreatedAt.format(created)+' · '+label : label;
  }
  const openRecovered=action('打开选中对话',()=>{
    if(!selected && uncertainCreate && recoveredPicker.value && !openRecovered.disabled)select(recoveredPicker.value);
  });
  openRecovered.hidden=true;
  openRecovered.disabled=true;
  recoveredPicker.onchange=()=>{openRecovered.disabled=!recoveredPicker.value;};
  const recoverCreate=action('核对项目会话',async()=>{
    if(!uncertainCreate || selected || recoverCreate.disabled)return;
    recoverCreate.disabled=true;
    try{
      const read=await loadHistory({quiet:true});
      if(!uncertainCreate || selected)return;
      if(!read){
        uncertainStatus.textContent='暂时读不到历史对话，草稿仍在。连接恢复后再核对，不要重复发送。';
        return;
      }
      uncertainStatus.textContent='已重读历史对话。请手动选中并核对已有项目；若列表没有对应项目，先复制草稿，再刷新核对。不会自动匹配或重发。';
      const prompt=el('option','选择已有对话'); prompt.value='';
      recoveredPicker.replaceChildren(prompt,...history.map(item=>{
        const option=el('option',recoveryHistoryLabel(item)); option.value=item.id; return option;
      }));
      recoveredPicker.hidden=false;
      openRecovered.hidden=false;
      openRecovered.disabled=true;
      recoveredPicker.focus({preventScroll:true});
    }finally{recoverCreate.disabled=false;}
  });
  uncertainPanel.append(uncertainStatus,line(recoverCreate,recoveredPicker,openRecovered));
  composeArea.insertBefore(uncertainPanel,compose);

  // Render the existing clarification contract as an ordinary conversation.
  // No visible field needs an OPEN id. The id and version are still sent to the server.
  const clarifyCard=el('section',null,'sw-clarify-card');
  clarifyCard.hidden=true;
  clarifyCard.setAttribute('aria-label','开工前的项目澄清');
  const clarifyLabel=el('p','','sw-clarify-label');
  clarifyLabel.id='sw-clarify-label';clarifyLabel.setAttribute('role','status');
  const clarifyQuestion=el('h2','','sw-clarify-question');
  clarifyQuestion.id='sw-clarify-question';
  const clarifyHint=el('p','','sw-clarify-hint');clarifyHint.id='sw-clarify-hint';
  const clarifyFeedback=el('p','','sw-clarify-hint');
  clarifyFeedback.setAttribute('role','status');clarifyFeedback.hidden=true;
  const answerDetails=el('details',null,'sw-clarify-answers');
  const answerSummary=el('summary','查看或修改已答问题');
  const answerList=el('div',null,'sw-clarify-answer-list');
  answerDetails.append(answerSummary,answerList);
  const editorRecovery=el('details',null,'sw-clarify-preview');
  const editorRecoveryText=el('p');
  editorRecoveryText.style.whiteSpace='pre-wrap';
  editorRecoveryText.style.overflowWrap='anywhere';
  editorRecovery.append(el('summary','查看旧版修改草稿（仅供复制）'),editorRecoveryText);
  editorRecovery.hidden=true;
  const reuseDraft=action('检查后使用这段草稿',()=>{
    const state=clarificationState(selected);
    if(!state?.question || !state.ref)return;
    bindAnswerDraft(state);
    renderClarification(selected);input.focus();
  });
  reuseDraft.classList.add('sw-clarify-secondary');
  const clarifyConfirm=action('确认方案',async()=>{
    const state=clarificationState(selected);
    if(!state?.ready || !state.ref || (!state.noQuestions && (!answerDetails.open ||
       answeredKey!==referenceKey(state) || !answerList.querySelector('[data-clarify-answer]'))))return focusClarification();
    if(editFor || previewOf(state))return clarifyMessage('请先核对或取消正在修改的答复。');
    const words=state.textOnly?'接受这版文字草案':state.preGroups?'确认澄清，进入讨论':'确认方案';
    if(state.textId && !textDraft.open)return focusClarification();
    const reply=await send(words,state.textOnly?'accept_text_draft':'continue',false,
      state.textId?{text_draft_id:state.textId}:null,true);
    if(reply && !reply.clarification && input.getClientRects().length) input.focus({preventScroll:true});
  },true);
  clarifyConfirm.classList.add('sw-clarify-confirm');
  clarifyConfirm.setAttribute('aria-describedby','sw-clarify-hint');
  const previewWrap=el('section',null,'sw-clarify-preview');
  previewWrap.hidden=true;previewWrap.setAttribute('aria-label','核对这条拟答复');
  previewWrap.tabIndex=-1;
  const previewQuestion=el('p','','sw-clarify-hint');
  const previewText=el('p','','sw-clarify-preview-text');
  const previewCompatibilityHint=el('p','','sw-clarify-hint');
  previewCompatibilityHint.setAttribute('role','status');
  previewCompatibilityHint.hidden=true;
  const previewSave=action('保存这条答复',async()=>{
    const state=clarificationState(selected), pending=previewOf(state);
    if(!pending || pending.compatible!==true || busy || refreshFailed)return;
    const originalDraft=input.value, scope=questionKey(state), reference=referenceKey(state);
    const fromThisSend=sentClarificationPreview;
    const sameRaw=fromThisSend && fromThisSend.previewId===pending.id &&
      fromThisSend.scope===scope && fromThisSend.reference===reference && fromThisSend.raw===originalDraft;
    const mayClear=answerDraftCurrent(state) && (originalDraft.trim()===pending.text.trim() || sameRaw);
    const result=await send('保存这条答复','confirm_clarification_answer',false,{preview_id:pending.id});
    const exchange=result?.clarification?.last_exchange;
    if(result?.id===state.job.id && selected?.id===state.job.id &&
       exchange?.applied===true && exchange.issue_id===pending.issue_id){
      if(sentClarificationPreview?.previewId===pending.id)sentClarificationPreview=null;
      if(pending.issue_id===state.question?.id){
        if(mayClear && input.value===originalDraft){
          input.value='';clearAnswerDraftBinding();
          // Retain the logical question lookup, but never silently rebind to a
          // newer specification while restoring a saved-for-later draft.
          restoreDeferredAnswer(questionKey(clarificationState(selected)));
          renderClarification(selected);
        }
        if(input.getClientRects().length)input.focus({preventScroll:true});
      }else{
        editFor='';editText='';editReference='';editFocus=pending.issue_id;
        readClarificationAnswers(clarificationState(selected));
      }
    }
  },true);
  const previewRevise=action('修改这条草稿',async()=>{
    const state=clarificationState(selected), pending=previewOf(state);
    if(!pending || busy || refreshFailed)return;
    const text=pending.compatible===true?'修改这条草稿':'撤回拟答，重新作答';
    const result=await send(text,'clear_clarification_preview',false,{preview_id:pending.id});
    if(result?.clarification?.last_exchange?.status==='preview_cleared'){
      const next=clarificationState(selected);
      if(pending.compatible!==true && result.id===state.job.id &&
          questionKey(next)===questionKey(state) && referenceKey(next)===referenceKey(state) &&
          next?.question?.id===pending.issue_id && !input.value.trim()){
        input.value=pending.text;
        bindAnswerDraft(next);
        renderClarification(selected);
      }
      if(next?.question?.id===pending.issue_id)input.focus({preventScroll:true});
      else if(/^OPEN-\d+$/.test(pending.issue_id)){
        const target=answerList.querySelector('[data-clarify-answer="'+pending.issue_id+'"] textarea:not([hidden])');
        if(target?.getClientRects().length)target.focus({preventScroll:true});
        else answerSummary.focus({preventScroll:true});
      }
    }
  });
  previewWrap.append(strong('这条答复还没保存'),previewQuestion,previewText,previewCompatibilityHint,line(previewSave,previewRevise));
  const defer=action('稍后回答',async()=>{
    const state=clarificationState(selected);
    if(!state?.question || busy || refreshFailed)return;
    const id=state.question.id,key=questionKey(state), draft=input.value;
    if(typedQuestion===key && draft.trim())deferredDrafts.set(key,{text:draft,reference:typedReference});
    const result=await send('稍后回答','defer_clarification',false,{issue_id:id});
    const next=clarificationState(selected);
    if(result?.clarification?.last_exchange?.status==='deferred' && next?.question?.id!==id){
      const nextKey=questionKey(next);
      input.value='';clearAnswerDraftBinding();
      restoreDeferredAnswer(nextKey);
      renderClarification(selected);input.focus({preventScroll:true});
    }
  });
  defer.classList.add('sw-clarify-secondary');
  // A known manual-only capability needs a separate intent control. Enter and
  // the ordinary composer continue to send conversation messages, never answers.
  const manualAnswer=action('回答当前问题',async()=>{
    const state=clarificationState(selected),raw=input.value;
    if(state?.interpretation!=='manual' || state.ready || !state.ref || !state.question ||
       busy || savingGates || refreshFailed || !raw.trim() || !answerDraftCurrent(state) ||
       Boolean(state.job.clarification.pending_answer))return;
    const result=await send(raw,'answer_clarification',false,{issue_id:state.question.id});
    const current=clarificationState(selected);
    if(result?.clarification?.last_exchange?.status==='preview' &&
       current?.job.id===state.job.id && current.question?.id===state.question.id && previewOf(current))
      previewWrap.focus({preventScroll:true});
  });
  manualAnswer.hidden=true;
  manualAnswer.classList.add('sw-clarify-secondary');
  const textDraft=el('details',null,'sw-clarify-preview');
  const textDraftBody=el('p','');
  textDraftBody.style.whiteSpace='pre-wrap';
  textDraftBody.style.overflowWrap='anywhere';
  textDraft.append(el('summary','查看本版文字草案（不会开工）'),textDraftBody);
  textDraft.hidden=true;
  async function organizeText(mode){
    const state=clarificationState(selected);
    if(!state?.textOnly || !state.ready || !state.ref || state.accepted || state.textId)return;
    const message=mode==='local'?'在本机整理已确认答复':'发送本轮已保存问答给项目模型排序';
    const result=await send(message,'generate_text_draft',false,{draft_mode:mode});
    if(result?.clarification?.text_draft_id && selected?.id===state.job.id){
      textDraft.open=true;
      textDraft.querySelector('summary').focus();
    }
  }
  const organizeDraft=action('在本机整理',()=>organizeText('local'),true);
  const modelDraft=action('发送给项目模型排序',()=>organizeText('project'));
  const organizeHint=el('p','','sw-clarify-hint');
  organizeHint.id='sw-text-draft-organize-hint';
  organizeDraft.setAttribute('aria-describedby',organizeHint.id);
  modelDraft.setAttribute('aria-describedby',organizeHint.id);
  clarifyCard.append(clarifyLabel,clarifyQuestion,clarifyHint,clarifyFeedback,manualAnswer,previewWrap,reuseDraft,defer,answerDetails,editorRecovery,organizeHint,organizeDraft,modelDraft,textDraft,clarifyConfirm);
  composeArea.insertBefore(clarifyCard,compose);
  const returnPrompt=el('section',null,'sw-clarify-card');
  returnPrompt.hidden=true;
  returnPrompt.setAttribute('aria-label','方案待你回答');
  const returnPromptStatus=el('p','待你回答','sw-clarify-label');
  returnPromptStatus.setAttribute('role','status');
  const returnPromptQuestion=el('h2','','sw-clarify-question');
  returnPromptQuestion.id='sw-spec-return-question';
  const returnPromptHint=el('p','会更新方案，必要时重新安排任务；不会自动开始开发。','sw-clarify-hint');
  returnPromptHint.id='sw-spec-return-hint';
  const returnDraftReuse=action('核对后使用这段草稿',()=>{
    const key=specReturnDraftKey(selected);
    if(!key || !input.value.trim() || busy || refreshFailed)return;
    returnDraftRef=key;render();input.focus();
  });
  returnDraftReuse.hidden=true;
  returnDraftReuse.classList.add('sw-clarify-secondary');
  returnPrompt.append(returnPromptStatus,returnPromptQuestion,returnPromptHint,returnDraftReuse);
  composeArea.insertBefore(returnPrompt,compose);

  let typedQuestion='', typedReference='', activeClarification='', answeredKey='', readingKey='', editFor='', editText='';
  let editFocus='', editReference='', pendingRead=0, clarificationStyled=false;
  const scopedAnswerDrafts=new Map(), deferredDrafts=new Map(), scopedReturnDrafts=new Map();
  let returnDraftRef='';
  let sentClarificationPreview=null;
  function clarificationState(job) {
    if (job?.stage!=='confirm' || job.gate!=='spec' || job.status!=='gate' || !job.clarification) return null;
    const waiting=job.clarification.questions || [];
    const question=waiting.find(x=>x.id===job.clarification.active_question_id) || waiting[0] || null;
    const ref=job.confirmation;
    const mode=job.clarification.interpretation;
    const interpretation=mode==='manual'||mode==='project'?mode:null;
    const preGroups=job.clarification.pre_groups===true;
    return {job,question,interpretation,preGroups,noQuestions:preGroups && job.clarification.items?.length===0,
      textOnly:job.clarification.scope==='text_only', accepted:job.clarification.text_draft_accepted===true,
      textId:typeof job.clarification.text_draft_id==='string'?job.clarification.text_draft_id:null,ready:job.clarification.ready===true && !question,ref:ref?.gate==='spec' &&
      ref.project_id===job.project_id && typeof ref.id==='string' && Number.isInteger(ref.version) ? ref : null};
  }
  const previewOf=state=>{
    const p=state?.job.clarification?.pending_answer;
    if(!p || typeof p.id!=='string' || !p.id || p.id.length>=100 || typeof p.text!=='string')return null;
    if(p.issue_id===state.question?.id)return {...p,title:state.question.question};
    const answered=state.job.clarification.items?.find(i=>i.id===p.issue_id && typeof i.answer==='string' && i.editable);
    return answered && typeof answered.question==='string' ? {...p,title:answered.question} : null;
  };
  const questionKey=state=>state?.question?JSON.stringify([state.job.id,state.question.id,state.question.question]):'';
  const referenceKey=state=>state?.ref?JSON.stringify([state.job.id,state.ref.project_id,state.ref.id,state.ref.version]):'';
  function bindAnswerDraft(state){
    typedQuestion=questionKey(state);
    typedReference=referenceKey(state);
  }
  function clearAnswerDraftBinding(){typedQuestion='';typedReference='';}
  function answerDraftCurrent(state){
    const reference=referenceKey(state);
    return Boolean(reference && typedReference===reference && typedQuestion===questionKey(state));
  }
  function restoreDeferredAnswer(key){
    const saved=key && deferredDrafts.get(key);
    if(!saved)return false;
    input.value=saved.text;
    typedQuestion=key;typedReference=saved.reference;
    deferredDrafts.delete(key);
    return true;
  }
  const showText=(n,v)=>{if(n.textContent!==v)n.textContent=v;};
  const clarifyMessage=value=>{
    showText(clarifyFeedback,value || '');
    clarifyFeedback.hidden=!value;
  };
  input.addEventListener('input',()=>{
    if(selected?.id && staleApprovalDrafts.has(selected.id) &&
       input.value!==staleApprovalDrafts.get(selected.id))staleApprovalDrafts.delete(selected.id);
    if(!input.value.trim())returnDraftRef='';
    else if(!returnDraftRef) returnDraftRef=specReturnDraftKey(selected);
    if(currentSpecReturn(selected))queueMicrotask(()=>render());
    if(!input.value.trim())clearAnswerDraftBinding();
    else if(!typedQuestion && !typedReference)bindAnswerDraft(clarificationState(selected));
    if(clarificationState(selected)) queueMicrotask(()=>renderClarification(selected));
  });
  const validItems=(items,pending)=>Array.isArray(items) && items.every(item=>
    item && /^OPEN-\d+$/.test(item.id) && typeof item.question==='string') &&
    new Set(items.map(i=>i.id)).size===items.length &&
    items.filter(i=>!(i.resolution ?? i.answer)).map(i=>i.id).sort().join('|')===pending.map(i=>i.id).sort().join('|');
  function focusClarification() {
    if(viewMode==='rooms')rooms?.channel('steward');
    else if(home && viewMode!=='home')switchView('home');
    else if(!home && viewMode==='board')showPane('chat',true);
    const state=clarificationState(selected);
    if(state?.ready){
      answerDetails.open=true;
      readClarificationAnswers(state);
      answerSummary.focus();answerSummary.scrollIntoView({block:'nearest'});
    }else if(state){
      input.focus();input.scrollIntoView({block:'nearest'});
    }
  }
  answerDetails.addEventListener('toggle',()=>{
    if(answerDetails.open)readClarificationAnswers(clarificationState(selected));
    else if(clarifyConfirm.contains(document.activeElement)) answerSummary.focus({preventScroll:true});
    if(clarificationState(selected)) renderClarification(selected);
  });
  function readClarificationAnswers(state) {
    const key=referenceKey(state);
    if(!state || !key || key===answeredKey || key===readingKey)return;
    const current=()=>referenceKey(clarificationState(selected))===key;
    const waiting=state.job.clarification.questions || [];
    const renderItems=items=>{
      if(!current() || !validItems(items,waiting))return false;
      const answered=items.filter(i=>typeof(i.resolution ?? i.answer)==='string' && (i.resolution ?? i.answer).trim());
      const fragment=document.createDocumentFragment();
      const savedDrafts=editorDrafts.get(state.job.id);
      const savedEditor=savedDrafts?.get(key);
      if(savedEditor && answered.some(item=>item.id===savedEditor.issue && item.editable!==false)){
        editFor=savedEditor.issue;editFocus=editFor;editText=savedEditor.text;editReference=savedEditor.reference;
        savedDrafts.delete(key);
        if(!savedDrafts.size)editorDrafts.delete(state.job.id);
      }
      for(const item of answered){
        const answer=item.resolution ?? item.answer;
        const row=el('article',null,'sw-clarify-answer');
        row.dataset.clarifyAnswer=item.id;
        const question=el('strong',item.question);
        const text=el('p',answer);
        const editor=el('div',null,'sw-clarify-editor');
        editor.hidden=true;
        const field=el('textarea',null,'sw-clarify-edit');
        field.rows=2;field.maxLength=2000;field.value=answer;
        field.setAttribute('aria-label','修改答复：'+item.question);
        const edit=action('修改答复',()=>{
          if(!current())return;
          const pendingEdit=previewOf(clarificationState(selected));
          if(pendingEdit && pendingEdit.issue_id!==item.id){
            clarifyMessage('先保存或撤回待核对的答复，再修改另一题。');
            previewWrap.focus({preventScroll:true});
            return;
          }
          if(editFor && editFor!==item.id){
            clarifyMessage('先核对或取消正在编辑的答复，再修改另一题。');
            answerList.querySelector('.sw-clarify-editor:not([hidden]) textarea')?.focus({preventScroll:true});
            return;
          }
          clarifyMessage('');
          for(const other of answerList.querySelectorAll('.sw-clarify-editor'))other.hidden=other!==editor;
          for(const other of answerList.querySelectorAll('.sw-clarify-answer button[aria-expanded]'))
            other.setAttribute('aria-expanded',String(other===edit));
          editor.hidden=false;edit.setAttribute('aria-expanded','true');editFor=item.id;
          const restoring=editFocus===item.id && !!editReference;
          field.value=restoring?editText:answer;
          if(!restoring)editReference=key;
          editText=field.value;editFocus=item.id;
          updateEditor();
          renderClarification(selected);
          field.focus();
        });
        edit.setAttribute('aria-expanded','false');
        edit.setAttribute('aria-label','修改答复：'+item.question);
        const cancel=action('取消修改',()=>{editor.hidden=true;edit.setAttribute('aria-expanded','false');
          editFocus='';editFor='';editText='';editReference='';clarifyMessage('');renderClarification(selected);edit.focus();});
        field.addEventListener('input',()=>{if(editFor===item.id)editText=field.value;});
        const save=action(['manual','project'].includes(state.interpretation)?'核对修改':'保存修改',async()=>{
          if(!current() || editFor!==item.id || editReference!==key)
            return clarifyMessage('方案刚更新，请先核对是否在当前版本使用这段修改。');
          const value=field.value.trim();
          if(!value)return field.focus();
          if(value===answer)return cancel.click();
          const result=await send(value,'answer_clarification',false,{issue_id:item.id});
          if(result && result.clarification?.last_exchange?.applied!==false){editText='';editFor='';editReference='';editFocus=item.id;readClarificationAnswers(clarificationState(selected));}
        },true);
        const note=el('p','方案已更新。请核对上方已保存的答复，再决定是否使用这段修改。','sw-clarify-hint');
        note.setAttribute('role','status');
        const reuse=action('核对后使用这段修改',()=>{
          if(!current() || editFor!==item.id || !editReference || editReference===key)return;
          editReference=key;
          updateEditor();
          field.focus();
        });
        function updateEditor(){
          const stale=editFor===item.id && editReference!==key;
          note.hidden=!stale;reuse.hidden=!stale;save.disabled=stale;
        }
        editor.append(field,note,reuse,line(save,cancel)); row.append(question,text);
        if(item.editable!==false)row.append(edit,editor);
        fragment.append(row);
        if(item.id===editFocus && editFor===item.id){
          editor.hidden=false;edit.setAttribute('aria-expanded','true');field.value=editText;
        }
        updateEditor();
        if(item.id===editFocus && editFor!==item.id)requestAnimationFrame(()=>{
          if(current() && document.activeElement===document.body && answerDetails.open)edit.focus({preventScroll:true});
          if(editFocus===item.id && editFor!==item.id)editFocus='';
        });
      }
      if(!answered.length)fragment.append(small('还没有已保存的答复。'));
      answerList.replaceChildren(fragment);answeredKey=key;
      showText(answerSummary,answered.length?'查看或修改已答问题（'+answered.length+'）':'查看已答问题');
      renderClarification(selected);return true;
    };
    const publicItems=state.job.clarification.items;
    if(renderItems(publicItems))return;
    const project=existingProject();
    const matches=(spec,pid)=>pid===state.ref.project_id && spec?.id===state.ref.id && spec.version===state.ref.version;
    if(matches(project?.specification,project?.id) && renderItems(project.specification.open_items))return;
    if(!/^[a-f0-9]{32}$/.test(state.ref.project_id))return;
    const run=++pendingRead;
    readingKey=key;
    answerList.replaceChildren(small('正在读取已保存的答复…'));
    get('/workspace/projects/'+state.ref.project_id).then(data=>{
      if(run!==pendingRead || !current())return;
      readingKey='';
      const spec=data.review?.specification;
      if(matches(spec,data.review?.id) && renderItems(spec.open_items))return;
      retry('还没有读到这个版本的答案。');
    }).catch(()=>{if(run===pendingRead && current()){readingKey='';retry('暂时读不到已答问题。');}});
    function retry(message){
      answerList.replaceChildren(small(message),action('重新读取',()=>readClarificationAnswers(clarificationState(selected))));
    }
  }
  let activePlanReview=null, visiblePlanReviewScope=null;
  function planReviewScope(job) {
    const ref=job?.confirmation;
    if(job?.status!=='gate' || job.stage!=='start' || job.gate!=='plan' || job.run_id ||
       ref?.gate!=='plan' || ref.project_id!==job.project_id ||
       !/^[a-f0-9]{32}$/.test(job.project_id || '') || !/^PLAN-[A-Za-z0-9_-]{1,36}$/.test(ref.id || '') ||
       !Number.isSafeInteger(ref.version) || ref.version<1)return null;
    return JSON.stringify([job.id,job.project_id,ref.id,ref.version]);
  }
  function planReviewDisclosure(job) {
    const scope=planReviewScope(job);
    if(!scope)return null;
    const panel=el('details',null,'w-full rounded-lg border border-slate-200 p-2 text-xs');
    panel.append(el('summary','查看规格答复与验收项','cursor-pointer font-semibold'));
    const body=el('div',null,'mt-2 space-y-2 break-words');
    const status=small('');
    status.setAttribute('role','status');
    body.append(status);panel.append(body);
    let requested=false;
    function current(){return panel.isConnected && planReviewScope(selected)===scope;}
    panel.addEventListener('toggle',async()=>{
      if(!panel.open || requested || !current())return;
      requested=true;
      showText(status,'正在读取当前版本…');
      try {
        const data=await get('/workspace/projects/'+job.project_id);
        if(!current())return;
        const review=data?.review, spec=review?.specification, plan=data?.planning?.plan;
        const ref=job.confirmation;
        if(review?.id!==job.project_id || data?.planning?.review_id!==job.project_id ||
           plan?.id!==ref.id || plan?.version!==ref.version ||
           spec?.status!=='confirmed' || !/^SPEC-[A-Za-z0-9_-]{1,64}$/.test(spec.id || '') ||
           !Number.isSafeInteger(spec.version) || spec.version<1 || review.latest_version!==spec.version ||
           plan?.spec_ref?.id!==spec.id || plan.spec_ref.version!==spec.version ||
           !Array.isArray(spec.open_items) || !Array.isArray(plan.tasks) || !plan.tasks.length)throw new Error();
        const itemIds=new Set();
        for(const item of spec.open_items){
          if(!/^OPEN-[0-9]+$/.test(item?.id || '') || itemIds.has(item.id) || typeof item.question!=='string' ||
             (item.resolution!==null && typeof item.resolution!=='string'))throw new Error();
          itemIds.add(item.id);
        }
        const saved=spec.open_items.filter(item=>typeof item.resolution==='string' && item.resolution.trim());
        const checkKinds={cli:['cli_help'],library:['library_import'],web:['web_health'],service:['web_health'],desktop:['desktop_window'],generic:[]};
        const policies=plan.tasks.flatMap(task=>Array.isArray(task?.outputs) && task.outputs.length ? task.outputs.map(out=>out?.validation) : [null]);
        const known=policies.every(policy=>policy && Object.hasOwn(checkKinds,policy.profile) &&
          Array.isArray(policy.checks) && new Set(policy.checks).size===policy.checks.length &&
          policy.checks.every(check=>checkKinds[policy.profile].includes(check)));
        showText(status,'规格 v'+spec.version+' · 编排 '+plan.id+' v'+plan.version);
        body.append(el('strong','已保存的澄清答复'));
        if(!saved.length)body.append(small('这版规格没有已保存的澄清答复。'));
        for(const item of saved){
          body.append(el('p',item.id+' · '+item.question,'font-medium break-words'));
          body.append(el('p',item.resolution,'whitespace-pre-wrap break-words'));
        }
        if(known){
          const count=policies.reduce((n,policy)=>n+policy.checks.length,0);
          body.append(small('本计划登记 '+count+' 项结构化检查。引用规格不等于已验收。'));
        }else body.append(small('未能从本版计划确认结构化检查数量；不代表已验收。'));
      }catch{
        if(current()){requested=false;showText(status,'无法核对当前规格与编排版本，未显示答复或验收项。');}
      }
    });
    return panel;
  }
  function renderClarification(job) {
    const state=clarificationState(job),isClarifying=!!state;
    root.toggleAttribute('data-clarifying',isClarifying);
    clarifyCard.hidden=!state;
    if(!state) {
      editorRecovery.hidden=true;editorRecovery.open=false;showText(editorRecoveryText,'');
      if(clarificationStyled){
        compose.hidden=false;input.setAttribute('aria-label','发给项目主理人的消息');
        input.removeAttribute('maxlength');
        input.setAttribute('aria-describedby','wb-send-hint');
        sendBtn.setAttribute('aria-label',busy?'正在处理':'发送给主理人');
        sendBtn.title='发送给主理人（Enter）';
        const label=sendBtn.querySelector('span');
        if(label)showText(label,busy?'处理中':'发送');
      }
      clarificationStyled=false;
      if(activeClarification){activeClarification='';answeredKey='';readingKey='';pendingRead++;
        answerDetails.open=false;answerList.replaceChildren();editFor='';editFocus='';editText='';editReference='';clarifyMessage('');}
      return;
    }
    clarificationStyled=true;
    const key=referenceKey(state);
    if(readingKey && readingKey!==key){readingKey='';pendingRead++;}
    const active=JSON.stringify([state.job.id,questionKey(state),state.ready]);
    if(active!==activeClarification){
      if(activeClarification && !activeClarification.startsWith('["'+state.job.id+'",')){
        answerDetails.open=false;textDraft.open=false;editorRecovery.open=false;editFor='';editFocus='';editText='';editReference='';
      }
      activeClarification=active;clarifyMessage('');
      const awaiting=questionKey(state);
      if(awaiting && !input.value.trim())restoreDeferredAnswer(awaiting);
    }
    textDraft.hidden=!state.textOnly || !state.ready || !state.job.clarification.text_draft;
    if(textDraft.hidden)textDraft.open=false;
    organizeDraft.hidden=!state.textOnly || !state.ready || state.accepted || !!state.textId;
    organizeDraft.disabled=busy || savingGates || refreshFailed || !state.ref;
    organizeHint.hidden=organizeDraft.hidden;
    const externalOrder=state.job.clarification.text_draft_uses_project_model===true;
    modelDraft.hidden=organizeDraft.hidden || !externalOrder;
    modelDraft.disabled=organizeDraft.disabled;
    showText(organizeHint,externalOrder?
      '本机整理不会联网。只有选择「发送给项目模型排序」才会把本轮全部已保存的问答原文发给已配置的项目模型。两种方式都不会补写事实或开工。':
      '只用本轮已保存的答复，在本机整理，不会调用模型或开始开发。');
    const textStatus=state.job.clarification.text_draft_status;
    const fallback=textStatus==='local_fallback'?'项目模型未提供可用的排序；以下按原顺序在本机整理。\n\n':
      textStatus==='local'?'以下在本机整理，未调用项目模型。\n\n':
      textStatus==='summary'?'这是现有摘要，可直接核对接受，也可以选择先整理。它不是完整排程或软件交付。\n\n':'';
    showText(textDraftBody,textDraft.hidden?'':fallback+state.job.clarification.text_draft);
    clarifyConfirm.hidden=!state.ready || state.accepted;
    clarifyConfirm.disabled=busy || savingGates || refreshFailed || !state.ref || !!editFor || !!previewOf(state) ||
      (!state.noQuestions && (!answerDetails.open || answeredKey!==key || !answerList.querySelector('[data-clarify-answer]')));
    if(state.ready)showText(clarifyConfirm,state.textOnly?'接受文字草案':state.preGroups?'确认澄清 · 进入讨论':'确认方案 · 开始编排');
    compose.hidden=state.ready;
    const count=state.job.clarification.questions?.length || 0;
    const preview=previewOf(state);
    previewWrap.hidden=!preview;
    const compatible=preview?.compatible===true;
    previewSave.hidden=!compatible;
    previewRevise.disabled=busy || savingGates || refreshFailed || !state.ref;
    previewSave.disabled=!compatible || previewRevise.disabled;
    previewCompatibilityHint.hidden=!preview || compatible;
    if(preview){
      showText(previewQuestion,'对应问题：'+preview.title);
      showText(previewText,preview.text);
      showText(previewCompatibilityHint,preview.compatible===false
        ? '这条拟答来自另一种核对模式，不能在当前模式保存；请复制原文重新作答。'
        : compatible?'':'暂时无法核对这条拟答的保存条件；请复制原文重新作答。');
      showText(previewRevise,compatible?'修改这条草稿':'撤回拟答，重新作答');
    }
    defer.hidden=!Object.hasOwn(state.job.clarification,'pending_answer') || count<2 || !!preview || state.ready;
    defer.disabled=busy || savingGates || refreshFailed || !state.ref;
    const checkingEdit=!!preview && !state.ready && !state.question && count===0;
    showText(clarifyLabel,checkingEdit?'修改待核对':state.ready?'澄清完成':count?'还有 '+count+' 项待答':'等待读取问题');
    showText(clarifyQuestion,checkingEdit?'核对答复修改':state.ready?(state.noQuestions?'没有必须先确认的业务问题':'核对已保存的答复'):state.question?.question || '正在读取当前问题');
    showText(clarifyHint,checkingEdit?'旧答仍然有效；保存这条答复后才更新方案。':state.ready && editFor?'请先核对或取消正在修改的答复，再确认方案。':state.textOnly?(state.accepted?'文字草案已接受；没有编排或开发。':
      '本轮只记录文字草案。任何文字确认都不会开工。'):state.ready?(state.preGroups?'确认后进入方案讨论，不会直接编排或开工。':answerDetails.open?'核对后可进入任务编排；仍遵守开工检查点。':'打开下方答复逐项核对。确认后只进入任务编排。'):'直接用自己的话回答。未答完并确认前，不会开发。');
    const stale=!!input.value.trim() && !answerDraftCurrent(state);
    const manual=state.interpretation==='manual';
    manualAnswer.hidden=!manual || state.ready || !state.question || !!state.job.clarification.pending_answer;
    manualAnswer.disabled=manualAnswer.hidden || busy || savingGates || refreshFailed || !state.ref ||
      stale || !input.value.trim();
    if(manual && state.question && !state.ready)
      showText(clarifyHint,'写好后点「回答当前问题」核对。聊天消息不会写入方案。');
    if(stale && state.question && !state.ready)
      showText(clarifyHint,'方案或问题已更新。草稿仍在，请先核对，再选「检查后使用这段草稿」。');
    reuseDraft.hidden=state.ready || !state.question || !stale;
    reuseDraft.disabled=busy || savingGates || !state.ref;
    const hadAnswers=state.job.clarification.items?.some(v=>v?.answer ?? v?.resolution) ||
      state.job.events?.some(e=>e.title==='已保存人工答复');
    answerDetails.hidden=state.noQuestions || !(state.ready || hadAnswers || answeredKey===key && answerList.querySelector('[data-clarify-answer]'));
    if(answeredKey && answeredKey!==key){answeredKey='';answerList.replaceChildren(small('答复版本已更新，正在重读…'));}
    const retainedEditors=editorDrafts.get(state.job.id);
    if(retainedEditors?.has(key) && answeredKey!==key && !answerDetails.hidden)answerDetails.open=true;
    const retainedCopies=[...(retainedEditors?.values() || [])].filter(draft=>draft.reference!==key || answeredKey===key)
      .sort((a,b)=>b.version-a.version);
    editorRecovery.hidden=!retainedCopies.length;
    if(editorRecovery.hidden)editorRecovery.open=false;
    showText(editorRecoveryText,retainedCopies.map(draft=>'方案 v'+draft.version+'\n'+draft.text).join('\n\n'));
    if(rereadAllowed()) readClarificationAnswers(state);
    function rereadAllowed(){return answerDetails.open && !answerDetails.hidden && answeredKey!==key && !readingKey;}
    input.setAttribute('aria-label',manual?'输入消息或答复':'回答当前澄清问题');
    input.setAttribute('aria-describedby','sw-clarify-label sw-clarify-question sw-clarify-hint wb-send-hint');
    input.maxLength=2000;
    sendBtn.disabled=busy || savingGates || refreshFailed || state.ready || !state.ref || !state.question || stale;
    const sendLabel=manual?'发送消息':'发送答复';
    sendBtn.setAttribute('aria-label',busy?'正在'+sendLabel:sendLabel);
    sendBtn.title=sendLabel+'（Enter）';
    const label=sendBtn.querySelector('span');
    if(label)showText(label,busy?'发送中':sendLabel);
    else showText(sendBtn,busy?'发送中':sendLabel);
  }

  const summaryBox = el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  summaryBox.append(el('summary','查看综合方案、工作流和交付','font-semibold cursor-pointer'));
  const summaryBody=el('div',null,'space-y-2 mt-3'); summaryBox.append(summaryBody);
  const advanced=el('details',null,'border border-slate-200 rounded-xl bg-white p-4 text-xs text-slate-600');
  advanced.append(el('summary','高级设置 · 可选','font-semibold cursor-pointer'));
  let savingGates = false;
  const {bar:gateBar, inputs:gateInputs}=views.gates({
    title:'在哪些步骤暂停确认', options:Object.entries(gateLabels), selected:cfg.gates,
    change(key, checked) {
      gatesCustomized=true;
      cfg.gates = checked ? [...new Set([...cfg.gates, key])] : cfg.gates.filter(item => item !== key);
      if (selected) updateGates(); else render();
    },
  });
  const settings=el('div',null,'pt-3 space-y-3');
  settings.append(small('这些设置用于新对话或从需求重新出案。'));
  const [groupWrap,groupCount]=field('分组数（0 代表自动）','0');
  groupCount.type='number';groupCount.min=0;groupCount.max=5;groupCount.oninput=()=>cfg.group_count=Number(groupCount.value);
  const [raceWrap,raceParallel]=field('出案并发上限','3');
  raceParallel.type='number'; raceParallel.min=1; raceParallel.max=5;
  raceParallel.oninput=()=>cfg.race_parallel=Number(raceParallel.value);
  const [parallelWrap,parallel]=field('开发并发上限（0 代表自动）','0');
  parallel.type='number';parallel.min=0;parallel.max=6;parallel.oninput=()=>cfg.parallel=Number(parallel.value);
  const type=el('select',null,'text-xs bg-white border border-slate-300 rounded px-2 py-2');
  for (const [id,title] of [['auto','自动 · 已接入模型时真实开发'],['mock','模拟开发 · 不写源码，讨论可用已配置模型'],['real','真实开发 · 需要模型 API']]) {
    const opt=el('option',title); opt.value=id; type.append(opt);
  }
  type.setAttribute('aria-label','开发模式');
  type.onchange=()=>{cfg.mode=type.value;render();};
  const [prefWrap,pref]=field('给主理人的流程偏好','',true);
  pref.placeholder='比如：A 组偏最小版本，B 组偏可维护性；把接口验证放在开发前。';
  pref.oninput=()=>cfg.guidance=pref.value;
  const routes=el('div',null,'grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2');
  const promptFields=[];
  for(let i=0;i<5;i++){
    const [wrap,f]=field(String.fromCharCode(65+i)+' 组的提示词覆盖（可留空）','',true);
    f.rows=2; f.oninput=()=>{cfg.prompts=promptFields.map(r=>r.value);}; promptFields.push(f); routes.append(wrap);
  }
  const prompts=el('details',null,'space-y-2');
  prompts.append(el('summary','分组提示词覆盖','cursor-pointer'),routes);
  const generated=el('div',null,'space-y-2');
  const modeWrap = el('label','开发模式','block text-xs text-slate-700 space-y-1');
  type.className = 'block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs';
  modeWrap.append(type);
  const grid = el('div',null,'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3');
  grid.append(groupWrap,raceWrap,parallelWrap,modeWrap);
  const scheduling = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  scheduling.append(strong('分组与并发'),grid);
  const output = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  output.append(strong('流程偏好'),prefWrap);
  const groupPrompts = el('div',null,'rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2');
  groupPrompts.append(prompts,generated);
  settings.append(scheduling,output,groupPrompts,
    line(action('从已确认方案编排并单步',()=>send('从任务编排开始，单步调试','replan_manual')),
      action('从需求重新出案',()=>restart()),action('打开任务分解',()=>open('task-planner'))));
  advanced.append(settings);
  const handsOff=action('只确认方案，之后自动交付',()=>{
    gatesCustomized=true;cfg.gates=['spec'];
    if(selected) updateGates(); else render();
  });
  advanced.append(handsOff,gateBar);
  const root=el('div',null,'sw-workspace');
  const projectTitle=el('h2',null,'sw-title');
  const workflowLink=action('开发工作流',()=>openProject(selected.project_id));
  workflowLink.classList.add('sw-workflow-link');
  const projectBar=el('div',null,'sw-project-bar');
  projectBar.append(projectTitle,buttons);
  const runtime=el('section',null,'sw-runtime');
  const hasReturn=el('div',null,'sw-return-summary');
  const returnLabel=small('');
  const readReturn=action('查看修订记录',()=>{
    if (rooms) switchView('rooms','returns');
    else {
      showPane('activity',true);
      runtime.scrollTop=0;
    }
  });
  hasReturn.append(returnLabel,readReturn);
  runtime.append(counts,returnCard,log,summaryBox,advanced);
  const versionPanel=el('section',null,'sw-version-panel dp-board');
  const versionEmpty=small('点击画布上的版本，查看这个版本的讨论、方案和改动。');
  versionEmpty.classList.add('sw-version-empty');
  versionPanel.append(versionEmpty);
  const panes={chat:conversation,version:versionPanel,activity:runtime};
  const tabs=new Map();
  const dock=el('aside',null,'sw-dock');
  dock.setAttribute('aria-label','主理人和版本详情');
  const dockNav=el('nav',null,'sw-dock-nav');
  dockNav.setAttribute('aria-label','工作台面板');
  let currentPane='chat';
  function showPane(name,reveal=false) {
    currentPane=name;
    for (const [key,tab] of tabs){
      panes[key].hidden=key!==name;
      tab.setAttribute('aria-pressed',String(key===name));
    }
    if(name==='chat') msgs.scrollTop=msgs.scrollHeight;
    if(reveal && dock.getBoundingClientRect().top>=window.innerHeight-48)
      dock.scrollIntoView({block:'start',behavior:'smooth'});
  }
  for(const [key,label] of [['chat','主理人'],['version','版本详情'],['activity','运行记录']]){
    const tab=el('button',label);
    tab.type='button';
    panes[key].id='sw-pane-'+key;
    tab.setAttribute('aria-controls',panes[key].id);
    tab.addEventListener('click',()=>showPane(key));
    tabs.set(key,tab);
    dockNav.append(tab);
  }
  dock.append(dockNav,...Object.values(panes));
  const discussion = window.createDiscussionLink?.({submit:submitDiscussion, pause:()=>send('暂停','pause'),
    openJob:async id=>{await select(id);loadHistory();},
    openDocument:openDocument || (()=>open('review-synthesis')),
    inspector:versionPanel,
    onInspect:()=>{
      versionEmpty.hidden=true;
      versionPanel.scrollTop=0;
      showPane('version',true);
      versionPanel.querySelector('.dp-inspector-head h3')?.focus({preventScroll:true});
    },
    onClose:()=>{
      versionEmpty.hidden=false;
      if(currentPane==='version') showPane('chat');
    },
    loadVersion:(project,spec,version)=>get('/preview/projects/'+project+'/specifications/'+spec+'/versions/'+version+'/handoff')});
  const canvas=el('div',null,'sw-canvas');
  canvas.append(mapPanel);
  if(discussion) canvas.append(discussion.root);
  const main=el('div',null,'sw-main');
  main.append(canvas,dock);
  const rooms = window.createProjectConversations?.({el,get,dialog,submit:submitDiscussion,steward:conversation,openTaskThread,
    openBranch:select,
    askSteward: async (id,message) => {
      if (busy || savingGates) throw new Error('正在同步，请稍后提交。');
      busy = true;
      try {
        const data = await post('/workspace/steward/' + id + '/chat',{message});
        if (selected?.id === id) selected = data;
        return data;
      } finally {busy = false; render();}
    },
    openVersion:(pid,spec,version)=>get('/preview/projects/'+pid+'/specifications/'+spec+'/versions/'+version+'/handoff'),
    openPlan:()=>open('task-planner')});
  const modeNav = el('nav',null,'sw-mode-navigation');
  modeNav.setAttribute('aria-label','项目工作台视图');
  const roomButton = el('button','项目会话');
  const boardButton = el('button','方案版本图');
  const productButton = el('button','产品版本图');
  const productGraph = el('section',null,'sw-product-versions');
  productGraph.setAttribute('aria-label','产品版本图');
  productGraph.hidden=true;
  function verifiedReleaseBinding(item, run) {
    return !!run && item?.run_id===run.id && typeof item.release_id==='string' && !!item.release_id.trim() &&
      typeof run.plan_id==='string' && !!run.plan_id.trim() && Number.isSafeInteger(run.plan_version) &&
      item.plan_ref?.id===run.plan_id && item.plan_ref?.version===run.plan_version;
  }
  function scopedReleaseRecords(job) {
    return (job?.releases || []).filter(item=>job?.runs?.some(run=>verifiedReleaseBinding(item,run)));
  }
  function currentBindingUnavailable(job) {
    return !!job?.run_id && job.releases?.some(item=>item?.run_id===job.run_id) &&
      !scopedReleaseRecords(job).some(item=>item.run_id===job.run_id);
  }
  function currentDeliveryFor(job) {
    if (job?.status!=='completed' || job.stage!=='delivery' || !job.run_id) return null;
    return scopedReleaseRecords(job).find(item=>item.run_id===job.run_id) || null;
  }
  function showScopedDelivery() {
    if(selected?.execution_policy==='outcome-v1' && selected.run_id && runDesk)return openRun('versions');
    if (!scopedReleaseRecords(selected).length) return;
    const receipt=currentDeliveryFor(selected);
    switchView('rooms','releases',!receipt);
    if (receipt) rooms?.showRelease(receipt);
  }
  function openNodeActivity(node,task,runId,nodes) {
    const job=selected;
    if(!job?.id || !['codex','codebuddy'].includes((job.execution_backend || executionBackend?.()))) return;
    const flow=phases.map(([id,label])=>({target:{scope:'workflow',owner:job.id,node:id},label}));
    const tasks=job.run_id?(nodes || job.execution?.nodes || []).map(n=>({
      target:{scope:'task',owner:runId || job.run_id,node:n.id,project_id:job.project_id},label:n.id+' · '+n.title
    })):[];
    const entries=[...flow,...tasks];
    const chosen=task ? tasks.find(x=>x.target.node===node) : flow.find(x=>x.target.node===(node || job.stage));
    const item=chosen || flow[0];
    function openDesk(route){
      if(!runDesk || route.job!==selected?.id || route.project!==selected?.project_id)return false;
      document.dispatchEvent(new Event('se-node-close'));
      openRun('graph',route.task,route.run,'chat');
      return true;
    }
    window.openWorkflowCliNode?.(item.target,item.label,{entries,openDesk,sessionKey:job.id,explicitNode:!!node,subject:job.title || (job.markdown || '').split('\n')[0].replace(/^#+\s*/, '').slice(0,100) || '当前项目'});
  }
  const home = window.workbenchContent?.createHome({
    conversation, msgs, compose, input, sendBtn, toolbar:{modeNav,projectBar,progress,overview},
    getEvidence:runEvidence,
    showNodeActivity:()=>openNodeActivity(),
    showSettings:() => {
      if(runDesk)return runDesk.settings(advanced);
      switchView('board');
      advanced.open = true;
      showPane('activity',true);
      advanced.querySelector('summary')?.focus();
    },
    showLogs:() => { if(selected?.run_id && runDesk)return openRun('activity'); switchView('board'); showPane('activity',true); },
    showBoard:event => {
      switchView('board');
      if (event?.detail !== 0 || viewMode !== 'board') return;
      const map = discussion?.root.querySelector('.dp-version-map');
      const firstVersion = map?.querySelector('button.dp-version-node[data-version]:not(:disabled)');
      const target = firstVersion?.getClientRects().length ? firstVersion : map;
      if (target?.getClientRects().length) target.focus();
      else boardButton.focus();
    },
    showPlan:() => open('task-planner'),
    openReview:openDocument || (() => open('review-synthesis')),
    openTask:id => { if(selected?.run_id && runDesk)return openRun('graph',id); if(selected?.project_id) openProject(selected.project_id,id); },
    openDelivery:showScopedDelivery,
    openLocations:() => openLocations(selected?.project_id || null),
    openModels:() => open('model-router'),
  });
  const homeButton = el('button','主理人对话');
  homeButton.type = 'button';
  homeButton.onclick = event => {
    switchView('home');
    // The shared navigation bar is moved when home mounts; moving it blurs the button.
    if (event.detail === 0 && viewMode === 'home') homeButton.focus();
  };
  if (home) modeNav.append(homeButton);
  let viewMode = home ? 'home' : 'board';
  function switchView(mode, channel, reveal=false) {
    if(mode==='run' && (!runDesk || !selected?.run_id))mode='home';
    if(viewMode==='run' && mode!=='run')runDesk?.close();
    viewMode = mode;
    if (!rooms) return;
    const chat = mode==='rooms';
    root.dataset.view = mode;
    homeButton.setAttribute('aria-pressed',String(mode==='home'));
    if (home) {
      home.root.hidden = mode!=='home';
      if (mode==='home') home.mount();
      else home.leave();
    }
    roomButton.setAttribute('aria-pressed',String(chat));
    boardButton.setAttribute('aria-pressed',String(mode==='board'));
    productButton.setAttribute('aria-pressed',String(mode==='product'));
    rooms.root.hidden = !chat;
    main.hidden = mode!=='board';
    productGraph.hidden = mode!=='product';
    if (chat) {
      rooms.mountSteward();
      if (channel) rooms.channel(channel);
      if (reveal) requestAnimationFrame(()=>rooms.reveal());
    } else if(mode==='board') {
      dock.insertBefore(conversation,versionPanel);
      showPane(currentPane);
    }
  }
  roomButton.type = boardButton.type = productButton.type = 'button';
  roomButton.onclick = ()=>switchView('rooms');
  boardButton.onclick = ()=>switchView('board');
  productButton.onclick = ()=>switchView('product');
  const runButton=el('button','运行工作台','ow-launch');
  runButton.type='button';runButton.hidden=true;runButton.onclick=()=>openRun();
  modeNav.append(runButton,boardButton,productButton,roomButton);
  function openRun(tab='graph',task=null,run=null,panel=null){
    if(!runDesk || !selected?.run_id)return;
    if(viewMode!=='run')switchView('run');
    runDesk.show(selected,{tab,task,run,panel});
  }
  if (rooms) projectBar.append(modeNav);
  const planStatusButton=action('查看本轮核对状态',openPlanStatus);
  planStatusButton.hidden=true;
  let planStatusDialog=null;
  function planStatusScope(job) {
    if(qaPlanReviewEnabled?.()!==true || !job || job.run_id || job.settings?.mode==='mock' ||
       job.clarification?.scope==='text_only' || !/^[a-f0-9]{32}$/.test(job.id || '') ||
       !/^[a-f0-9]{32}$/.test(job.project_id || ''))return null;
    const pending=job.stage==='confirm' && job.status==='gate' && job.gate==='spec';
    const stopped=job.stage==='plan' && ['paused','failed'].includes(job.status) && !job.gate;
    const ready=job.stage==='start' && job.status==='gate' && job.gate==='plan';
    const project=existingProject?.(), spec=project?.specification;
    if(!(pending || stopped || ready) || project?.id!==job.project_id ||
       !/^SPEC-[a-f0-9]{8}$/.test(spec?.id || '') || !Number.isInteger(spec.version) || spec.version<1)return null;
    const ref=job.confirmation;
    if(pending ? ref?.gate!=='spec' || ref.project_id!==project.id || ref.id!==spec.id || ref.version!==spec.version
               : job.restart?.spec_version!==spec.version)return null;
    return {job:job.id, project:project.id, spec:spec.id, version:spec.version,
      key:JSON.stringify([job.id,project.id,spec.id,spec.version,job.stage,job.status,job.gate,ref?.id,ref?.version])};
  }
  function openPlanStatus(){
    const scope=planStatusScope(selected);
    if(!scope || planStatusDialog || !dialog)return;
    const modal=dialog('本轮核对状态');
    const status=el('p','正在读取本轮核对状态…','text-sm text-slate-800 leading-relaxed break-words');
    status.setAttribute('role','status');
    const refresh=action('重新读取此快照',()=>read(),false);
    refresh.hidden=true;
    modal.body.append(small('仅核对当前规格和计划结构，不会确认、开工或交付。'),status,line(modal.close,refresh));
    const owner={scope,modal,controller:null};planStatusDialog=owner;
    let snapshot=null;
    const current=()=>planStatusDialog===owner && modal.body.isConnected && planStatusScope(selected)?.key===scope.key;
    const dismiss=modal.body.closest('dialog');
    dismiss?.addEventListener('close',()=>{
      owner.controller?.abort();
      if(planStatusDialog===owner)planStatusDialog=null;
      if(!planStatusButton.hidden && planStatusScope(selected)?.key===scope.key)planStatusButton.focus();
    },{once:true});
    modal.close.focus();
    async function read(){
      if(!current() || owner.controller)return;
      const controller=new AbortController(); owner.controller=controller;
      let timeout=setTimeout(()=>controller.abort(),5000);
      refresh.disabled=true;
      status.textContent='正在读取本轮核对状态…';
      try {
        const params=new URLSearchParams({project:scope.project,spec:scope.spec,version:scope.version});
        if(snapshot)params.set('snapshot',snapshot);
        const response=await fetch('/workspace/steward/'+scope.job+'/qa-plan-review-status?'+params,
          {method:'GET',cache:'no-store',credentials:'same-origin',signal:controller.signal});
        const data=await response.json();
        if(!current())return;
        if(response.status===409){
          status.textContent='本轮版本已变化；未显示旧结果。请关闭后在当前会话重新核对。';
          refresh.hidden=true; return;
        }
        const labels={
          pending_current_spec:'当前规格仍待确认，尚未核对本轮计划。',
          paused:'本轮核对未通过，计划未获准开工。',
          ready_for_independent_review_only:'已为独立复核准备。仅代表当前结构符合这项检查，不代表批准开工、运行成功或已交付。',
          no_current_materialized_plan:'当前规格没有对应的已保存计划。',
          materialized_plan_not_bound_to_current_gate:'已保存计划未与本轮确认节点绑定。'
        };
        if(!response.ok || !Object.hasOwn(labels,data?.state) || !/^[a-f0-9]{64}$/.test(data.snapshot || '') ||
           (snapshot && data.snapshot!==snapshot))throw new Error();
        const reason=data.state==='paused' &&
          Array.isArray(data.reasons) && data.reasons.includes('current_confirmed_single_channel_unproven')
          ? ' 当前确认规格未能证明只使用一种输入方式。' :'';
        const channel=data.state==='ready_for_independent_review_only' ?
          ({stdin:' 当前识别通道：标准输入（stdin）。',argv:' 当前识别通道：位置参数（argv）。'}[data.channel] || ''):'';
        snapshot=data.snapshot;
        status.textContent=labels[data.state]+reason+channel;
        refresh.hidden=false;
      }catch{
        if(current()){
          status.textContent='此版本未提供可用的核对状态。没有批准或执行任何操作。';
          refresh.hidden=true;
        }
      }finally{
        clearTimeout(timeout);
        if(owner.controller===controller)owner.controller=null;
        if(current())refresh.disabled=false;
      }
    }
    void read();
  }
  const progressActions=el('div',null,'sw-progress-actions');
  const actionStatus=small('');
  let checkpointFeedbackScope='';
  actionStatus.setAttribute('role','status');
  actionStatus.hidden=true;
  progressActions.append(controls,workflowLink);
  composeArea.insertBefore(planStatusButton,compose);
  progress.append(activity,progressActions,actionStatus,hasReturn,locationSummary);
  root.append(projectBar,overview,progress,main);
  if (home) root.append(home.root);
  if (rooms) root.append(rooms.root);
  root.append(productGraph);
  if (home && window.createRunDesk) {
    runDesk=window.createRunDesk({root,home:home.root,quick:home.quick,input,send,compose,notify,
      goHome:()=>switchView('home'),openRun,openNodeActivity,openLocations,openModelSettings,executionBackend,
      budget:()=>({job:selected,limits:selected?.resource_usage||cfg}),
      askGroup:async(id,payload)=>{
        if(selected?.id!==id)throw Error('已切换到其他对话，请先返回原来项目。');
        const data=await post('/workspace/steward/'+id+'/discussion',{action:'group_chat',...payload});
        if(selected?.id===id && !busy && !savingGates){selected=data;render();}
        return data;
      },
      changeBudget:async(id,request)=>{
        if((selected?.id||null)!==id)throw Error('已切换到其他对话。请返回原对话再修改预算。');
        if(!id){Object.assign(cfg,request);return;}
        const updated=await post('/workspace/steward/'+id+'/budget',request);
        if(selected?.id===id){selected=updated;Object.assign(cfg,updated.settings);render();}
      },
      toPlan:()=>open('task-planner'),toReview:openDocument,
      legacyThread:openTaskThread,
      iterate:async job=>{switchView('home');await select(job.id);await loadHistory();},
      control:cmd=>send(cmd==='pause'?'暂停':'继续',cmd)});
  }
  let shownProductGraph;
  function renderProductGraph(job) {
    const signature=JSON.stringify([job?.id,job?.project_id,job?.run_id,job?.summary?.mode,job?.runs,job?.releases,job?.execution?.nodes]);
    if(signature===shownProductGraph) return;
    shownProductGraph=signature;
    const runs=[...(job?.runs || [])].reverse();
    const byRun=new Set(runs.map(run=>run.id));
    const releases=new Map(scopedReleaseRecords(job).map(item=>[item.run_id,item]));
    const children=new Map();
    for(const run of runs){
      const parent=byRun.has(run.parent_run) && run.parent_run!==run.id ? run.parent_run : null;
      if(!children.has(parent)) children.set(parent,[]);
      children.get(parent).push(run);
    }
    productGraph.replaceChildren(el('h2','产品版本图','font-bold'));
    if(job?.execution?.nodes?.length && job.run_id && window.openWorkflowCliNode && ['codex','codebuddy'].includes((job.execution_backend || executionBackend?.()))){
      const board=el('div',null,'grid gap-2 my-3');
      board.style.gridTemplateColumns='repeat(auto-fit,minmax(min(100%,210px),1fr))';
      const states={running:'执行中',review:'复核中',waiting:'等待前置',blocked:'受阻',ready:'待派发',failed:'待修复',done:'已通过'};
      for(const n of job.execution.nodes){
        const b=el('button',null,'rounded-lg border p-3 text-left bg-white');
        b.style.borderLeft='4px solid '+({done:'#16a34a',running:'#2563eb',failed:'#dc2626',review:'#d97706'}[n.state]||'#cbd5e1');
        b.append(strong(n.id+' · '+n.title),el('p',(states[n.state]||n.state)+(n.attempts?' · 第 '+n.attempts+' 次':'')));
        if(n.step && n.state!=='done') b.append(small(n.step));
        b.append(el('p','提示词、日志与接管 →','text-blue-600 text-xs mt-2'));
        b.onclick=()=>openNodeActivity(n.id,true);
        board.append(b);
      }
      productGraph.append(board);
    }
    if(!runs.length){
      const empty = el('section',null,'wb-empty');
      empty.append(el('h3','还没有可比较的产品版本'),
        small('开始开发后，这里会按迭代顺序展示每次运行。交付完成后，可以打开对应版本的交付包。'),
        action(job?.summary?.tasks?.length ? '查看任务计划' : '回到主理人对话', () => {
          if (job?.summary?.tasks?.length) open('task-planner');
          else { switchView(home ? 'home' : 'board'); focusSteward(); }
        },true));
      productGraph.append(empty);
      return;
    }
    function branch(parent) {
      const list=el('ul',null,'sw-product-branch');
      for(const run of children.get(parent) || []){
        const row=el('li');
        const release=releases.get(run.id);
        const version=run.product_version;
        const title=version?.number ? '产品 v'+version.number : run.id;
        const node=el('article',null,'sw-product-version');
        // Only the current run can inherit this discussion's mode. A release may be documents only.
        const simulated = job?.run_id === run.id && job?.summary?.mode === 'mock';
        const files = release?.release_files || release?.files || [];
        const product = !simulated && !!(release?.release_directory && job?.project_id &&
          (release.source_archive || files.some(name => /\.exe$/i.test(name))));
        const state = run.state === 'completed'
          ? simulated ? '模拟已完成' : product ? '已交付' :
              !release && job?.releases?.some(item=>item?.run_id===run.id) ? '交付记录版本未核对' : '流程已完成 · 未交付'
          : ({active:'执行中',stopped:'已停止'})[run.state] || '已归档';
        node.append(strong(title),small(state));
        node.append(el('p',version?.goal || '计划 v'+run.plan_version));
        if(release){
          if(release.git_commit) node.append(small((product ? '交付提交 ' : '记录提交 ')+release.git_commit.slice(0,12)));
          const label = simulated ? '查看本版模拟记录' : product ? '查看本版交付' : '查看本版记录';
          node.append(action(label,()=>{
            switchView('rooms','releases');
            rooms.showRelease(release);
          }));
        }
        row.append(node);
        if(children.has(run.id)) row.append(branch(run.id));
        list.append(row);
      }
      return list;
    }
    productGraph.append(branch(null));
  }
  showPane('chat');
  if (rooms) {
    const room = query.get('room');
    const initialView = ({conversations:'rooms',board:'board',product:'product',home:'home'})[query.get('view')];
    switchView(initialView && (initialView!=='home' || home) ? initialView : viewMode,
      ['releases','returns','handoff','steward','exchange'].includes(room) ? room : undefined);
  }

  function currentSpecReturn(job){
    const handoff=job?.spec_return, ref=job?.confirmation, project=existingProject();
    const spec=project?.specification;
    if(job?.stage!=='confirm' || job.status!=='gate' || job.gate!=='spec' || job.clarification ||
      !handoff || handoff.pending || handoff.revised_version || typeof handoff.question!=='string' ||
      !handoff.question.trim() || !job.project_id || project?.id!==job.project_id ||
      ref?.gate!=='spec' || ref.project_id!==job.project_id || !spec || spec.id!==ref.id ||
      spec.version!==ref.version || handoff.spec_id!==ref.id || handoff.version!==ref.version)return '';
    return handoff.question.trim();
  }

  function specReturnDraftKey(job){
    const question=currentSpecReturn(job);
    return question?JSON.stringify([job.id,job.project_id,job.confirmation.id,job.confirmation.version,
                                   job.spec_return.handoff_id,question]):'';
  }

  const offlineRevisionHelp='修改要求已保存，尚未应用到规格。离线演示不能自动修订；当前规格页仅供核对。';
  function offlineRevisionNeedsManualReview(job){
    const receipt=job?.spec_return, project=existingProject()?.id, spec=existingProject()?.specification;
    if(modelMode()!=='mock' || executionBackend?.()!=='api' || ['codex','codebuddy'].includes(job?.execution_backend) ||
       job?.status!=='failed' || job.stage!=='decisions' || job.run_id || job.project_id!==project ||
       job.error!=='方案退回意见已保存，请配置模型后重试，或在方案页修改。' ||
       receipt?.kind!=='revision' || receipt.pending!==true || receipt.revised_version || receipt.source_run ||
       !receipt.source_plan?.id || !Number.isSafeInteger(receipt.source_plan.version) ||
       spec?.status!=='confirmed' || spec.id!==receipt.spec_id || spec.version!==receipt.source_version)return false;
    const plan=visibleConfirmation('plan',project);
    return plan?.project_id===project && plan.id===receipt.source_plan.id && plan.version===receipt.source_plan.version;
  }
  function pendingQuestion(job){
    if(job?.status!=='gate' || job.gate!=='spec')return '';
    const issue = job.clarification?.questions?.[0];
    if(issue) return issue.question;
    if(job.spec_return) return currentSpecReturn(job);
    // Older servers expose the clarification in chat but omit the return record.
    if(!job.events?.some(e=>e.title==='主理人正在按任务分解意见修改方案'))return '';
    const last=job.messages?.filter(m=>m.role==='steward').at(-1)?.text || '';
    return /[？?]$/.test(last.trim()) ? last.split('\n').at(-1).trim() : '';
  }

  function focusSteward(){
    if(viewMode==='rooms') rooms?.channel('steward');
    else if(viewMode==='product') switchView(home ? 'home' : 'board');
    if(viewMode==='board') showPane('chat',true);
    input.focus();
  }
  function feedbackScope(job){
    return job ? JSON.stringify([job.id,job.stage,job.status,job.gate,job.run_id,
      job.confirmation?.id,job.confirmation?.version]) : '';
  }
  function actionFeedback(value, checkpoint=null){
    checkpointFeedbackScope=value && checkpoint ? feedbackScope(checkpoint) : '';
    actionStatus.textContent=value || '';
    actionStatus.hidden=!value;
  }
  function messageContent(value){
    alert.textContent=value || '';
    alert.hidden=!value;
    actionFeedback(value);
    if(value)notify(value);
  }
  function elapsed(seconds){
    const n=Math.max(0,Math.floor(seconds || 0)); return n<60?n+' 秒':Math.floor(n/60)+' 分 '+n%60+' 秒';
  }
  async function send(raw,command=null,takeover=false,settings=null,explicitClarificationConfirm=false){
    const state=clarificationState(selected);
    const userComposer=(!command || command==='ask') && !takeover;
    if(selected?.gate==='boundary'){
      if(command==='continue' || command==='retry'){focusSteward();return;}
      if(userComposer)command='answer_boundary';
    }
    if(!raw.trim())return;
    if(userComposer && selected?.id && staleApprovalDrafts.get(selected.id)===raw){
      return messageContent('这段确认是为旧版本写的，未提交。核对当前版本后，请点确认按钮，或重新输入确认。');
    }
    if(state && command==='continue' && !explicitClarificationConfirm){focusClarification();return;}
    if(state && !state.ref)return clarifyMessage('请重新读取当前方案，再提交。');
    if(!state && userComposer && (typedQuestion || typedReference)){
      return messageContent('原澄清已结束，草稿仍在。可以复制保留，清空输入框后再写一条新消息。');
    }
    const explicitReword=state && !state.interpretation && !command && /^更正\s+(OPEN-\d+)\s*[:：]\s*([\s\S]+)$/.exec(raw.trim());
    if(explicitReword && !answerDraftCurrent(state)){
      clarifyMessage('方案或问题已更新，草稿还在。请核对后再使用这段草稿。');return;
    }
    if(state && !command && !explicitReword){
      if(state.ready){
        clarifyMessage(state.textOnly?'本轮只记录文字。核对后可接受文字草案。':'用下方的「确认方案」按钮继续。输入消息不会启动任务。');
        focusClarification();return;
      }
      if(!state.question || !/^OPEN-\d+$/.test(state.question.id))return clarifyMessage('正在等当前问题，请稍候。');
      if(!answerDraftCurrent(state)){
        clarifyMessage('问题已更新，草稿还在。核对后再选择使用这段草稿。');return;
      }
      if(/^(?:先不|先等等|不清楚|暂不确定|不知道|暂缓|待确认|不确定|稍后|确认(?:方案|开工|并继续)?|同意(?:开工)?|继续|重试|跳过|开始(?:开发)?|通过|不要开始)[。！？?！! ]*$/.test(raw.trim()) ||
         /[?？]$/.test(raw.trim())){
        if(!state.job.clarification.active_question_id){
          clarifyMessage('可以先不答。请给出当前问题的具体规则，不会开始开发。');return;
        }
      }
    }
    if(!state && selected?.status==='gate' && selected.gate==='spec' &&
       selected.spec_return?.question && !currentSpecReturn(selected) && (!command || command==='continue')){
      messageContent('当前方案版本尚未同步，请重新读取后再回复。');return;
    }
    const returnKey=specReturnDraftKey(selected);
    if(!state && userComposer && ((returnKey && returnDraftRef!==returnKey) || (returnDraftRef && !returnKey))){
      messageContent(returnKey?'问题已经更新。请核对当前问题后再使用这段草稿。':
        '原问题已变化，草稿仍在。可以先复制保存，清空输入框后再开始新的消息。');
      return;
    }
    const needsAnswer=pendingQuestion(selected);
    if(!state && needsAnswer && (command==='continue' || (!command && /^(继续|确认|重试)[。！! ]*$/.test(raw.trim())))){
      messageContent(pendingQuestion(selected));input.focus();return;
    }
    let outgoing=raw;
    if(explicitReword){
      command='answer_clarification'; settings={issue_id:explicitReword[1]}; outgoing=explicitReword[2];
    }else if(!command && state && state.question){
      command=state.interpretation || state.job.clarification.active_question_id===state.question.id ? null : 'answer_clarification';
      settings={issue_id:state.question.id};
    }
    if(!state && !command && needsAnswer &&
       !/^(继续|确认|重试)$/.test(raw.trim()) && !/[?？]$/.test(raw.trim())) command='revise';
    if(busy || savingGates) return messageContent('上一条操作正在提交，请稍候。');
    if(!raw.trim())return;
    if (!state && needsModelForRealPlan(selected) && (command === 'retry' ||
        (userComposer && /^(?:重试|再试一次|重新尝试)[。！! ]*$/.test(raw.trim())))) {
      messageContent('尚未配置模型 API，未提交重试。保存配置后可再重试当前步骤。');
      openModelSettings();
      return;
    }
    if(selected && (command==='retry' || command==='continue' || /^(?:继续|开始|同意|确认|通过|确认继续|继续推进|继续未完成的?任务|继续剩余任务|继续派发|恢复运行)[。！! ]*$/.test(raw.trim()))
        && !canContinue()) return messageContent('请先回到对应栏目保存手动修改，再继续。');
    const maxBytes = limits()?.max_input_bytes;
    if (maxBytes && new TextEncoder().encode(raw.trim()).length > maxBytes) return messageContent('输入超过 '+maxBytes.toLocaleString()+' 字节（UTF-8）。');
    const project=takeover?existingProject():null;
    const currentConfirmation=selected?.confirmation;
    const visible=currentConfirmation ? visibleConfirmation(selected.gate,selected.project_id) : {};
    const checkpointAction = command === 'continue' || command === 'retry';
    if (checkpointAction && currentConfirmation && visible.id &&
        (visible.id!==currentConfirmation.id || visible.version!==currentConfirmation.version)) {
      return messageContent('当前查看的版本和待确认版本不同。请核对 v'+currentConfirmation.version+' 后再确认。');
    }
    const confirmation=currentConfirmation || {};
    const submittingSettings = !selected || takeover || command === 'redo';
    const gateResponse=checkpointAction || (selected?.status==='gate' && Boolean(currentConfirmation?.id));
    const scopeEpoch=conversationEpoch, scopeId=selected?.id, scopeProject=selected?.project_id;
    const currentScope=()=>conversationEpoch===scopeEpoch && selected?.id===scopeId && selected?.project_id===scopeProject;
    const newBrief=userComposer && !scopeId;
    if(newBrief && uncertainCreate){
      uncertainStatus.textContent='提交结果未知，项目可能已经建立。草稿仍在。请先核对历史对话，不要重复发送。';
      return;
    }
    const workspaceAtSend=existingProject()?.id, pickerAtSend=pickerNavigationEpoch?.();
    const currentCreateScope=()=>currentScope() && existingProject()?.id===workspaceAtSend && pickerNavigationEpoch?.()===pickerAtSend;
    busy=true; messageContent('');
    if(state)clarifyMessage('');
    if (checkpointAction) actionFeedback('正在提交「'+raw+'」…');
    render();
    try {
      const value=takeover
        ? await post('/workspace/steward',{project_id:project?.id,settings:cfg})
        : selected ? await post('/workspace/steward/'+selected.id+'/chat',{message:outgoing,command,settings,confirmation})
        : await post('/workspace/steward',{markdown:raw,settings:{...cfg,discussion_mode:'poker'}});
      if(newBrief && !currentCreateScope()){
        // The original create can still succeed. Refresh its history entry, not the active draft or workspace.
        void loadHistory({quiet:true});
        return;
      }
      if((gateResponse || (scopeId && userComposer)) && !currentScope())return;
      if(command==='generate_text_draft' && selected?.id!==state?.job.id)return;
      if(userComposer && state && selected?.id===state.job.id && value.id===state.job.id &&
         referenceKey(clarificationState(selected))===referenceKey(state) && input.value===raw) {
        const nextState=clarificationState(value), preview=previewOf(nextState);
        if(value.clarification?.last_exchange?.status==='preview' &&
           referenceKey(nextState)===referenceKey(state) && questionKey(nextState)===questionKey(state) &&
           preview?.issue_id===state.question?.id){
          sentClarificationPreview={previewId:preview.id,scope:questionKey(state),reference:referenceKey(state),raw};
        }
      }
      remember(value.id); selected=value; refreshFailed=false;
      if (submittingSettings) displaySettings(value.settings);
      if(command && ['continue','retry','pause'].includes(command)){
        const note=value.messages?.at(-1);
        const feedback=value.failure?.title || value.error || (note?.role==='steward' ? note.text : statuses[value.status]);
        if(value.error)actionFeedback(feedback);
        else if(['completed','cancelled'].includes(value.status))actionFeedback('');
        else actionFeedback(feedback,value);
        notify(feedback);
      }
      const exchange=value.clarification?.last_exchange;
      const applied=exchange?.applied;
      if(userComposer && command===null && state?.interpretation==='manual' &&
         exchange?.status==='needs_answer' && applied===false)
        clarifyMessage('这条聊天消息没有写入方案。要回答本题，请点「回答当前问题」。');
      if(userComposer && command===null && state?.interpretation==='project' &&
         exchange?.status==='needs_answer' && applied===false)
        clarifyMessage('这条消息未保存为答复。可说明具体做法，或先保留未决。');
      if(raw===input.value && (!state || userComposer && applied!==false)){input.value='';clearAnswerDraftBinding();returnDraftRef='';}
      loadHistory();
      return value;
    }catch(err){
      if(newBrief && err.submissionOutcomeUnknown){
        uncertainCreate=true;
        if(!currentCreateScope())return;
        uncertainStatus.textContent='提交结果未知，项目可能已经建立。草稿仍在。请先核对历史对话，不要重复发送。';
        return;
      }
      if(newBrief && !currentCreateScope())return;
      const rejectedDraft=currentScope() ? input.value : messageDrafts.get(scopeId);
      if(userComposer && scopeId && currentConfirmation?.id && rejectedDraft===raw &&
         err.message==='待确认版本已变化。请查看最新版本，并重新确认。')staleApprovalDrafts.set(scopeId,raw);
      if((gateResponse || (scopeId && userComposer)) && !currentScope())return;
      if(command==='apply_spec_edit')throw err;
      if(command==='generate_text_draft' && selected?.id!==state?.job.id)return;
      if(state)clarifyMessage(err.message); else messageContent(err.message);
    }
    finally{busy=false; render();}
  }
  function openSpecEdit(projectId) {
    if (selected?.project_id !== projectId) return messageContent('请先打开这个项目的主理人对话。');
    const jobId = selected.id;
    return editSpec(projectId, changes => {
      if (selected?.id !== jobId) throw new Error('当前项目已切换。请重新打开原项目后再应用草稿。');
      return send('应用手动修改后的方案', 'apply_spec_edit', false, {project_id:projectId,...changes});
    });
  }
  async function restart(){
    if(!selected || busy) return;
    if(['running','pausing'].includes(selected.status)){messageContent('先在对话中暂停，再用这些设置重跑。');return;}
    await send('按高级设置重新运行','redo',false,cfg);
  }
  async function updateGates() {
    if (!selected || savingGates) return;
    const id = selected.id;
    const previous = selected.settings.gates;
    savingGates = true;
    render();
    try {
      const updated = await post('/workspace/steward/' + id + '/gates', {gates:cfg.gates});
      if (selected?.id === id) {
        selected = updated;
        cfg.gates = updated.settings.gates;
      }
    } catch (error) {
      if (selected?.id === id) {
        cfg.gates = previous;
        messageContent(error.message);
      }
    } finally {
      savingGates = false;
      render();
    }
  }
  function displaySettings(settings) {
    Object.assign(cfg, settings);
    groupCount.value = cfg.group_count;
    raceParallel.value = cfg.race_parallel;
    parallel.value = cfg.parallel;
    type.value = cfg.mode;
    pref.value = cfg.guidance;
    promptFields.forEach((field, index) => { field.value = cfg.prompts[index] || ''; });
  }

  let selection = 0;
  async function select(id, current = () => true, quiet = false) {
    const request = ++selection;
    try {
      const data = await get('/workspace/steward/' + id);
      if (request !== selection || busy || savingGates || !current()) return;
      switchDraft(id);
      selected = data;
      refreshFailed = false;
      messageContent('');
      remember(id);
      displaySettings(data.settings);
      render();
      return true;
    } catch (error) {
      if (request === selection && current()) {
        if(!quiet)messageContent(error.message);
        syncHistorySelection(selected,true);
      }
      return false;
    }
  }
  async function submitDiscussion(id, payload) {
    if (busy || savingGates) throw new Error('正在同步，请稍后提交。');
    busy = true;
    try {
      const value = await post('/workspace/steward/' + id + '/discussion', payload);
      if (selected?.id === id) selected = value;
      return value;
    } finally {
      busy = false;
      render();
    }
  }
  async function startFromDrafts() {
    const project = existingProject();
    if (busy || savingGates || !project || (project.drafts || []).length < 2) return;
    busy = true;
    messageContent('');
    render();
    try {
      const value = await post('/workspace/steward', {source_project_id: project.id,
        settings: {discussion_mode: 'poker', gates: [...cfg.gates]}});
      switchDraft(value.id);
      remember(value.id);
      selected = value;
      displaySettings(value.settings);
      refreshFailed = false;
      loadHistory();
    } catch (error) {
      messageContent(error.message);
    } finally {
      busy = false;
      render();
    }
  }
  function historyLabel(item, fallbackTitle = '') {
    const stateLabel = item.status === 'completed' ?
      (item.summary?.mode || item.execution_mode) === 'mock' ? '模拟完成' : '流程完成' :
      statuses[item.status] || item.status || '状态未记录';
    return [item.id?.slice(0,6), stateLabel,
      item.title || fallbackTitle || '未命名对话'].filter(Boolean).join(' · ');
  }
  let renderedHistoryId = '';
  function syncHistorySelection(item, reset = false) {
    if (item?.id) {
      let option = Array.from(historyPicker.options).find(entry => entry.value === item.id);
      // The selected job has fresher status than the fetched index. Update its option in place
      // so a polling refresh does not reset the picker or write to the server.
      const label = historyLabel(item,history.find(entry=>entry.id===item.id)?.title);
      if (!option) {
        option = el('option',label);
        option.value = item.id;
        historyPicker.append(option);
      } else if (option.textContent !== label) option.textContent = label;
    }
    const value = item?.id || '';
    if ((reset || value !== renderedHistoryId) && historyPicker.value !== value) historyPicker.value = value;
    const current = historyPicker.selectedOptions[0];
    if (current?.value) historyPicker.title = current.textContent;
    else historyPicker.removeAttribute('title');
    renderedHistoryId = value;
  }
  let historyRead=0;
  async function loadHistory({quiet=false}={}){
    const request=++historyRead;
    try{
      const index=await get('/workspace/steward');
      if(request!==historyRead)return;
      history=index.items;
      canReplan=index.team_plan===true;
      const empty=el('option','历史对话');empty.value=''; historyPicker.replaceChildren(empty);
      for(const item of history){
        const option=el('option',historyLabel(item));option.value=item.id;historyPicker.append(option);
      }
      syncHistorySelection(selected,true);
      if(!quiet)render();
      return true;
    }catch(err){if(!quiet && request===historyRead)messageContent(err.message);
      return false;
    }
  }
  function isCompletedMock(job) {
    return job?.status === 'completed' && job.stage === 'delivery' && job.summary?.mode === 'mock' &&
      !!job.run_id && job.runs?.some(run => run.id === job.run_id && run.state === 'completed');
  }
  function needsModelForRealPlan(job) {
    return job?.status==='failed' && job.stage==='plan' && job.settings?.mode==='real' &&
      (job.failure?.failure_code==='REAL_MODEL_REQUIRED' ||
        (!job.failure?.failure_code && job.error==='你选择了真实开发，请配置模型 API，然后对主理人说「重试」。')) &&
      modelMode()!=='model' && !['codex','codebuddy'].includes(executionBackend?.());
  }
  function mockExeDeliveryBlocked(job) {
    return job?.status === 'failed' && job.stage === 'delivery' && job.summary?.mode === 'mock' &&
      job.failure?.failure_code === 'DELIVERY_TARGET_MISSING' && !!job.run_id &&
      job.runs?.some(run => run.id === job.run_id && run.state === 'completed') &&
      !job.releases?.some(release => release.run_id === job.run_id);
  }
  function finishedWithoutArchive(job) {
    return job?.status === 'completed' && job.stage === 'delivery' && job.summary?.mode === 'real' &&
      job.delivery === null && Array.isArray(job.releases) && !currentDeliveryFor(job) &&
      typeof job.run_id === 'string' && !!job.run_id &&
      job.runs?.some(run=>run.id === job.run_id && run.state === 'completed');
  }
  function displayMessages(job) {
    const messages = job?.messages;

    if(job?.clarification || job?.events?.some(e=>e.title==='自动处理已停在人工澄清')){
      const active=clarificationState(job)?.question;
      return (messages || []).flatMap(item=>{
        if(item.role!=='steward')return [item];
        // Project only server-generated clarification receipts, never user messages.
        const saved=/^已(?:保存|更正) OPEN-\d+ 的答复。\n/.test(item.text);
        const remainder=item.text.replace(/^已(?:保存|更正) OPEN-\d+ 的答复。\n/,'')
          .replace('；更正已答项时可写「更正 OPEN-01：新的答复」。','。如需修改，可打开下方已答问题。');
        const next=/(?:^|\n)还有 \d+ 项待确认，不会开始开发。\n(OPEN-\d+) · ([\s\S]+)$/.exec(remainder);
        if(!next)return [{...item,text:(saved?'答复已保存。\n':'')+remainder}];
        const explain=remainder.slice(0,next.index);
        const text=[saved?'答复已保存。':'',explain,
          active?.id===next[1] && active.question===next[2] ? '' : next[2]].filter(Boolean).join('\n');
        return text?[{...item,text}]:[];
      });
    }
    const simulated = isCompletedMock(job) && !job.delivery?.git_branch &&
      !job.delivery?.git_commit && !job.delivery?.source_archive;
    const missingArchive = finishedWithoutArchive(job);
    if (!simulated && !missingArchive) return messages;
    const marker = job.events?.at(-1);
    if (marker?.stage !== 'delivery' || marker.title !== '整理最终交付清单' ||
        !Number.isFinite(marker.time) || marker.time !== job.activity_at) return messages;
    const legacy = missingArchive ?
      '本轮已经交付。真实代码保存在目标 Git 仓库的任务分支。 可以告诉我要改哪里，我会创建下一轮。' :
      '本轮已经交付。本轮为模拟执行，没有生成真实源代码。 可以告诉我要改哪里，我会创建下一轮。';
    const index = messages?.findIndex(item => item.role === 'steward' && item.text === legacy &&
      Number.isFinite(item.time) && item.time >= marker.time) ?? -1;
    if (index < 0) return messages;
    // Project only the old system receipt into the browser UI, never into saved conversation or API data.
    return messages.map((item,i) => i === index
      ? {...item, text:missingArchive ?
        '本轮流程已完成，但未生成交付包。仓库中的代码不等于产物已验收。' :
        '本轮模拟流程已完成，未生成真实源码。可以查看本轮运行记录，或告诉我要改哪里。'}
      : item);
  }
  const cliRecognitionReads = new Map();
  let cliRecognitionSerial = 0;
  function cliRecognitionContext(job) {
    if (job?.stage !== 'plan' || job.status !== 'failed' ||
        job.failure?.failure_code !== 'QA_CLI_PLAN_NOT_READY' ||
        !Array.isArray(job.failure.reasons) ||
        !job.failure.reasons.includes('current_confirmed_single_channel_unproven')) return null;
    const version = job.summary?.version, pid = job.project_id;
    const decisions = job.summary?.decisions;
    if (!Number.isInteger(version) || version !== job.restart?.spec_version ||
        typeof job.id !== 'string' || typeof pid !== 'string' || !/^[a-f0-9]{32}$/.test(pid) ||
        !Array.isArray(decisions) || !decisions.length || decisions.some(d=>
          !d || typeof d.scope!=='string' || typeof d.choice!=='string' || typeof d.reason!=='string')) return {};
    const snapshot = JSON.stringify(decisions.map(({scope,choice,reason})=>[scope,choice,reason]));
    return {pid,version,snapshot,key:JSON.stringify([job.id,pid,version,snapshot])};
  }
  function cliRecognition(job) {
    const ctx=cliRecognitionContext(job);
    if (!ctx || !ctx.key) return ctx ? {tag:'unbound'} : null;
    const {key,pid,version,snapshot}=ctx;
    if (!cliRecognitionReads.has(key)) {
      if (cliRecognitionReads.size>=24) cliRecognitionReads.delete(cliRecognitionReads.keys().next().value);
      const serial=++cliRecognitionSerial;
      const reading={tag:'reading-'+serial};
      cliRecognitionReads.set(key,reading);
      // Read the authoritative snapshot, never infer an input type from the prose.
      let timeout;
      void Promise.race([
        Promise.resolve().then(()=>get('/workspace/projects/'+pid)),
        new Promise(resolve=>{ timeout=setTimeout(resolve,5000); }),
      ]).then(data=>{
        const review=data?.review, spec=review?.specification;
        if (cliRecognitionReads.get(key)!==reading || review?.id!==pid ||
            spec?.status!=='confirmed' || spec.version!==version ||
            typeof spec.id!=='string' || !Array.isArray(spec.decisions) ||
            JSON.stringify(spec.decisions.map(d=>[d?.scope,d?.choice,d?.reason]))!==snapshot) return;
        const decisions=spec.decisions.filter(d=>
          /^(?:命令行输入|正式输入(?:方式)?|输入通道(?:与格式)?|输入方式|输入与输出|输入与错误)$/.test(d.scope) &&
          typeof d.id==='string');
        if (!decisions.length) return;
        cliRecognitionReads.set(key,{tag:'matched-'+serial,version,id:spec.id,decisions});
        if (cliRecognitionContext(selected)?.key===key) render();
      }).catch(()=>{}).finally(()=>clearTimeout(timeout));
    }
    return cliRecognitionReads.get(key);
  }
  const htmlPlanReads = new Map();
  function htmlWarningContext(job) {
    const ref=job?.confirmation, t=job?.summary?.tasks, brief=job?.markdown;
    if (job?.status!=='gate' || job.stage!=='start' || job.gate!=='plan' ||
        ref?.gate!=='plan' || ref.project_id!==job.project_id ||
        !/^[a-f0-9]{32}$/.test(job.project_id) ||
        !Number.isInteger(ref.version) || typeof ref.id!=='string' ||
        typeof brief!=='string' || !Array.isArray(t) || !t.length ||
        t.some(x=>!x || typeof x.id!=='string' || !Array.isArray(x.outputs)) ||
        job.summary.plan_version!==ref.version || !Number.isInteger(job.summary.version)) return null;
    const first=brief.trim().split(/[。！？\n]/)[0];
    // Deliberately an opt-in phrase family, not a delivery/profile classifier.
    if (!/^(?:请)?(?:给[^，。]{1,24})?(?:做|制作|开发|编写)(?:一个|个)?(?:可直接打开的)?离线(?:的)?\s*(?:单页\s*)?HTML(?:\s|网页|页面|[\u4e00-\u9fff])/i.test(first) ||
        /不要|不做|不必|无需(?:做|制作|提供)|不(?:用|需要)\s*(?:离线\s*)?(?:HTML|网页)|不是|而非|参考|替代|可选|或者|二选一|也可(?:以)?(?:改|做|用|交付)|待(?:确认|定)|["“”「」`]/i.test(brief)) return null;
    return {ref, first, brief, track:t.map(x=>[x.id,x.outputs]), specVersion:job.summary.version};
  }
  function htmlPlanWarning(job) {
    const c=htmlWarningContext(job);
    if (!c) return false;
    const key=JSON.stringify([job.id,c]);
    if (!htmlPlanReads.has(key)) {
      if (htmlPlanReads.size>=16) htmlPlanReads.delete(htmlPlanReads.keys().next().value);
      const entry={warn:false}; htmlPlanReads.set(key,entry);
      let timer;
      void Promise.race([Promise.resolve().then(()=>get('/workspace/projects/'+c.ref.project_id)),
        new Promise(resolve=>{timer=setTimeout(resolve,4500);})]).then(data=>{
        if (htmlPlanReads.get(key)!==entry) return;
        const r=data?.review, s=r?.specification, p=data?.planning?.plan, q=r?.requirement;
        if (r?.id!==c.ref.project_id || q?.markdown!==c.brief || s?.status!=='confirmed' ||
            r.latest_version!==s.version || s.version!==c.specVersion ||
            s.requirement_ref?.id!==q.id || s.requirement_ref?.version!==q.version ||
            p?.id!==c.ref.id || p.version!==c.ref.version || p.spec_ref?.id!==s.id ||
            p.spec_ref?.version!==s.version || !Array.isArray(p.tasks) ||
            !Array.isArray(s.decisions) || !s.decisions.some(d=>typeof d?.choice==='string' && d.choice.includes(c.first)) ||
            s.decisions.some(d=>typeof d?.choice!=='string' || /(?:不要求|无需提供|不做|不使用|只作参考|仅供参考|可选).{0,12}(?:HTML|网页)|(?:HTML|网页).{0,12}(?:可选|待定|不交付|仅作参考)/i.test(d.choice))) return;
        const safePath=x=>typeof x==='string' && x.length>0 && !/^(?:\/|[a-z]:)|(?:^|\/)\.\.(?:\/|$)|\\/i.test(x);
        if (p.tasks.some(t=>!t || !Array.isArray(t.write_paths) || !Array.isArray(t.outputs) ||
            t.write_paths.some(x=>!safePath(x)) || t.outputs.some(o=>!safePath(o?.path) || !t.write_paths.includes(o.path))) ||
            JSON.stringify(p.tasks.map(t=>[t.id,t.write_paths]))!==JSON.stringify(c.track)) return;
        if (p.tasks.some(t=>[...t.write_paths,...t.outputs.map(o=>o.path)].some(x=>/\.html?$/i.test(x)))) return;
        entry.warn=true;
        const now=htmlWarningContext(selected);
        if (now && JSON.stringify([selected.id,now])===key) render();
      }).catch(()=>{}).finally(()=>clearTimeout(timer));
    }
    return htmlPlanReads.get(key)?.warn===true;
  }
  function render(){
    const s=selected;
    if(!s && !gatesCustomized)cfg.gates=initialGates();
    if(viewMode==='run' && (!s?.run_id || runDesk?.jobId()!==s.id))switchView('home');
    runButton.hidden=!(runDesk && s?.run_id && s?.project_id);
    syncHistorySelection(s);
    const planScope=planStatusScope(s);
    planStatusButton.hidden=!planScope;
    if(planStatusDialog && planStatusDialog.scope.key!==planScope?.key){
      const previous=planStatusDialog;
      planStatusDialog=null;
      previous.controller?.abort();
      previous.modal.dismiss();
    }
    const repository=s?.project_id?s.target?.repo:cfg.directory;
    const delivery=s?.project_id?s.target?.delivery_directory:cfg.delivery_directory;
    const locations=s?.project_id
      ? ['代码仓库 '+(repository || '未选择'),'交付目录 '+(delivery || '未选择')]
      : [repository && '本项目拟用仓库 '+repository,delivery && '本项目拟用交付目录 '+delivery].filter(Boolean);
    const locationKey=locations.join('\n');
    if(locationSummary.dataset.paths!==locationKey){
      locationSummary.dataset.paths=locationKey;
      locationSummary.open=false;
      locationSummary.replaceChildren(el('summary','代码与交付位置'),...locations.map(small));
      locationSummary.hidden=!locations.length;
    }
    input.placeholder=clarificationState(s)?(s.clarification.interpretation==='manual'?'写下消息或本题答复…':'在这里回答当前问题…'):pendingQuestion(s)?'回复你的选择，主理人将据此修订方案':
      s?'向主理人提问，或说明需要修改的地方…':'描述想做的程序、使用场景和验收标准…';
    const handoff=s?.spec_return;
    const question=pendingQuestion(s);
    const currentReturn=currentSpecReturn(s);
    const clarification=clarificationState(s);
    const pastReturn=s?.events?.filter(e=>['编排复核已退回方案','任务分解已将具体问题交回方案主理人'].includes(e.title)).at(-1);
    const chatReturn=s?.messages?.filter(m=>m.role==='steward' && m.text.startsWith('编排时发现方案需要取舍：')).at(-1);
    const reason=handoff?.reason || pastReturn?.detail || chatReturn?.text;
    const signature=JSON.stringify([s?.id,handoff,reason,question,!!clarification,currentReturn]);
    if(signature!==displayedReturn){
      displayedReturn=signature;
      const inheritance=handoff?.kind==='inheritance';
      const revision=inheritance || ['revision','manual_revision'].includes(handoff?.kind);
      const returnedTitle=s?.clarification?(clarification?.textOnly?'文字草案 · 澄清':'开工前澄清'):inheritance?'沿用已确认方案':revision?'本项目迭代':'任务分解退回方案';
      hasReturn.hidden=!!clarification || Boolean(currentReturn) || (!reason && !question);
      returnLabel.textContent=returnedTitle+(handoff?.revised_version?(inheritance?' · 已生成草稿 v':' · 已修订为 v')+handoff.revised_version:' · '+(question?'等待答复':'已记录具体问题'));
      returnCard.hidden=hasReturn.hidden;
      returnCard.replaceChildren();
      if(!clarification && (reason || question)){
        const from=handoff?.source_version ? ' · 原方案 v'+handoff.source_version : '';
        returnCard.append(strong(returnedTitle+from),small(question || reason));
        if(handoff?.revised_version){
          returnCard.append(strong((inheritance?'已生成草稿 v':'已修订为方案 v')+handoff.revised_version));
          for(const change of handoff.changes || []) returnCard.append(small(change));
        }else if(question){
          if(reason && reason!==question){const details=el('details');details.append(el('summary',revision?'查看原始修改要求':'查看编排退回原文'),small(reason));returnCard.append(details);}
        }else{
          returnCard.append(small(handoff?.pending?'已交给主理人修订。':
            handoff?'等待修改方案。':'历史退回记录 · 这次记录没有关联的修订回执。'));
        }
      }
    }
    const fingerprint=JSON.stringify([s?.id,s?.project_id,s?.stage,s?.status,s?.gate,s?.settings.gates,s?.run_id,clarification?.ref?.version,s?.spec_return?s.confirmation?.id:null,s?.spec_return?s.confirmation?.version:null]);
    if(fingerprint!==jobFingerprint){
      jobFingerprint=fingerprint;
      queueMicrotask(()=>onJobChange?.());
    }
    const earlyIntake=clarification?.preGroups || s?.stage==='intake' ||
      s?.events?.some(e=>e.title==='前置澄清已核对，未确认后续方案或开工');
    const visiblePhases=earlyIntake?[['intake','前置澄清'],...phases]:phases;
    const activePhase=clarification?.preGroups?'intake':s?.stage;
    const index=s?visiblePhases.findIndex(([key])=>key===activePhase):-1;
    const firstMessage=s?.messages?.find(message=>message.role==='user')?.text || '';
    const projectName=firstMessage.match(/^#{1,3}\s+([^\n]+)/)?.[1].trim() ||
      s?.title || history.find(item=>item.id===s?.id)?.title || firstMessage.split('\n')[0].trim();
    const branchOrigin=s?.discussion?.parent?.version;
    const branchSuffix=' · 从 v'+branchOrigin;
    projectTitle.textContent=branchOrigin && !projectName.includes(branchSuffix)
      ? (projectName || '方案分支')+branchSuffix+' 分出'
      : projectName || (s?'当前项目':'新项目');
    projectTitle.title=projectTitle.textContent;
    workflowLink.hidden=!s?.project_id || !['plan','start','develop','delivery'].includes(s.stage);
    workflowLink.textContent=s?.run_id?'开发工作流':'任务分解与编排';
    const nextOverviewKey=JSON.stringify([index,s?.id,s?.status,s?.stage,executionBackend?.()]);
    if(overviewKey!==nextOverviewKey){
      overviewKey=nextOverviewKey;
      const strip=el('ol');
      strip.setAttribute('aria-label','项目流程');
      visiblePhases.forEach(([key,label],phaseIndex)=>{
        const phase=el('li');
        if(s?.id && ['codex','codebuddy'].includes((s.execution_backend || executionBackend?.())) && window.openWorkflowCliNode){
          const node=el('button',label,'hover:underline focus:underline text-inherit');
          node.type='button';
          node.title='查看该阶段的 CLI 提示词与日志';
          node.onclick=()=>openNodeActivity(key);
          phase.append(node);
        } else phase.textContent=label;
        if(key===activePhase && s.status!=='completed'){
          phase.dataset.state=s.status;
          phase.setAttribute('aria-current','step');
        }else if(s?.status==='completed' || phaseIndex<index){
          phase.dataset.state='done';
        }
        strip.append(phase);
      });
      overview.replaceChildren(strip);
    }
    // Render the current workflow checkpoint, never infer delivery from the planning activity.
    const gateRef=s?.confirmation;
    const pendingPlan=s?.status==='gate' && s.stage==='start' && s.gate==='plan' &&
      s.run_id===null && gateRef?.gate==='plan' &&
      /^[a-f0-9]{32}$/.test(s.project_id || '') && gateRef.project_id===s.project_id &&
      /^PLAN-[A-Za-z0-9_-]{1,64}$/.test(gateRef.id || '') &&
      Number.isSafeInteger(gateRef.version) && gateRef.version>0 && s.summary.plan_version===gateRef.version &&
      Number.isSafeInteger(s.summary.version) && s.summary.version>0 &&
      s.restart?.spec_version===s.summary.version && s.restart?.can_replan===true;
    const pendingRealPlan=pendingPlan && s.summary?.mode==='real';
    const pendingMockPlan=pendingPlan && s.summary?.mode==='mock' && s.settings?.mode==='mock';
    const currentRelease=currentDeliveryFor(s);
    const clarificationCount=s?.clarification?.questions?.length || 0;
    const outcome=s?.execution_policy==='outcome-v1';
    const issue=outcome && s.status==='failed' && s.failure?.title ? s.failure : null;
    const current=issue?.title || (clarification?.textOnly?(clarification.accepted?'文字草案已接受 · 不开工':
      clarificationCount?'文字草案 · 还有 '+clarificationCount+' 项待确认':'只核对文字草案 · 不开工') :
      clarificationCount ? '开工前澄清 · 还有 '+clarificationCount+' 项待确认' :
      s?.clarification?.ready ? (clarification?.preGroups?'前置澄清 · 等你确认进入讨论':'澄清已答完 · 待确认方案') :
      s?.execution_policy==='outcome-v1' && s.gate==='spec' ? '请确认产品方案 · v'+s.confirmation?.version :
      s?.gate==='boundary' ? '小组有一项产品问题需要你决定' :
      s?.waiting_for_verification ? '等待人工验收 · '+s.waiting_for_verification :
      s?.waiting_for_dispatch ? '等待手动派发' :
      pendingRealPlan ? '本版工作流待确认 · 尚未开工' :
      pendingMockPlan ? '模拟工作流待确认 · 尚未运行' :
      s?.status==='completed' && s.summary?.mode==='mock' ? '模拟流程完成 · 未生成真实源码' :
      currentRelease ? '已交付 · 可查看交付包' :
      currentBindingUnavailable(s) ? '交付记录版本未核对 · 暂不提供下载' :
      finishedWithoutArchive(s) ? '流程已完成 · 未生成交付包' :
      s ? (statuses[s.status] || s.status) + ' · ' +
        (/LangGraph|AutoGen/.test(s.activity||'') ? (phases[index]?.[1]||'正在衔接上一步') : s.activity || phases[index]?.[1]) :
      busy ? '正在交接给主理人' : '等待你的需求');
    let duration='';
    if(s?.status==='running'){
      duration='当前步骤已用 '+elapsed(Date.now()/1000-s.activity_at);
      if(s.timeout) duration+=' · 单次模型请求超时设置 '+s.timeout+' 秒';
      if(s.execution?.estimated_seconds>0)duration+=' · 按排期预计剩余约 '+elapsed(s.execution.estimated_seconds);
    }
    if(checkpointFeedbackScope && checkpointFeedbackScope!==feedbackScope(s))actionFeedback('');
    root.dataset.runStatus=s?.status || (busy ? 'submitting' : 'idle');
    progress.dataset.hasNotice=String(!!(s || busy || locations.length || actionStatus.textContent || refreshFailed));
    const mainText=current+(refreshFailed?' · 暂时无法同步':'');
    const contractReadError = /^([A-Z]+\d+(?:\.\d+)?)\s*[：:]\s*'format'\s*$/.exec(s?.error || '');
    // The steward records restart pauses separately from manual and verification pauses.
    const restartPaused = s?.status === 'paused' && s.activity === '服务重启，等待从上次检查点继续。';
    const restartHelp = restartPaused ? (s.stage === 'develop' && s.run_id
      ? '不会自动派发。点击「继续运行」将续跑当前运行，不会新建一轮。已完成任务保留；中断的尝试可能记为「租约到期」，不代表任务本身失败。'
      : '不会自动推进。点击「继续运行」可从当前检查点续跑。') : '';
    const mockExeBlocked = mockExeDeliveryBlocked(s);
    const mockExeHelp = mockExeBlocked ?
      '模拟任务已完成，但没有生成 EXE。选择交付目录或重试不会改变本轮的模拟模式。如果需要 EXE，请另开真实开发流程，配置 Windows 构建环境和交付目录。' : '';
    const offlineSavedRevision=offlineRevisionNeedsManualReview(s);
    const explanation=issue?.guidance || (offlineSavedRevision?offlineRevisionHelp:'') || mockExeHelp || (contractReadError ? contractReadError[1] + ' 在读取上游交接文档时中断。打开失败任务可以查看原因、提交修复并复验。' : s?.error) || restartHelp || (s?.waiting_for_verification
      ? '在开发流程工作台打开该任务，记录实测结果后审批。'
      : s?.waiting_for_dispatch ? '请点击右上角「单轮推进」。'
      : s?.gate==='discussion' ? '在版本图中打开当前版本，查看待议事项或补充建议。'
      : clarification?'请在对话中逐项作答并核对。':question?'在主理人对话中回复你的选择，主理人会修订方案。':
        pendingRealPlan?'等待确认工作流 v'+gateRef.version+'。本版仍是计划，不是交付物。':
        s?.gate==='boundary'?'在对话中回答这条反问。答复会交回相关小组，产品方案仍需单独确认。':
        pendingMockPlan?'先核对模拟计划 v'+gateRef.version+'。确认后只运行离线模拟，不生成真实交付物。':s?.status==='gate'?'等待确认'+gateLabels[s.gate]+
        (s.confirmation?' v'+s.confirmation.version:'')+'。可以确认，或在对话里说要改哪里。':duration);
    const htmlNotice = htmlPlanWarning(s);
    const profileHint = viewportProfileHint(s);
    const cliDiagnostic = cliRecognition(s);
    const cliDiagnosticKey = cliDiagnostic?.tag || '';
    if(activity.dataset.raw!==(issue?s.error:'') || activity.dataset.title!==mainText || activity.dataset.detail!==explanation ||
       activity.dataset.profileHint!==profileHint || activity.dataset.cliDiagnostic!==cliDiagnosticKey || activity.dataset.htmlNotice!==String(htmlNotice)){
      const earlierDetails=activity.querySelector('[data-cli-recognition-notice] details');
      const keepOpen=activity.dataset.cliDiagnostic===cliDiagnosticKey && earlierDetails?.open;
      activity.dataset.title=mainText;
      activity.dataset.raw=issue?s.error:'';
      activity.dataset.detail=explanation;
      activity.dataset.profileHint=profileHint;
      activity.dataset.cliDiagnostic=cliDiagnosticKey;
      activity.dataset.htmlNotice=String(htmlNotice);
      activity.replaceChildren(strong(mainText));
      if (htmlNotice) {
        const note=el('p','计划没有列出 HTML 交付文件，请核对后再确认。','text-xs text-amber-900 font-semibold leading-relaxed');
        note.dataset.htmlPlanNotice='';
        activity.append(note);
      }
      if(explanation){
        if(s?.error && explanation.length>165){
          activity.append(small(explanation.slice(0,165)+'…'));
          const details=el('details');
          details.append(el('summary','查看完整原因'),small(explanation));
          activity.append(details);
        }else activity.append(small(explanation));
        if(issue && s.error){
          const raw=el('details',null,'ow-original');
          raw.append(el('summary','查看原始错误'),small(s.error));
          activity.append(raw);
        }
      }
      if (profileHint) {
        const note = small(profileHint);
        note.dataset.viewportProfileHint = '';
        activity.append(note);
      }
      if (cliDiagnostic) {
        const note=el('div',null,'space-y-1 break-words');
        note.dataset.cliRecognitionNotice='';
        note.append(strong('隔离验收未识别'),small('核对未通过，不等于用户没有说明输入方式。没有批准开工。'));
        if (cliDiagnostic.decisions) {
          const details=el('details');
          details.open=!!keepOpen;
          details.append(el('summary','这次核对使用的输入约定 · '+cliDiagnostic.id+' v'+cliDiagnostic.version));
          for (const d of cliDiagnostic.decisions) details.append(small(d.id+' · '+d.choice));
          note.append(details);
        }
        activity.append(note);
      }
    }
    const stageLabel = s?.stage === 'plan' ? '任务分解与编排' :
      s?.stage === 'race' ? '各组独立出案' : phases[index]?.[1] || '准备中';
    let indicator=s? '第 '+s.phase+' 轮 · '+stageLabel :
      (executionBackend?.()==='codex'?'Codex CLI 已配置':executionBackend?.()==='codebuddy'?'CodeBuddy CLI 已配置 · 可直接交给主理人':
        modelMode()==='model'?'已配置模型 · 讨论可能调用已配置模型':
        modelMode()==='mock'?'未配置模型 API · 可先跑离线演示':'正在确认模型配置');
    if(s?.stage==='race' && s.groups.length){
      const racing=s.groups.filter(g=>g.status==='running').length;
      indicator+=' · '+s.groups.filter(g=>g.finished).length+'/'+s.groups.length+' 组交案';
      if(racing)indicator+=' · '+racing+' 组正在并发出案';
    }
    if(s?.execution)indicator+=' · '+s.execution.done+'/'+s.execution.total+' 项任务完成';
    const running=(s?.execution?.running || []).map(t=>t.id+' · '+t.step);
    if(s?.stage==='race')running.push(...s.groups.filter(g=>g.status==='running' || g.status==='failed').map(g=>g.step));
    if(taskList.textContent!==indicator+running.join('')) taskList.replaceChildren(small(indicator),...running.map(small));
    const fontFailure=['REQUIRED_FONT_ASSETS_MISSING','REQUIRED_FONT_BASELINE_NO_REPO'].includes(s?.failure?.failure_code);
    const locationBlocked=s?.stage==='plan' && (['PROJECT_LOCATION_REQUIRED','PROJECT_REPOSITORY_CONFLICT'].includes(s.failure?.failure_code) ||
      s.error?.includes('Git 仓库已绑定另一个项目'));
    // The previous run's summary does not determine how a newly submitted revision will execute.
    const offlineRevision = modelMode()==='mock' && executionBackend?.()==='api' &&
      (s?.settings?.mode==='mock' || (s?.settings?.mode==='auto' && s.target && !repository));
    const waitingForModel=needsModelForRealPlan(s);
    const reviewScope=!clarification && !question && !mockExeBlocked ? planReviewScope(s) : null;
    if(reviewScope!==visiblePlanReviewScope){
      activePlanReview?.remove();
      visiblePlanReviewScope=reviewScope;
      activePlanReview=reviewScope ? planReviewDisclosure(s) : null;
      if(activePlanReview)controls.after(activePlanReview);
    }
    const key=JSON.stringify([s?.id,s?.stage,s?.status,s?.confirmation?.id,s?.confirmation?.version,existingProject()?.id,existingProject()?.specification?.version,
      busy,canReplan,s?.waiting_for_verification,fontFailure,locationBlocked,mockExeBlocked,waitingForModel,!!repository,s?.gate,Boolean(question),!!clarification,s?.releases?.length,s?.settings?.gates?.length,Boolean(offlineRevision),offlineSavedRevision]);
    if(key!==activeKey){
      activeKey=key;controls.replaceChildren();
      progressActions.append(workflowLink);
      if(s?.status==='gate' && s.stage==='start' && s.gate==='plan' && !s.run_id &&
         s.summary?.mode==='real' && s.summary?.tasks?.some(t=>t.outputs?.includes('app/cli.py'))) {
        const panel=document.createElement('section');
        controls.append(panel);window.renderCliPreference(get,post,s,panel);
      }
      if(s?.waiting_for_verification)controls.append(action('打开验收任务',
        ()=>openProject(s.project_id,s.waiting_for_verification),true));

      if(s?.status==='running') controls.append(action('暂停',()=>send('暂停','pause')));
      if (offlineSavedRevision && openDocument) {
        controls.append(action('只读查看当前规格',()=>openDocument()));
      } else if (mockExeBlocked) {
        controls.append(action('查看本轮模拟运行记录',()=>{ switchView('board'); showPane('activity',true); }));
      } else if(!clarification && ['failed','paused','gate'].includes(s?.status)){
        const isRetry=s.status==='failed';
        const label=isRetry?'从当前步骤重试':s.status==='paused'?'继续运行':s.gate==='spec'?'确认方案':s.gate==='plan'?'确认工作流':'继续';
        if(s.gate==='boundary')controls.append(action('回答反问',focusSteward,true));
        else if(waitingForModel) controls.append(action('配置模型 API',openModelSettings,true));
        else if(locationBlocked && !repository) controls.append(action('选择本项目位置',()=>openLocations(s.project_id),true));
        else if(question) controls.append(action('回复主理人',focusSteward,true));
        else if(s.gate==='discussion' && s.discussion) controls.append(action('处理待议事项',()=>{
          switchView('board');discussion?.inspect('agenda');
        },true));
        else if(isRetry && s.stage==='develop' && s.run_id && rooms) {
          controls.append(action('处理失败任务',()=>s.execution_policy==='outcome-v1'?openRun():switchView('rooms','returns',true),true));
          if (s.failure?.failure_code!=='TASK_RECOVERY_EXHAUSTED') {
            controls.append(action(label,()=>send(label,'retry')));
          }
        }
        else {
          const next = action(label,()=>send(label,isRetry?'retry':'continue'),true);
          if (s.status === 'gate' && s.gate === 'spec' && s.project_id) next.dataset.homeSpecConfirm = '';
          controls.append(next);
        }
      }
      if(s?.status==='failed'){
        if(fontFailure)controls.append(action('改为系统字体（保留当前方案）',()=>{
          if(!window.confirm('会把方案里的随包字体决策改为使用系统字体，并重新编排。继续？'))return;
          send('改为系统字体，不随包分发','font_system');
        }));
        if(canReplan && s?.project_id && s?.run_id)controls.append(action('按模块重新拆分',()=>send('按模块重新拆分','replan')));
      }
      if (s?.project_id && !s.clarification && existingProject()?.id === s.project_id && existingProject()?.specification &&
          ['confirm','plan','start','develop','delivery'].includes(s.stage)) {
        controls.append(action('编辑当前方案',()=>openSpecEdit(s.project_id)));
      }
      if(rooms && scopedReleaseRecords(s).length) controls.append(action(
        currentRelease ? (s?.summary?.mode==='mock'?'查看演示记录':'查看交付包') : '查看历史交付记录',
        showScopedDelivery));
      else if (isCompletedMock(s) && !s.releases?.length) {
        controls.append(action('查看本轮模拟运行记录', event=>{
          const keyboard = event.detail === 0;
          switchView('board');
          showPane('activity');
          requestAnimationFrame(()=>{
            if (selected?.id !== s.id || selected?.run_id !== s.run_id ||
                viewMode !== 'board' || currentPane !== 'activity') return;
            const summary = log.querySelector('summary');
            if (!summary?.getClientRects().length) { showPane('activity', true); return; }
            // The title may be visible while a nested scroll region cuts off the record.
            // Reveal the actual summary without opening it or stealing pointer focus.
            if (keyboard) summary.focus();
            else summary.scrollIntoView({block:'center',inline:'nearest'});
          });
        }));
      }
      if(s?.status==='completed' && s.project_id){
        controls.append(action('在此项目继续迭代',()=>{
          if(!input.value.trim())input.value='修改当前项目：';
          focusSteward();
        },true));
        if(!s.settings.gates.length){
          const mode=el('select',null,'border rounded px-2 py-1');
          mode.setAttribute('aria-label','本轮入口');
          for(const [label,value] of [['沿用项目入口',''],[offlineRevision?'网页入口':'新增网页并实测','web'],['命令行','cli']])mode.add(new Option(label,value));
          mode.value=controls.dataset.interface||'';
          mode.onchange=()=>{controls.dataset.interface=mode.value;};
          const revisionNote=small('点击会立即提交改进要求；当前未设置暂停确认。'+
            (offlineRevision?' 仅模拟，不生成真实源码，也不验证网页。':''));
          revisionNote.id='sw-revision-action-note';
          const revisionAction=action(offlineRevision?'按输入要求模拟迭代':'按输入要求无人值守迭代',()=>{
            const goal=input.value.trim();
            if(!goal || goal==='修改当前项目：'){messageContent('请先输入本轮改进要求。');input.focus();return;}
            send(goal,'revise',false,{follow_gates:true,interface:mode.value});
          });
          revisionAction.setAttribute('aria-describedby',revisionNote.id);
          controls.append(mode,revisionAction,revisionNote);
        }
      }
      if(outcome && s.run_id){
        const more=el('details',null,'ow-more');
        const group=line();
        for(const btn of Array.from(controls.children)){
          if(['按模块重新拆分','编辑当前方案'].includes(btn.textContent)) group.append(btn);
        }
        group.append(workflowLink);
        more.append(el('summary','更多操作'),group);
        controls.append(more);
      }
    }
    const modelReady = ['codex','codebuddy'].includes(executionBackend?.()) || modelMode()==='model';
    const offlineOnly = !modelReady && modelMode()==='mock';
    const simulated = s?.summary?.mode ? s.summary.mode==='mock' : cfg.mode==='mock' || (cfg.mode==='auto' && offlineOnly);
    const gateSummary = cfg.gates.map(key => gateLabels[key] || key).join('、') || '不主动暂停';
    const modeLabel = simulated ? (offlineOnly ? '离线演示' : '模拟开发 · 讨论可用模型') :
      s?.summary?.mode==='real' ? '真实开发' : executionBackend?.()==='codex' ? 'Codex CLI' : executionBackend?.()==='codebuddy' ? 'CodeBuddy CLI' :
      modelReady ? '模型 API' : offlineOnly ? '真实开发 · 尚未配置模型' : '正在确认模型配置';
    type.title = cfg.mode==='mock' ? (offlineOnly ? '未配置讨论模型，不会生成真实源码。' :
      '仅模拟代码执行；需求讨论、评审及编排仍可能调用配置的模型。') :
      '真实开发需先配置模型、代码仓库和交付目录。';
    const rawMessages=displayMessages(s);
    const lastQuestion=s?.gate==='boundary'&&s.boundary?.question;
    // The live question is pinned by the composer while answering. Keep the full
    // exchange in history and in the transcript after the answer.
    const presentedMessages=lastQuestion && rawMessages?.at(-1)?.role!=='user' &&
      rawMessages?.at(-1)?.text?.startsWith(lastQuestion) ? rawMessages.slice(0,-1) : rawMessages;
    const messagesKey=JSON.stringify([s?.id,presentedMessages,s ? null : [modeLabel,gateSummary]]);
    if(messagesKey!==displayedMessages){
      displayedMessages=messagesKey;
      const atBottom=msgs.scrollHeight-msgs.scrollTop-msgs.clientHeight<50;
      const previousTop=msgs.scrollTop;
      const incoming = presentedMessages?.length ? presentedMessages : [{role:'steward',text:s
        ? '这段对话还没有消息。'
        : '你想做一个什么项目？可以直接描述需求，也可以先选择下方示例，编辑后再发送。'}];
      const scope = s?.id ?? null;
      const keys = incoming.map(item => JSON.stringify(item));
      const cards = [...msgs.children].filter(node => node.classList.contains('sw-message'));
      // Same dialogue: reuse the kept transcript when messages are appended,
      // including when the server drops messages from the start of its capped history.
      const sharedStart = scope !== null && scope === displayedMessageScope &&
        cards.length === displayedMessageKeys.length ? displayedMessageKeys.findIndex((_, start) =>
          displayedMessageKeys.length - start <= keys.length &&
          displayedMessageKeys.slice(start).every((key, index) => key === keys[index])
        ) : -1;
      const createCard = item => window.workbenchContent
        ? window.workbenchContent.message(views.message,item) : views.message(item);
      const focus = document.activeElement;
      const reading = sharedStart >= 0 && focus?.closest('details[open]') &&
        cards.slice(sharedStart).some(card => card.contains(focus));
      const readerY = reading ? focus.getBoundingClientRect().top : null;
      if (sharedStart >= 0) {
        for (const expired of cards.slice(0,sharedStart)) expired.remove();
        msgs.append(...incoming.slice(cards.length - sharedStart).map(createCard));
      } else {
        msgs.replaceChildren(...incoming.map(createCard));
      }
      const changedThread=displayedMessageScope!==scope;
      displayedMessageScope = scope;
      displayedMessageKeys = keys;
      if (readerY !== null && focus.isConnected) msgs.scrollTop += focus.getBoundingClientRect().top - readerY;
      else if(changedThread || atBottom){
        msgs.scrollTop=msgs.scrollHeight;
        const pos=msgs.scrollTop;
        requestAnimationFrame(()=>{
          if(displayedMessageScope===scope && displayedMessages===messagesKey && msgs.scrollTop===pos)
            msgs.scrollTop=msgs.scrollHeight;
        });
      }else msgs.scrollTop=previousTop;
    }
    renderProductGraph(s);
    const changes=JSON.stringify([s?.id,s?.events,s?.summary,s?.target,s?.delivery,s?.groups]);
    if(changes!==shown){
      shown=changes;
      eventView.replaceChildren(...(s?.events || []).slice(-25).map(e=>el('li',e.title+(e.detail?' · '+e.detail:''))));
      log.hidden=!s?.events.length;
      summaryBox.hidden=!s?.summary && !s?.project_id;
      summaryBody.replaceChildren();
      if(s?.summary?.markdown)summaryBody.append(el('pre',s.summary.markdown,'bg-slate-50 p-2 rounded whitespace-pre-wrap max-h-64 overflow-auto'));
      if(s?.summary?.tasks?.length){
        const tasks=el('ul',null,'list-disc ml-5');
        for(const t of s.summary.tasks)tasks.append(el('li',t.id+' · '+t.title+' · '+elapsed(t.estimate_seconds)+(t.depends_on.length?' · 前置 '+t.depends_on.join('、'):'')+(t.outputs?.length?' · 产物 '+t.outputs.join('、'):'')));
        summaryBody.append(strong('已生成的任务与依赖'),tasks);
      }
      if(s?.target?.repo)summaryBody.append(small('代码仓库：'+s.target.repo));
      if(s?.delivery){
        summaryBody.append(small('交付目录：'+(s.delivery.release_directory || s.delivery.directory)));
        const deliveredFiles=s.delivery.release_files || s.delivery.files;
        if(deliveredFiles?.length){
          const files=el('ul',null,'list-disc ml-5');
          for(const name of deliveredFiles)files.append(el('li',name));
          summaryBody.append(files);
        }
      }
      if(s?.delivery?.git_commit)summaryBody.append(small('交付源码提交：'+s.delivery.git_commit));
      if(s?.delivery?.git_branch)summaryBody.append(small('交付分支：'+s.delivery.git_branch));
      if(s?.project_id)summaryBody.append(action('打开任务图、甘特图与产物',()=>openProject(s.project_id)));
      generated.replaceChildren();
      if(s?.groups.length) {
        const detail=el('details',null,'space-y-2 text-xs');
        detail.append(el('summary','查看主理人生成的分工与提示词','cursor-pointer'));
        for (const g of s.groups) detail.append(small(g.id+' 组 · '+g.focus),el('pre',g.prompt,'whitespace-pre-wrap p-2 bg-slate-50 rounded'));
        generated.append(detail);
      }
    }
    uncertainPanel.hidden=!uncertainCreate || Boolean(s);
    newButton.disabled=busy || savingGates; sendBtn.disabled=busy || savingGates;
    historyPicker.disabled=busy || savingGates;
    adopt.hidden=!existingProject() || !!s;
    adopt.disabled=busy || savingGates;
    mapPanel.hidden=Boolean(s?.discussion && discussion);
    begin.hidden=Boolean(s);
    waitingMap.hidden=Boolean(s);
    mapHint.textContent=s?'此对话暂无方案版本。可在「历史对话」打开已保存的版本图。':
      '发出需求后，各组独立出案。每轮讨论的结果会同步到版本图。';
    tabs.get('version').disabled=!mapPanel.hidden;
    controls.hidden=!controls.childElementCount;
    for(const button of controls.querySelectorAll('button')) button.disabled=busy || savingGates;
    const source=existingProject();
    discussButton.hidden=(source?.drafts || []).length < 2 ||
      Boolean(s && (s.discussion || source?.id !== s.project_id || !['failed','paused','completed','gate'].includes(s.status)));
    discussButton.textContent=s ? '用已有草案新开版本讨论' : '用当前草案开始讨论';
    discussButton.disabled=busy || savingGates;
    const roomReleases=scopedReleaseRecords(s);
    const visibleJob=s && roomReleases.length !== (s.releases?.length || 0) ? {...s,releases:roomReleases} : s;
    if (home) home.update(visibleJob,{mode:modeLabel, gates:gateSummary, simulated, offlineOnly, modelReady, native:['codex','codebuddy'].includes(executionBackend?.()), busy:busy || savingGates});
    else sendBtn.textContent=busy?'正在处理…':'发送给主理人';
    renderClarification(s);
    returnPrompt.hidden=!currentReturn;
    showText(returnPromptQuestion,currentReturn);
    showText(returnPromptHint,Array.isArray(s?.settings?.gates) && s.settings.gates.includes('plan')
      ? '答复会更新方案，必要时重新安排任务；开工还需确认。'
      : '答复会更新方案，后续将按本项目开工设置推进。如不想自动推进，请先开启开工确认。');
    returnDraftReuse.hidden=!currentReturn || !input.value.trim() || returnDraftRef===specReturnDraftKey(s);
    returnDraftReuse.disabled=busy || refreshFailed;
    if(!clarification){
      const desc=(input.getAttribute('aria-describedby') || '').split(/\s+/).filter(x=>x && x!=='sw-spec-return-question' && x!=='sw-spec-return-hint');
      if(currentReturn)desc.push('sw-spec-return-question','sw-spec-return-hint');
      input.setAttribute('aria-describedby',desc.join(' '));
    }
    discussion?.render(s && s.discussion ? s : null);
    rooms?.render(visibleJob && presentedMessages !== visibleJob.messages ?
      {...visibleJob,messages:presentedMessages} : visibleJob);
    runDesk?.update(s,{visible,busy:busy||savingGates,mode:viewMode,simulated,modelReady,history,select,startNew});
    if(s?.gate==='boundary')input.placeholder='回答小组反问，或说明你希望怎样处理…';
    handsOff.disabled=busy || savingGates;
    gateInputs.forEach(({key,input})=>{
      const required=key==='spec' && (s?s.execution_policy==='outcome-v1':initialGates().length===1 && cfg.mode!=='mock');
      input.checked=required || cfg.gates.includes(key);input.disabled=required || busy || savingGates;
      input.title=required?'新一轮产品方案需要你确认。':'';
    });
  }
  let initialized=false;
  const timer=setInterval(async()=>{
    if(!picked || syncing || busy || savingGates || ['completed','cancelled'].includes(selected?.status))return;
    syncing=true;
    const id=picked, previous=selected;
    try{
      const value=await get('/workspace/steward/'+id);
      if(id===picked && selected===previous && !busy && !savingGates){selected=value;refreshFailed=false;render();}
    }catch{refreshFailed=true;render();}
    finally{syncing=false;}
  },1300);
  window.addEventListener('pagehide',event=>{if(!event.persisted)clearInterval(timer);});
  return {
    show(wrap){visible=true;if(root.parentNode!==wrap)wrap.append(root);render();
      if(!initialized){
        initialized=true;
        const token=selection;
        loadHistory().then(()=>{
          if(token!==selection || selected || busy)return;
          const id=picked || (!query.has('new') && history[0]?.id);
          if(id)select(id);
        });
      }
    },
    hide(){visible=false;runDesk?.suspend();},
    openRun(tab,task){open("steward");openRun(tab,task);},
    current(){return selected;},
    mockExeDeliveryBlocked,
    needsModelForRealPlan,
    pendingLocations(){return {directory:cfg.directory,delivery_directory:cfg.delivery_directory,repository_intent:cfg.repository_intent};},
    async savePendingLocations(locations){
      const id=selected?.id;
      if(id){
        const result=await post('/workspace/steward/'+id+'/locations', locations);
        if(selected?.id!==id)throw new Error('已切换对话，请回到原项目查看保存的位置。');
        selected=result;
        displaySettings(result.settings);
      }else Object.assign(cfg,locations);
      render();
    },
    updateLocations(projectId, target){
      if(selected?.project_id!==projectId) return;
      selected={...selected,target};
      render();
    },
    openSpecEdit,
    submitDiscussion,
    offlineRevisionIsUnapplied(job){return job===selected && offlineRevisionNeedsManualReview(job);},
    pendingQuestion(){return pendingQuestion(selected);},
    answer(){if(selected?.gate==='boundary'){switchView('home');return focusSteward();}if(clarificationState(selected))return focusClarification();focusSteward();input.placeholder='告诉主理人你选哪种处理方式，以及要保留的行为';messageContent(pendingQuestion(selected));},
    control(command){
      if(!selected)return messageContent('请先选择项目对话。');
      if(command==='retry' && offlineRevisionNeedsManualReview(selected)){notify(offlineRevisionHelp);return;}
      return send(({pause:'暂停',retry:'重试',continue:selected?.clarification?.ready?'确认方案':'继续'})[command],command);
    },
    async selectProject(projectId, current = () => true, quiet = false){
      const entries=(await get('/workspace/steward')).items;
      for(const item of entries){
        if (!current()) return;
        const pid=item.project_id === undefined ? (await get('/workspace/steward/'+item.id)).project_id : item.project_id;
        if (!current()) return;
        if(pid===projectId) return select(item.id,current,quiet);
      }
      if (!current()) return false;
      resetChat();
      return true;
    },
    async enableGate(name){
      if(!selected || busy || savingGates || cfg.gates.includes(name))return;
      cfg.gates=[...cfg.gates,name];
      await updateGates();
    },
    load(id){open('steward');select(id);},
    newProject(){resetChat();open('steward');},
  };
};


window.renderCliPreference = function(get,post,job,box) {
  const button=document.createElement("button"), out=document.createElement("p");
  button.type="button";button.textContent="查看命令行输入约定";
  out.setAttribute("role","status");box.append(button,out);
  button.onclick=async ()=>{
    button.disabled=true;
    try {
      const url="/workspace/steward/"+job.id+"/input-preference";
      const data=await get(url);
      if(!box.isConnected)return;
      box.classList.add("sw-cli-pref");
      const form=document.createElement("form"), title=document.createElement("h3");
      title.className="sw-cli-question";
      title.textContent="已确认的输入约定";title.tabIndex=-1;
      const current=document.createElement("p");current.className="sw-cli-current";current.textContent="当前方案："+data.choice_text;
      const note=document.createElement("p");
      note.className="sw-cli-note";note.textContent="要更改当前输入方式，请编辑方案并重新确认。";
      const group=document.createElement("fieldset"), legend=document.createElement("legend");
      legend.textContent="本地偏好，不会确认工作流";group.append(legend);
      for(const [value,text] of [["stdin","启动后输入一行"],["argv","在命令后填写参数"],["unknown","还没确定"]]){
        const label=document.createElement("label"), radio=document.createElement("input");
        radio.type="radio";radio.name="input-preference";radio.required=true;radio.value=value;
        radio.checked=(data.local_preference===value);label.append(radio," "+text);group.append(label);
      }
      const natural=document.createElement("details"), prompt=document.createElement("summary");
      prompt.textContent="用一句话回答";
      const nlLabel=document.createElement("label"), sentence=document.createElement("input");
      nlLabel.textContent="说说你想怎么输入";
      sentence.type="text";sentence.maxLength=160;sentence.autocomplete="off";
      nlLabel.append(sentence);
      const sample=document.createElement("p");
      sample.textContent="例如：我想启动后输入一行。也可以说：我还没确定。";
      const pick=document.createElement("button");
      pick.type="button";pick.textContent="核对这句话";
      const leading=new Map([
        ["启动后输入一行","stdin"], ["先启动再输入一行","stdin"], ["先启动，然后输入一行","stdin"],
        ["在命令后填写参数","argv"], ["把参数写在命令后","argv"], ["把数据写在命令后","argv"],
        ["还没确定","unknown"], ["暂时没确定","unknown"], ["还不确定","unknown"],
      ]);
      let pendingSentence=false;
      const previewSentence=()=>{
        const value=sentence.value.trim().replace(/[。！!]+$/u,"").replace(/^(?:我希望|我想|我)/u,"");
        const matched=leading.get(value);
        pendingSentence=Boolean(matched);
        for(const r of group.querySelectorAll("input"))r.checked=r.value===matched;
        if(!matched){
          out.textContent="这句话无法确认。可以明确说一种输入方式，或用选项回答；没有保存。";
          return;
        }
        out.textContent="已选中："+group.querySelector("input:checked").parentElement.textContent.trim()+"。还没保存，请核对后再保存。";
      };
      pick.addEventListener("click",previewSentence);
      sentence.addEventListener("input",()=>{
        if(!pendingSentence)return;
        pendingSentence=false;
        for(const r of group.querySelectorAll("input"))r.checked=false;
        out.textContent="答复已更改，请重新核对；没有保存。";
      });
      group.addEventListener("change",()=>{
        pendingSentence=false;
        out.textContent="已选中："+group.querySelector("input:checked").parentElement.textContent.trim()+"。还没保存，请核对后再保存。";
      });
      sentence.addEventListener("keydown",e=>{
        if(e.key!=="Enter")return;
        e.preventDefault();
        if(!e.isComposing && e.keyCode!==229)previewSentence();
      });
      natural.append(prompt,nlLabel,sample,pick);
      const save=document.createElement("button");save.textContent="保存本地偏好";save.type="submit";
      const preference=document.createElement("details"), preferenceSummary=document.createElement("summary");
      preferenceSummary.textContent="记录本地偏好（不改方案）";
      form.append(group,natural,save);preference.append(preferenceSummary,form);
      box.append(title,current,note,preference,out);button.remove();title.focus({preventScroll:true});
      form.onsubmit=async e=>{
        e.preventDefault();save.disabled=true;
        try{await post(url,{ref:data.ref,choice:new FormData(form).get("input-preference")});
          out.textContent="已保存本地偏好。没有确认工作流，也没有开始开发。";
        }catch(err){out.textContent=err.message+" 请重新打开当前项目。";}
        finally{save.disabled=false;}
      };
    }catch(err){
      if(!box.isConnected)return;
      out.textContent=err.httpStatus===409 && err.message==="没有唯一可核对的输入决定。"
        ?"请以已确认的方案为准；本页不能更改该输入约定。"
        :err.message;
      button.disabled=false;
    }
  };
};
