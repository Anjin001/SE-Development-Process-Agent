/* Shared by the desktop and the offline plan. Model data is never executable markup. */
const SEInterface=(()=>{
  const framePolicy=`<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none';form-action 'none';object-src 'none'">
    <style>
    *{box-sizing:border-box}body{margin:0;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;color:#162b46}
    button,input,select,textarea{font:inherit}button{cursor:pointer}button:disabled{cursor:default}
    [data-go]{cursor:pointer}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:3px solid #1561d6;outline-offset:2px}
    </style></head><body></body></html>`;
  function mount(host,model){
    const pages=model.pages,byId=new Map(pages.map(p=>[p.id,p]));
    const first=pages[0],inputs=new Map(),history=[];
    let current=first,ready=false;
    host.innerHTML=`<div class="uid-shell">
      <header class="uid-strap"><span class="uid-symbol" aria-hidden="true">◇</span>
        <div><strong>界面试用</strong><span class="uid-caption">使用示例数据，操作只在本次试用中生效</span></div>
        <code class="uid-fp" title="界面文档的 SHA-256"></code></header>
      <details class="uid-warnings" hidden><summary></summary><ul></ul></details>
      <div class="uid-content">
        <div class="uid-controls"><label class="uid-select">页面<select aria-label="试用页面"></select></label>
          <div class="uid-states" role="group" aria-label="页面状态"></div>
          <div class="uid-ops"><button type="button" data-mode="back" title="回到上一步">← 返回</button>
            <button type="button" data-mode="reset">重新试用</button></div></div>
        <div class="uid-strip"><span class="uid-note" role="status"></span>
          <select aria-label="试用窗口宽度"><option value="">适应宽度</option><option value="1280">1280 px</option><option value="820">820 px</option><option value="390">390 px</option></select></div>
        <div class="uid-stage"><iframe title="可交互的界面稿" sandbox="allow-same-origin" referrerpolicy="no-referrer"></iframe></div>
      </div>
      <details class="uid-notes"><summary>查看设计说明</summary><div></div></details>
    </div>`;
    const $=target=>host.querySelector(target);
    $('.uid-fp').textContent='稿件 '+model.fingerprint.slice(0,12);
    $('.uid-fp').title=model.fingerprint;
    $('.uid-notes div').textContent=model.notes;
    $('.uid-notes').hidden=!model.notes;
    if(model.warnings.length){
      $('.uid-warnings').hidden=false;
      $('.uid-warnings summary').textContent=`有 ${model.warnings.length} 项待核对 · ${model.warnings[0]}`;
      for(const text of model.warnings){const li=document.createElement('li');li.textContent=text;$('.uid-warnings ul').append(li);}
    }
    if(!first){
      $('.uid-content').hidden=true;
      $('.uid-notes').open=true;
      return;
    }
    const pageSelector=$('.uid-select select'),ops=$('.uid-ops'),stateBar=$('.uid-states');
    const frame=$('iframe'),back=ops.querySelector('[data-mode=back]'),note=$('.uid-note');
    for(const name of new Set(pages.map(x=>x.page)))pageSelector.add(new Option(name,name));
    function draw(){
      if(!ready)return;
      const doc=frame.contentDocument;
      if(!doc)return;
      const build=node=>{
        if(typeof node==='string')return doc.createTextNode(node);
        const el=doc.createElement(node.tag);
        for(const [k,v] of Object.entries(node.attrs))el.setAttribute(k,v);
        for(const child of node.children)el.append(build(child));
        if(el.hasAttribute('data-go')){
          if(!byId.has(el.dataset.go)){el.setAttribute('aria-disabled','true');el.setAttribute('disabled','');el.title='当前稿件缺少目标场景';}
          else if(el.tagName!=='BUTTON'){el.setAttribute('role','button');el.tabIndex=0;}
        }else if(el.tagName==='BUTTON'&&!el.hasAttribute('data-clear')){
          el.disabled=true;
          if(!el.title)el.title='本次原型未演示此操作';
        }
        if(el.matches('input,select,textarea')){
          el.autocomplete='off';
          if(el.name&&inputs.has(el.name)){
            const val=inputs.get(el.name);
            if(el.type==='checkbox')el.checked=val;
            else if(el.type==='radio')el.checked=val===el.value;
            else el.value=val;
          }
        }
        return el;
      };
      const tree=build(current.root);
      doc.body.replaceChildren(tree);
      fill(doc);
      pageSelector.value=current.page;
      stateBar.replaceChildren();
      const states=pages.filter(v=>v.page===current.page);
      if(states.length>6){
        const label=document.createElement('label'),select=document.createElement('select');
        label.textContent='试用状态 · '+states.length+' 种';
        for(const x of states)select.add(new Option(x.state,x.id));
        select.value=current.id;
        select.onchange=()=>{go(byId.get(select.value));stateBar.querySelector('select')?.focus({preventScroll:true});};
        label.append(select);stateBar.append(label);
      }else for(const x of states){
        const b=document.createElement('button');
        b.type='button';b.textContent=x.state;b.dataset.uid=x.id;
        b.setAttribute('aria-pressed',String(x===current));
        b.onclick=()=>go(x);stateBar.append(b);
      }
      back.disabled=!history.length;
      note.textContent=current.note||`正在试用 ${current.page} · ${current.state}`;
      frame.contentWindow.scrollTo(0,0);
    }
    function fill(doc){
      for(const el of doc.querySelectorAll('[data-show]')){
        if(!el.hasAttribute('data-original-text'))el.dataset.originalText=el.textContent;
        el.textContent=inputs.get(el.dataset.show)??el.dataset.originalText;
      }
    }
    function go(scene,remember=true){
      if(!scene)return;
      if(scene!==current&&remember)history.push(current);
      current=scene;draw();
    }
    pageSelector.onchange=()=>go(pages.find(x=>x.page===pageSelector.value));
    back.onclick=()=>go(history.pop(),false);
    ops.querySelector('[data-mode=reset]').onclick=()=>{history.length=0;inputs.clear();go(first,false);};
    $('.uid-strip select').onchange=ev=>{frame.style.width=ev.target.value?ev.target.value+'px':'100%';};
    frame.onload=()=>{
      const doc=frame.contentDocument;
      if(!doc||!doc.body||!doc.querySelector('meta[http-equiv]'))return;
      const style=doc.createElement('style');
      style.textContent=model.styles;
      doc.head.append(style);
      const retain=ev=>{
        const el=ev.target;
        if(!el.matches('input,select,textarea')||!el.name)return;
        if(el.type==='radio'&&!el.checked)return;
        inputs.set(el.name,el.type==='checkbox'?el.checked:el.value);
        fill(doc);
      };
      doc.addEventListener('input',retain);
      doc.addEventListener('change',retain);
      doc.addEventListener('keydown',ev=>{
        if(ev.key==='Escape'&&frame.closest('dialog[open]')){
          ev.preventDefault();
          frame.closest('dialog').querySelector('[data-action="close"]')?.click();
          return;
        }
        if(['Enter',' '].includes(ev.key)&&ev.target.matches('[data-go]:not(button,input,select,textarea)')){
          ev.preventDefault();ev.target.click();
        }
      });
      doc.addEventListener('click',ev=>{
        const el=ev.target.closest('[data-go],[data-clear]');
        if(!el||el.hasAttribute('disabled')||el.getAttribute('aria-disabled')==='true')return;
        ev.preventDefault();
        if(el.hasAttribute('data-clear'))inputs.clear();
        go(byId.get(el.dataset.go)||current);
      });
      ready=true;draw();
    };
    frame.srcdoc=framePolicy;
  }
  return {mount};
})();
