(() => {
  const launch = document.getElementById('cli-settings');
  if (!launch) return;
  const modal = document.createElement('dialog');
  modal.id = 'cli-registry';
  modal.innerHTML = `<style>
    #cli-registry{margin:auto;width:min(820px,95vw);max-height:90vh;overflow:auto;border:0;border-radius:18px;padding:24px;color:#17233c;background:white;box-shadow:0 18px 70px #13294a38}
    #cli-registry::backdrop{background:#101d3959}
    #cli-registry header,#cli-registry section>div{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
    #cli-registry h2{font-size:21px;font-weight:700;flex:1}
    #cli-registry section{border-top:1px solid #dce4ee;padding:15px 0}
    #cli-registry small,#cli-registry p{color:#52637a;font-size:13px;overflow-wrap:anywhere;margin:8px 0}
    #cli-registry input{border:1px solid #cbd5e1;border-radius:8px;flex:1;min-width:180px;padding:8px;font-size:13px}
    #cli-registry button{padding:7px 12px;background:#eff3fb;border-radius:8px;font-size:13px;color:#254b95}
    #cli-registry button.primary{background:#4338ca;color:white}
    #cli-registry button:disabled{opacity:.55}
    #cli-registry output{display:block;color:#155e75;font-size:13px;margin-top:5px}
  </style><header><h2>CLI 配置</h2><button>重新检测</button><button>关闭</button></header>
  <p></p><p>留空使用自动检测。连接测试会发送一条简短请求，使用本机登录。更换默认执行器或路径后，使用同一数据库重启工作台生效，启动参数优先。</p>
  <main></main><output role="status"></output>`;
  document.body.append(modal);
  const [scan, close] = modal.querySelectorAll('header button');
  const list = modal.querySelector('main'), notice = modal.querySelector('output');
  async function call(payload) {
    const res = await fetch('/workspace/cli-config',{method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    const data = await res.json();
    if (!res.ok) throw Error(data.message || '配置读取失败');
    return data;
  }
  function draw(data) {
    modal.querySelector('p').textContent = '当前执行器  ' + data.active + '　·　下次默认  ' + (data.default || '按启动参数');
    list.replaceChildren();
    for (const tool of data.tools) {
      const row = document.createElement('section');
      row.innerHTML = '<div><strong></strong><small></small></div><div><input spellcheck="false"></div><output role="status"></output>';
      row.querySelector('strong').textContent = tool.name;
      row.querySelector('small').textContent = (tool.supported?'主流程可选':'仅检测路径 · 尚未接入主流程') + '　' + (tool.path || '未检测到');
      const input=row.querySelector('input'), info=row.querySelector('output');
      input.value=tool.manual;
      input.placeholder='自动检测或填写 CLI 完整路径';
      input.setAttribute('aria-label',tool.name+' 程序路径');
      const ops = [['save','保存路径']];
      if(tool.key==='codex' && data.active==='codex'){
        info.textContent=data.access;
        ops.push(['permissions','复查当前执行器读写权限']);
      }
      if(tool.supported) ops.push(['probe','测试连接']);
      if(tool.supported && tool.key===data.active) ops.push(['project_probe','项目能力自检']);
      if(tool.supported) ops.push(['select','设为默认']);
      for(const [action,label] of ops){
        const btn=document.createElement('button');
        btn.textContent=label;
        if(action==='select') btn.className='primary';
        btn.onclick=async()=>{
          if(action==='project_probe' && !confirm('使用当前执行器在临时项目实测读写、命令和浏览器，可能消耗少量模型额度。继续吗？'))return;
          info.textContent='正在'+label+'…';
          row.querySelectorAll('button,input').forEach(b=>b.disabled=true);
          try {
            const result=await call({key:tool.key,path:input.value.trim(),action});
            if(action==='project_probe'){
              const cap=result.capabilities;
              const report=['读取','写入','终端','浏览器'].map((name,i)=>name+' '+(cap[['read','write','terminal','browser'][i]]?'通过':'未通过'));
              info.textContent=report.join('　·　')+'。命令和浏览器由工作台代执行。'+(cap.error||cap.browser_error||'');
            }
            else if(action==='permissions') info.textContent=result.status;
            else if(action==='probe') info.textContent='已收到有效回复';
            else {
              const updated=result.tools.find(t=>t.key===tool.key);
              row.querySelector('small').textContent=(tool.supported?'主流程可选':'仅检测路径 · 尚未接入主流程')+'　'+(updated.path || '未检测到');
              if(action==='select') modal.querySelector('p').textContent='当前执行器  '+result.active+'　·　下次默认  '+result.default;
              info.textContent='已保存。当前运行保持不变。';
            }
          } catch(err){info.textContent=err.message}
          finally{row.querySelectorAll('button,input').forEach(b=>b.disabled=false)}
        };
        input.parentElement.append(btn);
      }
      list.append(row);
    }
  }
  scan.onclick=async()=>{
    notice.textContent='正在检测…';
    try{draw(await call({}));notice.textContent=''}catch(err){notice.textContent=err.message}
  };
  close.onclick=()=>modal.close();
  launch.addEventListener('click',e=>{e.stopImmediatePropagation();modal.showModal();scan.click()},true);
})();
