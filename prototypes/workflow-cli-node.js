(() => {
  'use strict';
  let active = null;
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const endpoint = '/workspace/node-cli';
  async function request(target, values, action) {
    const url = action ? endpoint : endpoint+'?'+new URLSearchParams({...target,...values});
    const response = await fetch(url, action ? {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...target,...values,action})} : {});
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || '节点请求失败');
    return data;
  }
  function assistantText(entry) {
    if(entry.kind!=='cli' || entry.body.type!=='assistant') return '';
    const parts=entry.body.message?.content || [];
    return parts.every(part=>part.type==='text') ? parts.map(part=>part.text || '').join('') : '';
  }
  function item(entry) {
    const row = el('article',null,'border-b border-slate-200 py-2');
    const stamp = new Date(entry.time.replace(' ','T')+'Z').toLocaleString('zh-CN',{hour12:false});
    row.append(el('small',stamp+' · #'+entry.seq+' · '+({prompt:'完整提示词',human:'人工操作',
      cli:'CLI',diagnostic:'诊断',status:'状态'}[entry.kind] || entry.kind),'text-slate-500'));
    const value = entry.body;
    const fragment = assistantText(entry);
    if(fragment){
      row.dataset.session = value.session_id || '';
      row.append(el('p',fragment,'whitespace-pre-wrap break-words'));
      return row;
    }
    if(entry.kind==='cli'){
      const parts = value.message?.content || [];
      const text = parts.map(p=>p.text || (p.name ? '调用 '+p.name : '')).join('');
      const tool = parts.find(p=>p.type==='tool_use' || p.type==='tool_result');
      const details = el('details');
      const titles={result:value.is_error?'CodeBuddy 调用失败':'CodeBuddy 已返回结果',system:'CodeBuddy 会话已就绪'};
      details.append(el('summary',text || (tool ? '工具返回结果' : titles[value.type] || value.type)),el('pre',
        JSON.stringify(value,null,2),'whitespace-pre-wrap break-words bg-slate-50 rounded p-2'));
      row.append(details);
    } else {
      row.append(el(entry.kind==='prompt'?'pre':'p',typeof value==='string'?value:value.text ||
        JSON.stringify(value),'whitespace-pre-wrap break-words bg-slate-50 rounded p-2'));
    }
    return row;
  }
  window.openWorkflowCliNode = function(target, label) {
    if(active) active.close();
    const dialog = el('dialog',null,'w-full max-w-3xl rounded-xl border border-slate-200 p-5 shadow-xl');
    const header = el('header',null,'flex items-center justify-between pb-2');
    const heading = el('h2',label+' · CodeBuddy CLI','font-bold text-slate-800');
    const close = el('button','关闭','px-3 py-1 border rounded');
    header.append(heading,close);
    const groups = el('select',null,'mb-2 rounded p-1 border');
    groups.setAttribute('aria-label','并行节点');
    groups.hidden=true;
    const status = el('p','正在读取节点记录…','text-sm text-slate-600 py-1');
    status.setAttribute('role','status');
    const logs = el('div',null,'max-h-[50vh] overflow-auto text-sm');
    const form = el('form',null,'mt-3 space-y-2');
    const input = el('textarea',null,'block w-full rounded border p-2');
    input.placeholder='追加该节点的要求';
    input.setAttribute('aria-label','追加该节点的要求');
    input.required=true;
    const row = el('div',null,'flex flex-wrap gap-2');
    const send = el('button','追加要求','px-3 py-1 rounded bg-indigo-700 text-white');
    const take = el('button','申请接管','px-3 py-1 border rounded');
    const resume = el('button','交还并继续','px-3 py-1 border rounded');
    take.type=resume.type='button';
    row.append(send,take,resume);
    form.append(input,row);
    dialog.append(header,groups,status,logs,form);
    document.body.append(dialog);
    active=dialog; dialog.showModal();
    let after=0, timer=null, chosen=target.node, busy=false;
    async function refresh() {
      clearTimeout(timer);
      if(!dialog.open) return;
      const node=chosen;
      try {
        const data=await request({...target,node},{after, parent:target.node});
        if(chosen!==node || !dialog.open) return;
        const options=[target.node,...(data.children || [])];
        if(options.join()!==Array.from(groups.options,o=>o.value).join()){
          groups.replaceChildren(...options.map(value=>new Option(value===target.node?'阶段':value.split(':').at(-1)+' 组',value)));
          groups.value=chosen;
        }
        groups.hidden=options.length<2;
        status.textContent=data.waiting ? '已停稳，可接管'+(data.workspace?' · '+data.workspace:'')
          : data.pending_takeover?'已申请接管，等待本次调用结束'
          : data.active?'CodeBuddy 正在执行':'当前节点无运行中的 CLI';
        take.hidden=!data.active || data.pending_takeover || data.waiting;
        resume.hidden=!data.waiting;
        for(const entry of data.events){
          if(entry.seq<=after) continue;
          const tail=logs.lastElementChild;
          const fragment=assistantText(entry);
          if(fragment && tail?.hasAttribute('data-session') && tail.dataset.session===(entry.body.session_id || '')){
            tail.lastElementChild.append(document.createTextNode(fragment));
          } else logs.append(item(entry));
          after=entry.seq;
        }
        if(!logs.children.length) logs.textContent='这个节点暂无 CLI 记录。';
        else if(logs.firstChild?.nodeType===Node.TEXT_NODE) logs.firstChild.remove();
      } catch(error){status.textContent=error.message;}
      if(dialog.open && chosen===node) timer=setTimeout(refresh,1000);
    }
    async function act(action,message) {
      if(busy) return false;
      busy=true;
      try {await request({...target,node:chosen},{message},action);return true;}
      catch(error){status.textContent=error.message;return false;}
      finally {busy=false;refresh();}
    }
    groups.onchange=()=>{chosen=groups.value;after=0;logs.replaceChildren();refresh();};
    form.onsubmit=async e=>{e.preventDefault();if(await act('note',input.value)) input.value='';};
    take.onclick=()=>act('takeover');
    resume.onclick=()=>act('continue');
    close.onclick=()=>dialog.close();
    dialog.onclose=()=>{clearTimeout(timer);dialog.remove();if(active===dialog) active=null;};
    refresh();
  };
})();
