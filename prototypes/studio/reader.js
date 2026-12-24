/* Local text, Markdown, images and source. No project code is executed by the reader. */
'use strict';
((S)=>{
const {$,$$,esc:e,icon:i,button:b,ib,empty,state:s,actions:A,get,panel,pretty}=S;
const names={py:'python',pyw:'python',js:'javascript',cjs:'javascript',mjs:'javascript',jsx:'javascript',tsx:'typescript',ts:'typescript',htm:'xml',html:'xml',svg:'xml',vue:'xml',xhtml:'xml',md:'markdown',mdx:'markdown',markdown:'markdown',yml:'yaml',cs:'csharp',kt:'kotlin',rs:'rust',sh:'bash',ps1:'powershell',bat:'dos',cmd:'dos',h:'c',hpp:'cpp',rb:'ruby',toml:'ini',jsonl:'json',log:'plaintext',txt:'plaintext'};
const kind=path=>{
  const ext=String(path).split('.').at(-1).toLowerCase();
  if(!/^[a-z0-9+-]{1,18}$/.test(ext))return 'plaintext';
  return Object.hasOwn(names,ext)?names[ext]:window.hljs?.getLanguage(ext)?ext:'plaintext';
};
function readText(path,text,id){
  const lang=kind(path),md=lang==='markdown',lines=text.split('\n').length;
  const rendered=md?S.markdown(text,id+'-heading'):null;
  const toc=rendered?.toc||[];
  const contents=toc.length>1?`<details class="filetoc"><summary>目录 · ${toc.length} 节</summary>${toc.map(t=>`<button data-action="readHeading" data-heading="${e(t.id)}">${e(t.name)}</button>`).join('')}</details>`:'';
  const numbers=lines<=16000?`<pre class="lineindex" aria-hidden="true">${Array.from({length:lines},(_,n)=>n+1).join('\n')}</pre>`:'';
  const label=md?'Markdown':lang==='xml'&&/\.html?$/i.test(path)?'HTML':lang==='plaintext'?'纯文本':lang;
  return `<section class="readertext">
    <div class="readbar"><small>${e(label)} · ${S.num(lines)} 行</small><div class="row">
      ${md?`<button data-action="readTab" data-mode="preview" aria-pressed="true">预览</button><button data-action="readTab" data-mode="source" aria-pressed="false">原文</button>`:''}
      ${!md?`<button data-action="wrapSource" aria-pressed="false">自动换行</button>`:''}
    </div></div>
    ${md?`<div data-pane="preview">${contents}<article class="markdown readme">${rendered.html}</article></div>`:''}
    <div data-pane="source" class="sourceview" ${md?'hidden':''}>${numbers}<pre id="${e(id)}" class="filecontent"><code>${S.colorize(text,lang)}</code></pre></div>
  </section>`;
}
S.readText=readText;
A.readTab=el=>{
  const panel=el.closest('.readertext');
  for(const tab of $$('[data-mode]',panel))tab.setAttribute('aria-pressed',String(tab===el));
  for(const view of $$('[data-pane]',panel))view.hidden=view.dataset.pane!==el.dataset.mode;
};
A.wrapSource=el=>{
  const wrapped=$('.sourceview',el.closest('.readertext')).classList.toggle('wrapped');
  el.setAttribute('aria-pressed',String(wrapped));
};
A.readHeading=el=>document.getElementById(el.dataset.heading)?.scrollIntoView({block:'start'});
const releaseName={'product-brief.md':'产品企划书','implementation-plan.md':'技术与实施规划','interface-design.md':'界面设计稿','interface-preview.html':'离线试用界面','requirement.md':'原始需求','specification.md':'已确认规格','task.md':'任务和实测','workflow.json':'工作流快照'};
const fileIcon=name=>i(kind(name)==='markdown'?'document':'code',15);
A.inspectRelease=async el=>{
  const release=el.dataset.release,r=s.releases?.find(v=>v.release_id===release);
  if(!r)throw new Error('该版本已改变，请刷新后重选。');
  const files=r.release_files||r.files||[],source=files.includes('source.zip');
  const docs=files.filter(name=>!r.products?.[name]&&!/\.zip$/i.test(name));
  const products=Object.keys(r.products||{}).filter(name=>files.includes(name)&&r.result_meta?.[name]?.kind==='product');
  const evidence=Object.keys(r.products||{}).filter(name=>files.includes(name)&&!products.includes(name));
  const groups=[['交付说明',docs],['成品文件',products],['归档源码',[]],['实测附件',evidence]];
  const all=[];
  panel('检查交付文件',`<div class="archiveview"><aside><label>${i('search',15)}<input id="readerfind" placeholder="按文件名查找" aria-label="筛选交付文件"></label><div id="readerfiles"></div></aside><main id="readerbody"><div class="boot">正在核对版本…</div></main></div>`,
    {kind:'inspector releaseviewer',symbol:'folder',sub:s.title+' · '+r.run_id+' · 归档只读'});
  const tree=$('#readerfiles'),body=$('#readerbody'),search=$('#readerfind');
  let current,serial=0;
  const title=f=>f.member||r.products?.[f.file]||releaseName[f.file]||f.file;
  function draw(){
    const q=search.value.trim().toLowerCase();
    tree.innerHTML=groups.map(([label,entries],group)=>{
      if(!entries.length)return '';
      const list=all.filter(f=>f.group===group&&(title(f)+' '+f.file).toLowerCase().includes(q));
      if(!list.length)return '';
      return `<section><h4>${label}<small>${list.length}</small></h4>${list.map(f=>`<button type="button" data-index="${f.index}" title="${e(title(f))}" aria-current="${f===current}">${fileIcon(f.member||f.file)}<span>${e(title(f))}</span></button>`).join('')}</section>`;
    }).join('')||'<p class="hint">未找到匹配文件</p>';
  }
  async function open(item){
    if(!item||!body.isConnected)return;
    const seq=++serial;
    current=item;
    for(const btn of $$('button[data-index]',tree))btn.setAttribute('aria-current',String(+btn.dataset.index===item.index));
    body.innerHTML='<div class="boot">正在读取本版本文件…</div>';
    try{
      const f=await get('release_preview',{release,file:item.file,member:item.member});
      if(!body.isConnected||seq!==serial)return;
      const header=`<div class="filehead"><div class="between"><h4>${e(f.name)}</h4><div class="row">${f.content!=null?ib('copy','copy','复制所示原文','data-for="archivecontent"'):''}</div></div>
        <small>${S.bytes(f.size)} · 只读${f.truncated?' · 仅展示开头部分':''}${!item.member&&r.hashes?.[item.file]?' · SHA-256 '+e(r.hashes[item.file].slice(0,12)):''}</small></div>`;
      body.innerHTML=header+(f.image?`<div class="picture"><img alt="${e(f.name)}" src="${e(f.image)}"></div>`:
        f.content!=null?readText(f.name,f.content,'archivecontent'):empty('box','该文件无法以文本预览','请在版本页下载原文件。'));
      body.scrollTop=0;
    }catch(error){if(body.isConnected&&seq===serial)body.textContent=error.message;}
  }
  if(source){
    try{
      const data=await get('release_preview',{release,file:'source.zip'});
      if(!tree.isConnected)return;
      groups[2][1]=data.files.map(f=>f.name);
    }catch(error){
      if(!tree.isConnected)return;
      const err=document.createElement('p');err.className='warningbox';err.textContent=error.message;tree.before(err);
    }
  }
  groups.forEach(([,items],group)=>items.forEach(name=>all.push({index:all.length,group,file:group===2?'source.zip':name,member:group===2?name:null})));
  tree.onclick=event=>{const btn=event.target.closest('button[data-index]');if(btn)open(all[+btn.dataset.index]);};
  search.oninput=draw;
  draw();
  if(!all.length){body.textContent='当前归档没有可预览文件。';return;}
  await open(all.find(f=>f.file===el.dataset.file)||all.find(f=>f.member&&/(^|\/)readme\.md$/i.test(f.member))||
    all.find(f=>f.file==='product-brief.md')||all.find(f=>kind(f.file)==='markdown')||all[0]);
};
})(Studio);
