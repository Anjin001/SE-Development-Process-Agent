/* Presentation state only. The existing workbench owns workflow state and actions. */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const body = document.body;
  const compact = matchMedia('(max-width: 700px)');
  const overlay = matchMedia('(max-width: 1199px)');
  const narrow = matchMedia('(max-width: 960px)');
  const nav = byId('left-sidebar');
  const panel = byId('right-steward-sidebar');
  const menu = byId('more-popover');
  const more = byId('btn-more-menu');
  const navButton = byId('btn-toggle-sidebar');
  const panelButton = byId('btn-toggle-right-sidebar');
  const tasks = byId('workbench-task-rail');
  const taskButton = byId('wb-task-toggle');
  const tabs = [...document.querySelectorAll('#wb-tabs .ws-tab')];
  const links = [...nav.querySelectorAll('[data-module], #wb-monitor')];
  const advancedButton = byId('wb-advanced-toggle');
  const advancedItems = byId('wb-advanced-items');
  const drawerClose = byId('wb-detail-close');
  const inspector = byId('graph-node-inspector');
  const graph = byId('panel-graph');
  const nodePanel = byId('wb-graph-details');
  let collapsed = narrow.matches;
  let desktopPanel = true;
  let drawer = null;
  let focusReturn = null;
  let previousView = '';
  let previousTab = '';
  let advancedRequested = false;
  let onAdvanced = false;

  function syncAdvanced(active) {
    if (active !== undefined) onAdvanced = Boolean(active && advancedItems.contains(active));
    const expanded = advancedRequested || onAdvanced;
    advancedItems.hidden = !expanded;
    advancedButton.setAttribute('aria-expanded', String(expanded));
    advancedButton.toggleAttribute('data-active-group', onAdvanced);
    if (onAdvanced) advancedButton.setAttribute('aria-disabled', 'true');
    else advancedButton.removeAttribute('aria-disabled');
    advancedButton.title = onAdvanced ? '高级工具 · 当前页面所在分组' : '高级工具';
  }

  advancedButton.addEventListener('click', () => {
    if (onAdvanced) return;
    advancedRequested = !advancedRequested;
    syncAdvanced();
  });

  function menuOpen(open, focus = false) {
    menu.hidden = !open;
    more.setAttribute('aria-expanded', String(open));
    if (focus) {
      if (open) {
        const controls = [...menu.querySelectorAll('select:enabled,button:enabled,a')];
        controls.find(el => el.getClientRects().length)?.focus();
      } else more.focus();
    }
  }
  more.addEventListener('click', () => menuOpen(menu.hidden));
  more.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); menuOpen(true, true); }
  });
  document.addEventListener('pointerdown', e => {
    if (!menu.hidden && !e.target.closest('.wb-more')) menuOpen(false);
  });
  document.addEventListener('focusin', e => {
    if (!menu.hidden && !e.target.closest('.wb-more')) menuOpen(false);
  });
  menu.addEventListener('click', e => {
    if (e.target.closest('button,a')) menuOpen(false, !document.querySelector('dialog[open]'));
  });
  // The project bridge can replace the select element during initialization.
  menu.addEventListener('change', e => {
    if (e.target.id === 'select-engine') menuOpen(false, true);
  });

  // Overlay drawers are modal only at the widths where they cover the workspace.
  function markModal(element, active) {
    if (active) {
      element.setAttribute('role', 'dialog');
      element.setAttribute('aria-modal', 'true');
    } else {
      element.removeAttribute('role');
      element.removeAttribute('aria-modal');
    }
  }
  function canFocus(element) {
    return element?.isConnected && element.getClientRects().length &&
      getComputedStyle(element).visibility === 'visible' &&
      !element.matches(':disabled') && !element.closest('[inert]');
  }
  function drawerTabStops(container) {
    const selector = 'a[href],button,input,select,textarea,summary,[tabindex],[contenteditable="true"]';
    return [...container.querySelectorAll(selector)]
      .filter(element => element.tabIndex >= 0 && canFocus(element))
      .sort((a,b) => (a.tabIndex || Infinity) - (b.tabIndex || Infinity));
  }

  function updateChrome() {
    const showNav = drawer === 'nav';
    const showPanel = overlay.matches ? drawer === 'panel' : desktopPanel;
    const rail = collapsed && !compact.matches;
    nav.classList.toggle('collapsed', rail);
    navButton.title = rail ? '展开导航栏' : '收起导航栏';
    navButton.setAttribute('aria-label', navButton.title);
    navButton.setAttribute('aria-expanded', String(!rail));
    body.classList.toggle('wb-nav-open', showNav);
    byId('wb-menu-open').setAttribute('aria-expanded', String(showNav));
    panel.classList.toggle('hidden', !showPanel);
    panelButton.setAttribute('aria-expanded', String(showPanel));
    byId('wb-scrim').hidden = !drawer;
    markModal(nav, showNav);
    markModal(panel, drawer === 'panel');
    byId('wb-main').inert = showNav;
    nav.inert = drawer === 'panel';
    byId('wb-header').inert = drawer === 'panel';
    byId('wb-stage').inert = drawer === 'panel';
  }
  function setDrawer(next, restore = true, trigger = document.activeElement) {
    const before = drawer;
    if (next && !before) focusReturn = trigger;
    drawer = next;
    updateChrome();
    if (next) {
      menuOpen(false);
      (next === 'nav' ? navButton : drawerClose).focus({preventScroll:true});
    } else if (before && restore) {
      // Graph selection redraws nodes; return to the newly selected button if the opener was a node.
      const graphReturn = focusReturn?.matches('.graph-node') ? graph.querySelector('.graph-node.selected') : null;
      const opener = graphReturn || focusReturn;
      const fallback = before === 'nav' ? (compact.matches ? byId('wb-menu-open') : navButton) : panelButton;
      (canFocus(opener) ? opener : fallback).focus({preventScroll:true});
      focusReturn = null;
    }
  }
  byId('wb-menu-open').addEventListener('click', event => setDrawer('nav', true, event.currentTarget));
  navButton.addEventListener('click', () => {
    if (compact.matches) setDrawer(null);
    else { collapsed = !collapsed; updateChrome(); }
  });
  panelButton.addEventListener('click', () => {
    if (overlay.matches) setDrawer('panel', true, panelButton);
    else { desktopPanel = !desktopPanel; updateChrome(); }
  });
  drawerClose.addEventListener('click', () => setDrawer(null));
  byId('wb-scrim').addEventListener('click', () => setDrawer(null));
  byId('wb-nav').addEventListener('click', event => {
    if (drawer === 'nav' && event.target.closest('.nav-item, #wb-monitor')) setDrawer(null);
  });
  document.addEventListener('keydown', e => {
    if (e.defaultPrevented || e.isComposing || document.querySelector('dialog[open]')) return;
    if (e.key === 'Escape' && (!menu.hidden || drawer)) {
      e.preventDefault();
      if (!menu.hidden) menuOpen(false, true);
      else setDrawer(null);
      return;
    }
    if (e.key !== 'Tab' || !drawer || e.altKey || e.ctrlKey || e.metaKey) return;
    const container = drawer === 'nav' ? nav : panel;
    const current = document.activeElement;
    const controls = drawerTabStops(container);
    if (!controls.length) {
      e.preventDefault();
      return;
    }
    const edge = e.shiftKey ? controls[0] : controls.at(-1);
    if (current === edge || !controls.includes(current)) {
      e.preventDefault();
      (e.shiftKey ? controls.at(-1) : controls[0]).focus();
    }
  });
  for (const rule of [compact, overlay, narrow]) {
    rule.addEventListener('change', () => {
      collapsed = narrow.matches;
      menuOpen(false);
      setDrawer(null);
    });
  }

  function showTasks(open) {
    tasks.hidden = !open;
    taskButton.setAttribute('aria-expanded', String(open));
  }
  taskButton.addEventListener('click', event => {
    const opening=tasks.hidden;
    showTasks(opening);
    if (opening && event.detail===0) byId('wb-task-search')?.focus({preventScroll:true});
  });
  tasks.addEventListener('click', event => {
    // Only choosing a task closes the compact list, not expanding a phase or clearing a search.
    if (overlay.matches && event.target.closest('[data-wb-task-id]')) {
      queueMicrotask(()=>{
        showTasks(false);
        taskButton.focus({preventScroll:true});
      });
    }
  },true);
  byId('wb-tabs').addEventListener('keydown', event => {
    const visible = tabs.filter(tab => !tab.disabled && tab.getClientRects().length);
    const i = visible.indexOf(event.target);
    if (i < 0) return;
    const destination = {
      ArrowRight: (i + 1) % visible.length,
      ArrowLeft: (i + visible.length - 1) % visible.length,
      Home: 0, End: visible.length - 1
    }[event.key];
    if (destination == null) return;
    event.preventDefault();
    visible[destination].focus();
    visible[destination].click();
  });

  function showDetails(section) {
    panel.dataset.panel = section;
    byId('wb-view-node').setAttribute('aria-pressed', String(section === 'node'));
    byId('wb-view-steward').setAttribute('aria-pressed', String(section === 'steward'));
    panel.scrollTop = 0;
  }
  function openNode(trigger) {
    showDetails('node');
    if (overlay.matches) setDrawer('panel',true,trigger);
    else { desktopPanel = true; updateChrome(); }
  }
  byId('wb-view-node').addEventListener('click', () => showDetails('node'));
  byId('wb-view-steward').addEventListener('click', () => showDetails('steward'));
  byId('wb-open-node').addEventListener('click', e=>openNode(e.currentTarget));
  // A graph click replaces its own node during render, so observe it in capture.
  graph.addEventListener('click', e => {
    const node=e.target.closest('.graph-node');
    if (node) openNode(node);
  }, true);

  function syncMode() {
    const source = body.dataset.wbSource;
    const model = byId('planner-model-mode').textContent.trim();
    const text = source === 'live' ? model :
      source === 'preview' ? '联调预览' : source === 'connecting' ? '正在连接工作台' :
      source === 'unavailable' ? '尚未连接工作台' : '演示模式 · 本地模拟';
    const button = byId('wb-mode');
    button.dataset.mode = source === 'live' ? (model.includes('模型已配置') ? 'configured' : 'local') :
      ['connecting','unavailable'].includes(source) ? 'local' : 'simulation';
    button.title = text + ' · 查看设置';
    button.setAttribute('aria-label', button.title);
    byId('wb-mode-text').textContent = text;
  }
  byId('wb-mode').addEventListener('click', () => {
    if (drawer) setDrawer(null);
    byId('planner-model-mode').click();
  });
  new MutationObserver(syncMode).observe(byId('planner-model-mode'), {childList: true});

  function syncPage() {
    const {wbView:view, wbTab:tab, wbWaiting:waiting} = body.dataset;
    const onGraph = view === 'workbench' && tab === 'graph' && waiting !== 'true';
    const onMonitor = view === 'workbench' && tab === 'monitor';
    const active = links.find(link => onMonitor ? link.id === 'wb-monitor' : link.dataset.module === view);
    syncAdvanced(active || null);
    for (const link of links) {
      if (active === link) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    if (active) {
      const title = active.getAttribute('aria-label');
      byId('page-title').textContent = title;
      document.title = title + ' · SE-Agent';
    }
    const progress = byId('progress-count').textContent.trim();
    byId('nav-breadcrumb').textContent = view === 'workbench'
      ? progress.replace('项任务已完成', '完成') : '';
    if (view !== previousView || tab !== previousTab) {
      if (drawer) setDrawer(null);
      if (view !== 'workbench' || previousView !== 'workbench') showTasks(false);
      if (previousView && view !== previousView) byId('module-dedicated-view').scrollTop = 0;
      previousView = view; previousTab = tab;
    }
    if (waiting === 'true') showTasks(false);
    for (const control of tabs) {
      const selected = control.dataset.tab === tab;
      control.setAttribute('aria-selected', String(selected));
      control.tabIndex = selected ? 0 : -1;
    }
    // Reuse the live inspector. Never copy generated controls or detach their handlers.
    if (onGraph && inspector.parentElement !== nodePanel) {
      nodePanel.append(inspector);
      showDetails('node');
    } else if (!onGraph && inspector.parentElement === nodePanel) {
      graph.insertBefore(inspector, byId('graph-demo-legend'));
      delete panel.dataset.panel;
    }
    syncMode();
  }
  document.addEventListener('wb:view', syncPage);
  updateChrome();
  showTasks(false);
  syncPage();
})();
