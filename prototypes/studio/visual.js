/* UI primitives. All CLI and repository text is rendered as text, never trusted HTML. */
'use strict';
window.Studio = (() => {
  const paths = {
    home:'M3 10 12 3l9 7v11H3ZM9 21v-8h6v8',
    grid:'M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z',
    list:'M8 5h13M8 12h13M8 19h13M3 5h.2M3 12h.2M3 19h.2',
    folder:'M3 5q0-1 1-1h6l2 3h8q1 0 1 1v11q0 1-1 1H4q-1 0-1-1zm0 5h18',
    settings:'m10 2-1 3-2 1-3-.5-2 3.6 2 2v2l-2 2 2 3.5 3-.5 2 1 1 3h4l1-3 2-1 3 .5 2-3.5-2-2v-2l2-2-2-3.6-3 .5-2-1-1-3zm-1.5 10a3.5 3.5 0 1 0 7 0 3.5 3.5 0 1 0-7 0',
    box:'M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5m-9 5v10M7 5l9 5',
    history:'M4 9a8.5 8.5 0 1 1 0 6M4 4v5h5m3-2v5l3.5 2',
    clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3.5 2',
    chart:'M3 3v18h18M7 16v-4m6 4V5m6 11V9',
    pulse:'M2 12h5l3-9 4 18 3-9h5',
    search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0m-2 5.5 5 5',
    add:'M12 4v16M4 12h16', minus:'M4 12h16', close:'M5 5l14 14M5 19 19 5',
    check:'m4 12 5 5L20 6',ok:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M7.5 12l3 3 6-6',
    send:'M12 20V4m-7 7 7-7 7 7',
    down:'m6 9 6 6 6-6',next:'m9 5 7 7-7 7',arrow:'M4 12h16m-7-7 7 7-7 7',
    back:'M20 12H4m7-7-7 7 7 7',
    pin:'M5 12 12 5l-1.5-2 2-1 9.5 9.5-1 2-2.5-1.5L12 19l-2-5zM3 21l6-6',
    star:'m12 2 3 6.5 7 1-5 5 1.2 7L12 18l-6.2 3.5 1-7L2 9.5l7-1Z',
    archive:'M3 4h18v5H3zm2 5v11h14V9m-9 4h4',
    graph:'M8 2h8v5H8zM2 17h7v5H2zm13 0h7v5h-7zM12 7v5m-6.5 5v-5h13v5',
    branch:'M7 9v6M4 6a3 3 0 1 1 6 0 3 3 0 1 1-6 0m0 12a3 3 0 1 1 6 0 3 3 0 1 1-6 0m10-12a3 3 0 1 1 6 0 3 3 0 1 1-6 0m3 3v1q0 6-7 7',
    document:'M5 3h10l4 4v14H5zM14 3v5h5M8 12h8M8 16h6',
    chat:'M5 4h14q2 0 2 2v10q0 2-2 2H9l-5.5 3V6Q3.5 4 5 4ZM8 9h9m-9 4h5',
    edit:'m5 14 11-11q1.5-1.5 3 0l2 2q1 1 0 2L10 18l-6 1zM14 5l5 5M3 22h18',
    terminal:'M3 4h18v16H3zm4 5 3 3-3 3m6 0h4',
    user:'M8 7a4 4 0 1 1 8 0 4 4 0 1 1-8 0M4 21v-2q0-5 8-5t8 5v2',
    people:'M5 7a3.5 3.5 0 1 1 7 0 3.5 3.5 0 1 1-7 0M2 20q0-6 6.5-6T15 20m1-16q6 3 0 6m1 4q5 .5 5 6',
    pencil:'M5 5h6M5 5v15h15v-6m-10-2L19 3l3 3-9 9-4 1z',
    more:'M5 12h.1M12 12h.1M19 12h.1',
    play:'M7 4v16l13-8z',pause:'M8 5v14M16 5v14',
    repeat:'M3 11a9 9 0 0 1 16-5l2 3m0-6v6h-6m6 4a9 9 0 0 1-16 5l-2-3m0 6v-6h6',
    download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
    copy:'M9 8h12v13H9zM5 16H3V3h12v2',
    external:'M11 5H4v15h15v-7M14 3h7v7m0-7L10 14',
    shield:'M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM8.5 12l2.5 2.5 5-5',
    alert:'M12 3 2 21h20zM12 9v5m0 3v.1',
    info:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 11v5m0-9v.1',
    monitor:'M3 4h18v13H3zm9 13v4m-5 0h10',
    link:'M9 14 15 8M8 8l3-3a5 5 0 0 1 7 7l-3 3m1 1-3 3a5 5 0 0 1-7-7l2-2',
    fit:'M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6',
    sliders:'M3 6h4m4 0h10M7 4h4v4H7zM3 17h10m4 0h4m-8-2h4v4h-4z',
    wallet:'M4 4h14v4M4 4a2 2 0 1 0 0 4h17v12H4q-2 0-2-2V6m19 6h-6v4h6',
    panels:'M3 4h18v16H3zM9 4v16',
    save:'M4 3h13l4 4v14H3V3h1m3 0v6h9V3M7 21v-8h10v8',
    focus:'M2 12h4m12 0h4M12 2v4m0 12v4M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M12 12v.01',
    calendar:'M3 5h18v16H3zM3 10h18M8 3v4m8-4v4',
    code:'m8 6-6 6 6 6m8-12 6 6-6 6M14 3l-4 18',
    bell:'M4 17q2-3 2-7a6 6 0 1 1 12 0q0 4 2 7zm6 3q2 2 4 0',
    chip:'M5 5h14v14H5zm4 4h6v6H9zm0-7v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3'
  };
  const esc = s=>String(s??'').replace(/[&<>"']/g,k=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[k]));
  const $ = (q,node=document)=>node.querySelector(q);
  const $$ = (q,node=document)=>[...node.querySelectorAll(q)];
  const icon = (name,size=18)=>!name?'':`<svg class="ico" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${name==='more'?3.5:1.75}" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]||paths.box}"/></svg>`;
  const states={running:'执行中',completed:'已交付',cancelled:'已结束',active:'执行中',paused:'已暂停',pausing:'正在暂停',gate:'等你确认',failed:'需要处理',done:'已完成',waiting:'等待前置',ready:'待执行',blocked:'受阻',input_required:'等待补充',review:'待审查',legacy:'历史资料',passed:'通过',skipped:'未执行',pending:'等待中',requested:'接管中',held:'已接管',verified:'已验证',queued:'已排队',applied:'已应用',attempted:'已尝试',returned:'已交还',withdrawn:'已撤回',reviewing:'独立评审中',deciding:'主理人决策中',proposed:'可应用'};
  const stages={goal:'明确目标',groups:'设计讨论方向',intake:'澄清需求',race:'小组提案',evaluate:'交叉评审',merge:'综合方案',discussion:'讨论分歧',decisions:'整理决定',confirm:'企划与规划',plan:'拆分任务',start:'准备工作区',develop:'开发与复验',delivery:'发布版本',boundary:'小组反问',spec:'产品确认',development:'开发',integration:'集成',verification:'验收'};
  const labels={...stages, ...states,product:'产品企划书',technology:'技术与实施规划',interface:'界面试用',codebuddy:'CodeBuddy',codex:'Codex',opencode:'OpenCode',trae:'TRAE Code',qwen:'Qwen Code',claude:'Claude Code',gemini:'Gemini',copilot:'GitHub Copilot',question:'只读提问',implement:'实现',repair:'修复',rebrief:'主理人调整简报',source_review:'核对归档范围',diagnosis:'诊断',prompt:'主理人提示词',reply:'Agent 回复',tool:'工具调用',human:'补充说明',error:'执行错误',note:'补充要求',takeover:'人工接管',return:'交还复验',amend:'调整编排',advisor:'独立评审',lead:'主理人',design:'技术复议',check:'实测',test:'功能检查',browser:'浏览器实测',entry:'用户入口实测',inspect:'诊断',setup:'环境准备',cli:'终端',developRole:'开发',integrate:'集成',steward:'主理人'};
  const roles={develop:'开发 Agent',integrate:'集成 Agent',review:'验收 Agent',steward:'项目主理人'};
  const roleLabel=value=>Object.hasOwn(roles,value)?roles[value]:label(value);
  const label = value=>{
    if(Object.hasOwn(labels,value))return labels[value];
    const text=String(value||''),pair=text.split(':');
    if(pair[1]==='question')return pair[0]+' · 只读提问';
    if(pair[0]==='confirm'&&['technology','product'].includes(pair[1]))return '编写'+labels[pair[1]];
    if(['race','evaluate','discussion'].includes(pair[0])&&pair[1])return pair[1]+' 组 · '+labels[pair[0]];
    return text;
  };
  const badge = (s,t=label(s))=>`<span class="badge ${esc(s)}"><i></i>${esc(t)}</span>`;
  const button = (action,name,text,cls='',attrs='')=>`<button type="button" class="btn ${cls}" data-action="${esc(action)}" ${attrs}>${icon(name,17)}${esc(text)}</button>`;
  const ib = (action,name,title,attrs='',cls='')=>button(action,name,'','ib '+cls,`aria-label="${esc(title)}" title="${esc(title)}" ${attrs}`);
  const pretty=x=>typeof x==='string'?x:JSON.stringify(x,null,2)??'';
  const date = (t,mode='date')=>{
    if(!t)return '—';
    const d=new Date(typeof t==='number'?t*1000:/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(t)?t.replace(' ','T')+'Z':t);
    if(!Number.isFinite(+d))return '—';
    const pad=v=>String(v).padStart(2,'0');
    const time=pad(d.getHours())+':'+pad(d.getMinutes());
    if(mode==='time')return time;
    const day=d.getMonth()+1+'月'+d.getDate()+'日';
    if(mode==='day')return day;
    if(mode==='full')return d.getFullYear()+'年'+day+' '+time+':'+pad(d.getSeconds());
    return (d.toDateString()===new Date().toDateString()?'今天':day)+' '+time;
  };
  const duration = sec=>!Number.isFinite(Number(sec))?'—':sec>=3600?Math.floor(sec/3600)+' 小时 '+Math.floor(sec%3600/60)+' 分':sec>=60?Math.floor(sec/60)+' 分 '+Math.floor(sec%60)+' 秒':Math.round(sec)+' 秒';
  const num = v=>v==null?'—':Number(v).toLocaleString('zh-CN',{maximumFractionDigits:6});
  const pct=(n,d)=>d?Math.round(100*n/d):0;
  const empty=(symbol,title,details='',extra='')=>`<div class="blank">${icon(symbol,30)}<h3>${esc(title)}</h3><p>${esc(details)}</p>${extra}</div>`;
  const key = ()=>crypto.randomUUID?.()||Date.now()+'-'+Math.random().toString(16).slice(2);
  const fmt = v=>esc(v).replace(/\x60([^\x60\n]+)\x60/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/~~([^~\n]+)~~/g,'<s>$1</s>');
  function colorize(source,lang){
    const raw=String(source??'');
    if(lang&&raw.length<=245760&&window.hljs?.getLanguage(lang)){
      try{return window.hljs.highlight(raw,{language:lang,ignoreIllegals:true}).value;}catch{}
    }
    return esc(raw);
  }
  function markdown(source,prefix='md'){
    const rows=String(source??'').replace(/\r/g,'').split('\n'), html=[],toc=[];
    const fields=t=>t.trim().replace(/^\||\|$/g,'').split(/(?<!\\)\|/g).map(c=>c.trim().replace(/\\\|/g,'|'));
    let list='';
    const close=()=>{if(list) html.push('</'+list+'>');list='';};
    for(let i=0;i<rows.length;i++){
      const line=rows[i].trim();
      const bullet=line.match(/^(?:([-*+])|\d+[.)])\s+(.+)$/);
      if(bullet){
        const kind=bullet[1]?'ul':'ol';
        if(list!==kind){close();list=kind;html.push('<'+kind+'>');}
        html.push('<li>'+fmt(bullet[2]).replace(/^\[([ xX])\]/,(_,c)=>c===' '?'□':'☑')+'</li>');
        continue;
      }
      close();
      if(!line)continue;
      const title=line.match(/^(#{1,6})\s+(.+)/);
      if(title){
        const depth=Math.min(title[1].length+1,5),id=prefix+'-'+toc.length;
        toc.push({depth,id,name:title[2].replace(/\*\*/g,'')});
        html.push(`<h${depth} id="${esc(id)}">${fmt(title[2])}</h${depth}>`);
      }else if(/^\x60{3}/.test(line)){
        const data=[];
        while(++i<rows.length&&!/^\s*\x60{3}/.test(rows[i]))data.push(rows[i]);
        const lang=line.slice(3).trim().split(/\s+/)[0].toLowerCase();
        html.push('<pre class="sourcefence"><code>'+colorize(data.join('\n'),lang)+'</code></pre>');
      }else if(line.includes('|')&&rows[i+1]?.includes('|')&&/^[|:\-\s]+$/.test(rows[i+1])){
        const heads=fields(line),tableRows=[];
        i++;
        while(i+1<rows.length&&rows[i+1].includes('|'))tableRows.push(fields(rows[++i]));
        const wide=heads.length>=4&&tableRows.length>0;
        const labels=heads.map(v=>esc(v.replace(/[\x60*_]/g,'').slice(0,72)));
        if(wide){
          const cards=heads.length>=6&&typeof window!=='undefined'&&window.innerWidth<1400;
          html.push(`<div class="readingGrid"><div class="tableControls"><span>${tableRows.length} 行 · ${heads.length} 列</span>
            <label><input type="checkbox" role="switch" aria-label="逐行阅读表格" ${cards?'checked':''}><span>逐行阅读</span></label></div>`);
        }
        html.push('<div class="scrollbox" tabindex="0" role="region" aria-label="表格内容"><table><thead><tr>'+heads.map(c=>'<th scope="col">'+fmt(c)+'</th>').join('')+'</tr></thead><tbody>');
        for(const cells of tableRows)html.push('<tr>'+cells.map((c,n)=>wide?
          `<td data-field="${labels[n]||'第 '+(n+1)+' 列'}"><div>${fmt(c)}</div></td>`:'<td>'+fmt(c)+'</td>').join('')+'</tr>');
        html.push('</tbody></table></div>'+(wide?'</div>':''));
      }else if(/^(-{3,}|\*{3,})$/.test(line)){html.push('<hr>');}
      else if(line.startsWith('>'))html.push('<blockquote>'+fmt(line.slice(1))+'</blockquote>');
      else html.push('<p>'+fmt(line)+'</p>');
    }
    close();return {html:html.join(''),toc};
  }
  return {$,$$,esc,icon,label,roleLabel,badge,button,ib,pretty,date,duration,num,pct,empty,key,colorize,markdown,fmt,stages,states,
          actions:{},forms:{},views:{},state:{},drawers:{}};
})();
