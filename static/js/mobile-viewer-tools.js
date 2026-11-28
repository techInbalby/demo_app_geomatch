/**
 * mobile-viewer-tools.js
 *
 * Phone-only helpers inside the "3D Viewer" panel header, so the user does not
 * have to close and re-open panels all the time:
 *   - "Run all": clicks pipeline steps 1..4 one after another.
 *   - "Layers":  small popover with a checkbox per layer (load / unload).
 * Hidden on desktop via CSS. Reuses existing globals (toggleLayer, layerState,
 * allAvailableFiles) and the existing #step-btn-N buttons; changes no state itself.
 */
(function () {
  'use strict';

  let running = false;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const $ = (id) => document.getElementById(id);

  async function waitFor(cond, timeoutMs) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeoutMs) {
      if (cond()) return true;
      await sleep(400);
    }
    return false;
  }

  function stepDone(n) {
    const b = $('step-btn-' + n);
    return !!b && /completed/i.test(b.textContent || '');
  }

  function stepReady(n) {
    const b = $('step-btn-' + n);
    return !!b && !b.disabled && !stepDone(n);
  }

  function allLayerFiles() {
    const files = (typeof allAvailableFiles !== 'undefined' && allAvailableFiles) || { A: [], B: [] };
    return [
      ...(files.A || []).map((f) => ({ ...f, source: 'A' })),
      ...(files.B || []).map((f) => ({ ...f, source: 'B' })),
    ];
  }

  function isLoaded(path) {
    return typeof layerState !== 'undefined' && !!(layerState[path] && layerState[path].visible);
  }

  function setRunLabel(text, disabled) {
    // the phone map-header button and the sidebar button share the same state
    ['mvt-run-btn', 'run-all-btn'].forEach((id) => {
      const b = $(id);
      if (!b) return;
      b.textContent = (id === 'run-all-btn' && text === '▶ Run all') ? '▶ Run all steps' : text;
      b.disabled = !!disabled;
    });
  }

  async function runAll() {
    if (running) return;
    running = true;
    try {
      // Make sure the two layers are loaded (this also enables step 1).
      const files = allLayerFiles();
      files.forEach((f) => {
        if (!isLoaded(f.path) && typeof toggleLayer === 'function') toggleLayer(f.path, f.source, true);
      });
      for (let n = 1; n <= 4; n++) {
        if (stepDone(n)) continue;
        setRunLabel('Step ' + n + '/4…', true);
        const ok = await waitFor(() => stepReady(n), 60000);
        if (!ok) throw new Error('Step ' + n + ' is not available');
        $('step-btn-' + n).click();
        const finished = await waitFor(
          () => stepDone(n) || (n < 4 && stepReady(n + 1)),
          10 * 60 * 1000
        );
        if (!finished) throw new Error('Step ' + n + ' did not finish');
        await sleep(600);
      }
      setRunLabel('Done ✓', true);
      setTimeout(() => setRunLabel('▶ Run all', false), 2500);
    } catch (e) {
      console.error('[mobile-viewer-tools]', e);
      setRunLabel('▶ Run all', false);
      alert('Run all stopped: ' + (e.message || e));
    } finally {
      running = false;
      const b = $('mvt-run-btn');
      if (b && b.textContent.indexOf('Done') !== 0) b.disabled = false;
      refreshStepBtn();
    }
  }

  // ── Step-by-step: run only the NEXT pending step, so the map can be watched after each one ──
  const STEP_NAMES = ['', 'Features', 'Blocking', 'Matching', 'Alignment'];

  function nextStepNumber() {
    for (let n = 1; n <= 4; n++) if (!stepDone(n)) return n;
    return null;
  }

  function refreshStepBtn() {
    const b = $('mvt-step-btn');
    if (!b) return;
    const n = nextStepNumber();
    if (running || b.dataset.busy === '1') return;
    if (n === null) { b.textContent = 'All steps done ✓'; b.disabled = true; return; }
    b.textContent = '▶ Step ' + n + ': ' + STEP_NAMES[n];
    b.disabled = !stepReady(n) && n !== 1;
  }

  async function runNextStep() {
    if (running) return;
    const b = $('mvt-step-btn');
    const n = nextStepNumber();
    if (n === null || !b) return;
    running = true;
    b.dataset.busy = '1';
    b.disabled = true;
    b.textContent = 'Step ' + n + '…';
    const run = $('mvt-run-btn');
    if (run) run.disabled = true;
    try {
      if (n === 1) {                       // the first step needs both layers on the map
        allLayerFiles().forEach((f) => {
          if (!isLoaded(f.path) && typeof toggleLayer === 'function') toggleLayer(f.path, f.source, true);
        });
      }
      const ok = await waitFor(() => stepReady(n), 60000);
      if (!ok) throw new Error('Step ' + n + ' is not available yet');
      $('step-btn-' + n).click();
      const finished = await waitFor(() => stepDone(n) || (n < 4 && stepReady(n + 1)), 10 * 60 * 1000);
      if (!finished) throw new Error('Step ' + n + ' did not finish');
      await sleep(400);
    } catch (e) {
      console.error('[mobile-viewer-tools]', e);
      alert('Step stopped: ' + (e.message || e));
    } finally {
      running = false;
      b.dataset.busy = '';
      if (run) run.disabled = false;
      refreshStepBtn();
    }
  }

  function renderLayerMenu() {
    const menu = $('mvt-layer-menu');
    if (!menu) return;
    menu.innerHTML = '';
    allLayerFiles().forEach((f) => {
      const row = document.createElement('label');
      row.className = 'mvt-layer-row';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = isLoaded(f.path);
      cb.addEventListener('change', () => {
        if (typeof toggleLayer === 'function') toggleLayer(f.path, f.source, cb.checked);
      });
      const dot = document.createElement('span');
      dot.className = 'mvt-dot mvt-dot-' + f.source.toLowerCase();
      const name = document.createElement('span');
      name.className = 'mvt-layer-name';
      name.textContent = (f.source === 'A' ? 'Candidates (A)' : 'Index (B)');
      // transparency toggle (same as the legend's ◑ button)
      const dim = document.createElement('button');
      dim.type = 'button';
      dim.className = 'mvt-dim';
      dim.textContent = '◑';
      dim.title = 'Make layer transparent';
      const refreshDim = () => {
        const st = (typeof layerState !== 'undefined' && layerState[f.path]) || {};
        dim.classList.toggle('mvt-dim-on', !!st.dimmed);
        dim.disabled = !st.visible;
      };
      dim.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (typeof toggleLayerDimmed === 'function') toggleLayerDimmed(f.path);
        refreshDim();
      });
      cb.addEventListener('change', () => setTimeout(refreshDim, 50));
      refreshDim();
      row.append(cb, dot, name, dim);
      menu.appendChild(row);
    });
    renderStatusLegend();
  }

  // Colour legend ("Building status") copied from the page legend, so it is available inside this popover and
  // follows the pipeline state (it is re-copied whenever the page legend re-renders).
  function renderStatusLegend() {
    const menu = $('mvt-layer-menu');
    const src = $('viewer-legend-items');
    if (!menu || !src) return;
    const old = menu.querySelector('.mvt-status');
    if (old) old.remove();
    const wrap = document.createElement('div');
    wrap.className = 'mvt-status';
    let on = false;
    Array.from(src.children).forEach((k) => {
      if (k.classList.contains('viewer-legend-group')) on = /status/i.test(k.textContent);
      if (on) wrap.appendChild(k.cloneNode(true));
    });
    if (wrap.children.length) menu.appendChild(wrap);
  }

  function toggleLayerMenu() {
    const menu = $('mvt-layer-menu');
    if (!menu) return;
    const open = menu.style.display !== 'block';
    if (open) renderLayerMenu();
    menu.style.display = open ? 'block' : 'none';
  }

  function init() {
    const host = document.querySelector('#viewer-section .viewer-controls');
    if (!host || $('mvt-run-btn')) return;
    host.classList.add('mobile-viewer-tools');

    const run = document.createElement('button');
    run.type = 'button';
    run.id = 'mvt-run-btn';
    run.className = 'mvt-btn mvt-run';
    run.textContent = '▶ Run all';
    run.addEventListener('click', runAll);

    const lay = document.createElement('button');
    lay.type = 'button';
    lay.id = 'mvt-layers-btn';
    lay.className = 'mvt-btn';
    lay.textContent = '☰ Layers';
    lay.addEventListener('click', toggleLayerMenu);

    const menu = document.createElement('div');
    menu.id = 'mvt-layer-menu';
    menu.className = 'mvt-layer-menu';
    menu.style.display = 'none';

    const stepBtn = document.createElement('button');
    stepBtn.type = 'button';
    stepBtn.id = 'mvt-step-btn';
    stepBtn.className = 'mvt-btn mvt-step';
    stepBtn.addEventListener('click', runNextStep);

    host.append(run, stepBtn, lay, menu);
    refreshStepBtn();
    setInterval(refreshStepBtn, 1500);      // follows steps that were run from other places (pipeline panel, windows)

    const src = $('viewer-legend-items');
    if (src && window.MutationObserver) {
      new MutationObserver(() => { if (menu.style.display === 'block') renderStatusLegend(); })
        .observe(src, { childList: true });
    }
  }

  function initSidebarRunAll() {
    const b = $('run-all-btn');
    if (b && !b.dataset.wired) { b.dataset.wired = '1'; b.addEventListener('click', runAll); }
  }
  window.runAllSteps = runAll;
  document.addEventListener('DOMContentLoaded', initSidebarRunAll);
  if (document.readyState !== 'loading') initSidebarRunAll();
  document.addEventListener('DOMContentLoaded', init);
  if (document.readyState !== 'loading') init();
})();
