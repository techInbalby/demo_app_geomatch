/**
 * alignment.js — Owns Step 4 ("Spatial alignment") of the demo pipeline.
 *
 * Single-click flow:
 *   1. Run the alignment pipeline stage via PipelineRunner.
 *   2. On success, fetch the per-cand color map for the final post-alignment
 *      predictions (TP / FP / false_negative / no-match) and apply it to the
 *      already-loaded Source A layer.
 *   3. Render a compact summary card (mean residual, anchor count, P/R/F1 at
 *      the match threshold). No PR sweep, no sub-stage controls.
 *
 * Public surface (window.AlignmentStep):
 *   run()                  kick off the alignment pipeline + render results
 *   reset()                clear state (called from resetPipelineState)
 *   reapplyColors()        re-paint after a dataset switch (called from setPipelineFile)
 */
(function () {
  'use strict';

  function _btn()  { return document.getElementById('step-btn-4'); }
  function _info() { return document.getElementById('step-4-info-card'); }

  function _setInfoCard(html) {
    const el = _info();
    if (!el) return;
    el.style.display = html ? 'block' : 'none';
    el.innerHTML = html || '';
  }

  function _findCandLayer() {
    // The Source A layer currently visible in the viewer. Set by file-picker
    // selection; falls back to demo.js's `selectedFile` global.
    if (window.layerState) {
      const entry = Object.entries(window.layerState)
        .find(([, s]) => s && s.visible && s.source === 'A');
      if (entry) return entry[0];
    }
    return window.selectedFile || null;
  }

  async function _fetchJson(url) {
    const res = await fetch(url);
    if (!res.ok) {
      let detail; try { detail = (await res.json()).error || res.statusText; } catch { detail = res.statusText; }
      throw new Error(`${url} → ${detail}`);
    }
    return res.json();
  }

  async function _applyColors() {
    const candLayer = _findCandLayer();
    if (!candLayer || !window.viewer) {
      console.warn('[AlignmentStep] No visible Source A layer to recolor.');
      return;
    }
    const resp = await _fetchJson('/api/alignment/buildings/colors?stage=4d');
    const byNumeric = resp.cand_colors || {};

    // The backend keys colors by raw numeric BAG id (e.g. "0518100000203425")
    // because matches_by_cand.json comes from scored_pairs.joblib. The viewer's
    // entities are keyed by the CityJSON 1.1 object id which is BAG-prefixed
    // (e.g. "NL.IMBAG.Pand.0518100000203425-0"). Re-key the colors map by the
    // exact viewer buildingId so updateBuildingColors's direct lookup hits.
    const remapped = {};
    if (window.viewer.buildingEntities) {
      window.viewer.buildingEntities.forEach((_entities, viewerBuildingId) => {
        const m = String(viewerBuildingId).match(/(\d{10,})/);
        const numeric = m ? m[1] : String(viewerBuildingId);
        const color = byNumeric[numeric];
        if (color) remapped[viewerBuildingId] = color;
      });
    }

    if (typeof window.viewer.updateBuildingColors === 'function') {
      await window.viewer.updateBuildingColors(remapped, candLayer);
    }
  }

  async function _renderSummary() {
    let info = null, metrics = null;
    try { info    = await _fetchJson('/api/alignment/status'); }            catch (e) { /* tolerate */ }
    try { metrics = await _fetchJson('/api/alignment/matches/summary'); }   catch (e) { /* tolerate */ }

    const ai = info && info.alignment_info ? info.alignment_info : null;
    const mr = ai && ai.mean_residual_m != null ? ai.mean_residual_m.toFixed(2) + ' m' : 'n/a';
    const np = ai && ai.n_anchor_pairs    != null ? ai.n_anchor_pairs : 'n/a';
    const co = ai && ai.cutoff_m          != null ? ai.cutoff_m + ' m' : 'n/a';

    const pct = (x) => (typeof x === 'number' ? (x * 100).toFixed(1) + '%' : 'n/a');
    const tile = (label, value) =>
      `<div style="flex:1;min-width:0;text-align:center;background:#f1f5f9;border-radius:6px;padding:6px 2px;">` +
      `<div style="font-size:15px;font-weight:700;color:#0f172a;line-height:1.1;">${value}</div>` +
      `<div style="font-size:10px;color:#64748b;text-transform:uppercase;letter-spacing:.04em;">${label}</div></div>`;
    const row = (label, value) =>
      `<div style="display:flex;justify-content:space-between;gap:8px;padding:2px 0;">` +
      `<span style="color:#64748b;">${label}</span><strong>${value}</strong></div>`;
    const head = (t) =>
      `<div style="font-size:10px;font-weight:700;color:#64748b;text-transform:uppercase;letter-spacing:.05em;margin:10px 0 3px;">${t}</div>`;

    let metricsHtml = '';
    if (metrics && metrics.at_match_threshold) {
      const m = metrics.at_match_threshold;
      metricsHtml =
        `<div style="display:flex;gap:6px;margin-top:8px;">` +
        tile('Precision', pct(m.precision)) + tile('Recall', pct(m.recall)) + tile('F1', pct(m.f1)) +
        `</div>` +
        head('Data') +
        row('Index buildings', metrics.n_ground_truth_positive != null ? metrics.n_ground_truth_positive : 'n/a') +
        row('Candidates', metrics.n_candidates ? metrics.n_candidates : 'n/a') +
        head('Matches') +
        row('True matches', m.tp) + row('False matches', m.fp) + row('Missed', m.fn) +
        (metrics.one_to_many && metrics.one_to_many.n_cands
          ? row('Collapsed rows', `${metrics.one_to_many.n_cands} candidates → ${metrics.one_to_many.n_index} buildings`)
          : '');
    } else {
      metricsHtml = `<div style="margin-top:8px;color:#888;">No same-ID ground truth in this run.</div>`;
    }

    _setInfoCard(
      `<div style="font-weight:700;font-size:13px;color:#0f172a;">Alignment results</div>` +
      metricsHtml +
      head('Alignment') +
      row('Mean residual', mr) + row('Anchors used', np) + row('Distance cutoff', co)
    );
  }

  async function reapplyColors() {
    if (!window.pipelineState || !window.pipelineState.step4Completed) return;
    try { await _applyColors(); }
    catch (e) { console.error('[AlignmentStep] reapply failed:', e); }
  }

  function reset() {
    _setInfoCard('');
    const btn = _btn();
    if (btn) {
      btn.textContent = 'Run Alignment';
      btn.disabled = !(window.pipelineState && window.pipelineState.step3Completed);
      btn.style.background = '';
    }
    if (window.pipelineState) window.pipelineState.step4Completed = false;
  }

  // Pre-damaged inputs only (status.predamaged): until now the candidates were
  // drawn where the model saw them (rotated + shifted). Replace that layer by
  // the aligned variant so it visibly snaps onto the index.
  async function _snapToAlignedIfPredamaged() {
    let st = null;
    try { st = await _fetchJson('/api/alignment/status'); } catch (e) { return; }
    if (!st || !st.predamaged || !window.viewer) return;
    const layer = _findCandLayer();
    if (!layer) return;
    window.viewer.removeLayer(layer);
    window.viewer.loadCityJSON(layer, {
      append: true, source: 'A', url: '/api/alignment/cityjson?stage=aligned',
    });
    const t0 = Date.now();
    await new Promise((r) => setTimeout(r, 300));
    while (window.viewer.isLoading && Date.now() - t0 < 60000) {
      await new Promise((r) => setTimeout(r, 200));
    }
  }

  async function _onAlignmentDone() {
    try {
      await _snapToAlignedIfPredamaged();
      await _applyColors();
      await _renderSummary();
    } catch (e) {
      console.error('[AlignmentStep] post-run rendering failed:', e);
      _setInfoCard(`<span style="color:#c00;">Error rendering results: ${e.message || e}</span>`);
    }
    const btn = _btn();
    if (btn) {
      btn.textContent = 'Completed';
      btn.style.background = '#28a745';
      btn.disabled = true;
    }
    if (window.pipelineState) window.pipelineState.step4Completed = true;
    if (typeof window.updateViewerLegend === 'function') window.updateViewerLegend();
    if (typeof window.updatePipelineUI   === 'function') window.updatePipelineUI();
    window.dispatchEvent(new CustomEvent('alignment:done'));
  }

  function _onAlignmentProgress({ sub_stage, message, elapsed_s }) {
    if (typeof window.showLoading !== 'function') return;
    const label = sub_stage ? `[${sub_stage}] ${message || ''}` : (message || 'Running…');
    window.showLoading(`${label} (${elapsed_s || 0}s)`);
  }

  function _onAlignmentError({ error }) {
    if (typeof window.hideLoading === 'function') window.hideLoading();
    alert('Alignment failed: ' + error);
    const btn = _btn();
    if (btn) { btn.disabled = false; btn.textContent = 'Run Alignment'; }
    window.dispatchEvent(new CustomEvent('alignment:failed'));
  }

  async function run() {
    if (!window.PipelineRunner) {
      alert('PipelineRunner not available — page may not have finished loading.');
      return;
    }
    if (window.pipelineState && !window.pipelineState.step3Completed) {
      alert('Please complete Step 3 (Run Classifier) before running alignment.');
      return;
    }
    const btn = _btn();
    if (btn) { btn.textContent = 'Running…'; btn.disabled = true; }
    if (typeof window.showLoading === 'function') window.showLoading('Running spatial alignment…');

    // Pick up the current cutoff input so the pipeline can recompute when the
    // user changes it. Falls back to backend default if the input is missing
    // or unparseable.
    const cutoffInput = document.getElementById('cfg-align-cutoff');
    const cutoffVal   = cutoffInput ? parseFloat(cutoffInput.value) : NaN;
    const body = (Number.isFinite(cutoffVal) && cutoffVal > 0)
      ? { post_align_knn_cutoff: cutoffVal } : undefined;
    try {
      await window.PipelineRunner.start('alignment', {
        body,
        onProgress: _onAlignmentProgress,
        onComplete: async () => {
          if (typeof window.hideLoading === 'function') window.hideLoading();
          await _onAlignmentDone();
        },
        onError: _onAlignmentError,
      });
    } catch (e) {
      _onAlignmentError({ error: e.message || String(e) });
    }
  }

  window.AlignmentStep = { run, reset, reapplyColors };
})();
