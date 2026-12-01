/* Seriesset Generator — Simple 4-Step Flow + Datacard */
const state = {
  bootstrap: null,
  inputDir: '',
  thumbDir: '',
  outputPath: '',
  datacardPath: '',
  lastAutoSeriessetId: '',
  lastAutoWebRoot: '',
  series: [],
  datacard: null,
  datacardDirty: false,
  injections: [],
  summary: null,
  warningsExpanded: false,
  selectedIndex: 0,
  page: 1,
  pageSize: 50,
  lastClickedSec: null,
  lightboxSec: null,
  browserTarget: null,
  browserPath: '',
};

const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function clone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function toast(msg, kind = 'ok') {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $('toast-container').appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(text || `HTTP ${res.status}`);
  }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function currentSeries() {
  return state.series[state.selectedIndex];
}

function getHiddenSet(series) {
  const deny = (series && series.visibilityPolicy && series.visibilityPolicy.deny) || [];
  return new Set(deny.map((n) => Number(n)));
}

function setHiddenSet(series, hiddenSet) {
  const nums = Array.from(hiddenSet).filter((n) => Number.isInteger(n) && n >= 0).sort((a, b) => a - b);
  if (!nums.length) {
    delete series.visibilityPolicy;
    return;
  }
  series.visibilityPolicy = {
    mode: 'allow',
    allow: [],
    deny: nums,
    updatedBy: (state.bootstrap && state.bootstrap.defaultUser) || 'ubuntu',
    updatedAt: new Date().toISOString(),
  };
}

function parseSectionRanges(raw) {
  const result = [];
  for (const part of String(raw || '').split(',')) {
    const token = part.trim();
    if (!token) continue;
    const m = token.match(/^(\d+)(?:\s*-\s*(\d+))?$/);
    if (!m) throw new Error(`Invalid section range: "${token}". Use e.g. 1-5, 37, 40`);
    const a = Number(m[1]);
    const b = m[2] ? Number(m[2]) : a;
    const low = Math.min(a, b);
    const high = Math.max(a, b);
    for (let n = low; n <= high; n++) result.push(n);
  }
  return result;
}

function formatNumberRanges(nums) {
  const sorted = Array.from(new Set(nums.map(Number))).sort((a, b) => a - b);
  if (!sorted.length) return '';
  const ranges = [];
  let start = sorted[0];
  let prev = sorted[0];
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i] === prev + 1) {
      prev = sorted[i];
    } else {
      ranges.push(start === prev ? `${start}` : `${start}-${prev}`);
      start = sorted[i];
      prev = sorted[i];
    }
  }
  ranges.push(start === prev ? `${start}` : `${start}-${prev}`);
  return ranges.join(', ');
}

function thumbUrl(series, thumbname) {
  const params = new URLSearchParams({
    inputDir: state.inputDir || '',
    dir: state.thumbDir || '',
    postfilepath: (series && series.postfilepath) || '',
    thumbname: thumbname || '',
  });
  return `/api/thumbnail?${params.toString()}`;
}

function filteredSections() {
  const s = currentSeries();
  if (!s) return [];
  const all = (s.sectionlist && s.sectionlist.section) || [];
  const hiddenSet = getHiddenSet(s);
  const q = $('sec-search').value.trim().toLowerCase();
  const onlyHidden = $('sec-only-hidden').checked;
  return all.filter((sec) => {
    if (onlyHidden && !hiddenSet.has(sec.secnumber)) return false;
    if (q && !`${sec.secnumber} ${sec.imgfname} ${sec.thumbname}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

function applyThumbExtToAll(ext) {
  if (ext !== '.jpg' && ext !== '.png') return;
  for (const s of state.series) {
    const secs = (s.sectionlist && s.sectionlist.section) || [];
    for (const sec of secs) {
      if (sec.thumbname) {
        sec.thumbname = sec.thumbname.replace(/\.(?:png|jpe?g)$/i, ext);
      }
    }
  }
}

function syncDatacardFromSeries() {
  const first = state.series[0] || {};
  if (!state.datacard) {
    state.datacard = {
      internal_id: first.seriessetID || '',
      num_sections: 0,
      thickness: '20.0',
      series_types: '',
      resolution: '0.92',
    };
  } else if (!state.datacardDirty && first.seriessetID) {
    state.datacard.internal_id = first.seriessetID;
  }
  const total = state.series.reduce(
    (sum, s) => sum + ((s.sectionlist && s.sectionlist.section && s.sectionlist.section.length) || 0),
    0,
  );
  const thickNum = Number(first.thickness ?? 20);
  state.datacard.num_sections = total;
  state.datacard.thickness = Number.isInteger(thickNum) ? thickNum.toFixed(1) : String(thickNum);
  state.datacard.resolution = String(first.resx ?? 0.92);
  state.datacard.series_types = state.series.map((s) => s.seriestypeName).filter(Boolean).join('; ');
}

function buildFinalDatacardObject() {
  const rawThickness = String((state.datacard && state.datacard.thickness) ?? '').trim();
  const rawRes = String((state.datacard && state.datacard.resolution) ?? '').trim();
  const rawTypes = String((state.datacard && state.datacard.series_types) ?? '').trim();
  const rawNum = state.datacard && state.datacard.num_sections;
  const dc = {
    internal_id: String((state.datacard && state.datacard.internal_id) || '').trim(),
    num_sections: rawNum === '' || rawNum === null || rawNum === undefined ? null : Number(rawNum),
    thickness: rawThickness || null,
    series_types: rawTypes || null,
    resolution: rawRes || null,
  };
  let k = 1;
  for (const inj of state.injections) {
    const construct = String(inj.construct || '').trim();
    const region = String(inj.region || '').trim();
    const hasCoords = [inj.ap, inj.ml, inj.si].some((v) => v !== '' && v !== null && v !== undefined);
    if (!construct && !region && !hasCoords) continue;
    const coords = [
      inj.ap === '' || inj.ap === null || inj.ap === undefined ? 0 : Number(inj.ap),
      inj.ml === '' || inj.ml === null || inj.ml === undefined ? 0 : Number(inj.ml),
      inj.si === '' || inj.si === null || inj.si === undefined ? 0 : Number(inj.si),
    ];
    dc[`construct_${k}`] = construct;
    dc[`AP_ML_SI_${k}`] = coords;
    dc[`region_${k}`] = region;
    k++;
  }
  return dc;
}

function deriveDatacardPathFromOutput(outPath) {
  if (!outPath) return '';
  if (outPath.toLowerCase().endsWith('.json')) {
    return outPath.slice(0, -5) + '_datacard.json';
  }
  return outPath + '_datacard.json';
}

function buildSummaryFromLoadedSeries(seriesList) {
  let selectedSections = 0;
  let preferredLossyCount = 0;
  let plainFallbackCount = 0;
  const gapsBySeries = {};
  for (const ser of seriesList) {
    const secs = (ser.sectionlist && ser.sectionlist.section) || [];
    selectedSections += secs.length;
    const nums = [];
    for (const sec of secs) {
      const fn = String(sec.imgfname || '').toLowerCase();
      if (fn.endsWith('_lossy.jp2')) preferredLossyCount++;
      else if (fn.endsWith('.jp2')) plainFallbackCount++;
      if (Number.isInteger(sec.secnumber)) nums.push(sec.secnumber);
    }
    const sorted = Array.from(new Set(nums)).sort((a, b) => a - b);
    const gaps = [];
    for (let i = 1; i < sorted.length; i++) {
      for (let g = sorted[i - 1] + 1; g < sorted[i]; g++) gaps.push(g);
    }
    if (gaps.length) gapsBySeries[ser.seriestypeName] = gaps;
  }
  return {
    selectedSections,
    preferredLossyCount,
    plainFallbackCount,
    ignoredLosslessCount: 0,
    gapsBySeries,
    unmatchedCount: 0,
    unmatchedFiles: [],
    unparsedFiles: [],
    unreadableFiles: [],
    duplicateWarnings: [],
    loadedFromFile: true,
  };
}

async function checkSavePathsStatus() {
  const hint = $('save-overwrite-hint');
  if (!hint || !state.series.length) return;
  const outPath = $('output-path').value.trim();
  const dcPath = $('dc-enabled').checked ? $('dc-output-path').value.trim() : '';
  if (!outPath && !dcPath) {
    hint.textContent = '';
    return;
  }
  try {
    const params = new URLSearchParams({ outputPath: outPath, datacardPath: dcPath });
    const res = await api(`/api/path-status?${params.toString()}`);
    const existing = [];
    if (res.outputExists) existing.push(outPath.split('/').pop() || 'seriesset JSON');
    if (res.datacardExists) existing.push(dcPath.split('/').pop() || 'datacard JSON');
    if (existing.length) {
      hint.className = 'small warn-text span-2';
      hint.textContent = `⚠ Existing file(s) found (${existing.join(', ')}) — saving will create a .bak backup and overwrite.`;
    } else {
      hint.className = 'small ok-text span-2';
      hint.textContent = 'New file(s) will be created.';
    }
  } catch {
    hint.textContent = '';
  }
}

/* -------------------- INIT & SCAN -------------------- */
async function init() {
  state.bootstrap = await api('/api/bootstrap');
}

function resetWorkspace() {
  state.inputDir = '';
  state.thumbDir = '';
  state.outputPath = '';
  state.datacardPath = '';
  state.lastAutoSeriessetId = '';
  state.lastAutoWebRoot = '';
  state.series = [];
  state.datacard = null;
  state.datacardDirty = false;
  state.injections = [];
  state.summary = null;
  state.warningsExpanded = false;
  state.selectedIndex = 0;
  state.page = 1;
  state.lastClickedSec = null;
  state.lightboxSec = null;

  $('scan-input-dir').value = '';
  $('opt-seriesset-id').value = '';
  $('opt-web-root').value = '';
  $('opt-thumb-dir').value = '';
  $('opt-thumb-ext').value = 'auto';
  $('thumb-found-hint').textContent = '';
  $('sec-search').value = '';
  $('sec-only-hidden').checked = false;
  $('hide-range-input').value = '';
  $('top-steps').classList.add('hidden');
  $('workspace').classList.add('hidden');
  $('empty-state').classList.remove('hidden');
}

async function runScan() {
  const inputDir = $('scan-input-dir').value.trim();
  if (!inputDir) return toast('Paste a brain images folder path first', 'err');

  const isNewFolder = Boolean(state.inputDir && inputDir !== state.inputDir);
  let requestedId = $('opt-seriesset-id').value.trim();
  let requestedRoot = $('opt-web-root').value.trim();
  if (isNewFolder) {
    if (requestedId === state.lastAutoSeriessetId) requestedId = '';
    if (requestedRoot === state.lastAutoWebRoot) requestedRoot = '';
  }

  const payload = {
    inputDir,
    seriessetID: requestedId || undefined,
    webRoot: requestedRoot || undefined,
    thumbExt: $('opt-thumb-ext').value || 'auto',
    thumbnailDir: $('opt-thumb-dir').value.trim() || undefined,
  };

  $('scan-progress').classList.remove('hidden');
  $('scan-progress-bar').style.width = '20%';
  $('scan-progress-msg').textContent = `Scanning ${inputDir}...`;

  try {
    const job = await api('/api/jobs/smart-scan', { method: 'POST', body: JSON.stringify(payload) });
    const timer = setInterval(async () => {
      try {
        const j = await api(`/api/jobs/${job.jobID}`);
        const p = j.progress || {};
        const pct = p.total > 0 ? Math.round((p.processed / p.total) * 100) : (j.status === 'completed' ? 100 : 25);
        $('scan-progress-bar').style.width = `${pct}%`;
        $('scan-progress-msg').textContent = p.message || j.status;

        if (j.status === 'completed' || j.status === 'failed') {
          clearInterval(timer);
          $('scan-progress').classList.add('hidden');
          if (j.status === 'failed' || !j.result) {
            return toast(j.error || 'Scan failed', 'err');
          }
          const res = j.result;
          if (isNewFolder) {
            state.injections = [];
            state.datacardDirty = false;
            state.warningsExpanded = false;
            state.lastClickedSec = null;
          }
          state.inputDir = res.inputDir;
          state.thumbDir = $('opt-thumb-dir').value.trim();
          state.outputPath = res.suggestedOutputPath;
          state.datacardPath = res.suggestedDatacardPath || deriveDatacardPathFromOutput(res.suggestedOutputPath);
          state.series = res.series || [];
          state.datacard = res.datacard || null;
          if (!state.datacard) syncDatacardFromSeries();
          state.summary = res.summary || null;
          state.selectedIndex = 0;
          state.page = 1;

          $('opt-seriesset-id').value = res.seriessetID;
          $('opt-web-root').value = res.webRoot;
          state.lastAutoSeriessetId = res.seriessetID;
          state.lastAutoWebRoot = res.webRoot;

          const tc = (res.summary && res.summary.availableThumbCounts) || {};
          $('thumb-found-hint').textContent = `(${tc.jpg || 0} .jpg, ${tc.png || 0} .png found)`;

          renderWorkspace();
          toast(`Ready: ${res.summary.selectedSections} sections across ${res.series.length} series`);
        }
      } catch (err) {
        clearInterval(timer);
        $('scan-progress').classList.add('hidden');
        toast(err.message, 'err');
      }
    }, 350);
  } catch (err) {
    $('scan-progress').classList.add('hidden');
    toast(err.message, 'err');
  }
}

/* -------------------- RENDER -------------------- */
function buildWarningsHtml(s) {
  if (!s) return '';
  const compactLines = [];
  const fullLines = [];
  let hasOverflow = false;

  const gaps = Object.entries(s.gapsBySeries || {}).filter(([, g]) => g.length);
  if (gaps.length) {
    const compactGapStr = gaps.map(([k, g]) => {
      const shortNums = g.slice(0, 6).join(', ');
      if (g.length > 6) hasOverflow = true;
      return `${esc(k)} (${esc(shortNums)}${g.length > 6 ? `, +${g.length - 6} more` : ''})`;
    }).join(', ');
    compactLines.push(`Missing section gaps: ${compactGapStr}`);
    fullLines.push(
      `<strong>Missing section gaps:</strong> ${gaps.map(([k, g]) => `${esc(k)} (${esc(formatNumberRanges(g))})`).join('; ')}`,
    );
  }

  if (s.unmatchedCount) {
    const files = s.unmatchedFiles || [];
    if (files.length > 3) hasOverflow = true;
    const sample = files.slice(0, 3).map(esc).join(', ');
    compactLines.push(`Skipped ${s.unmatchedCount} unmatched JP2 file(s)${sample ? `: ${sample}` : ''}`);
    if (files.length) fullLines.push(`<strong>Unmatched JP2 (${files.length}):</strong> ${files.map(esc).join(', ')}`);
  }

  const unparsed = s.unparsedFiles || [];
  if (unparsed.length) {
    if (unparsed.length > 3) hasOverflow = true;
    compactLines.push(`Skipped ${unparsed.length} file(s) without section number: ${unparsed.slice(0, 3).map(esc).join(', ')}`);
    fullLines.push(`<strong>No section number (${unparsed.length}):</strong> ${unparsed.map(esc).join(', ')}`);
  }

  const unreadable = s.unreadableFiles || [];
  if (unreadable.length) {
    if (unreadable.length > 3) hasOverflow = true;
    compactLines.push(`Unreadable JP2 header (${unreadable.length}): ${unreadable.slice(0, 3).map(esc).join(', ')}`);
    fullLines.push(`<strong>Unreadable JP2 (${unreadable.length}):</strong> ${unreadable.map(esc).join(', ')}`);
  }

  const dups = s.duplicateWarnings || [];
  if (dups.length) {
    if (dups.length > 3) hasOverflow = true;
    compactLines.push(`Duplicate section choices: ${dups.slice(0, 3).map(esc).join(' • ')}`);
    fullLines.push(`<strong>Duplicate section choices (${dups.length}):</strong><br/>${dups.map(esc).join('<br/>')}`);
  }

  if (!compactLines.length) return '';

  const toggleBtn = hasOverflow
    ? ` <button id="btn-toggle-warnings" class="btn btn-ghost btn-sm" style="margin-left:6px;">${state.warningsExpanded ? 'Show less' : 'Show all details'}</button>`
    : '';
  const body = state.warningsExpanded
    ? `${compactLines.join('<br/>')}${toggleBtn}<div class="warn-details">${fullLines.join('<br/>')}</div>`
    : `${compactLines.join('<br/>')}${toggleBtn}`;
  return body;
}

function renderWorkspace() {
  $('empty-state').classList.add('hidden');
  $('top-steps').classList.remove('hidden');
  $('workspace').classList.remove('hidden');
  $('output-path').value = state.outputPath;
  $('dc-output-path').value = state.datacardPath;

  const s = state.summary;
  const badges = [];
  if (s) {
    badges.push(`<span class="badge badge-info">${s.selectedSections} sections</span>`);
    if (s.preferredLossyCount) badges.push(`<span class="badge badge-ok">${s.preferredLossyCount} _lossy.jp2</span>`);
    if (s.plainFallbackCount) badges.push(`<span class="badge badge-ok">${s.plainFallbackCount} .jp2</span>`);
    if (s.ignoredLosslessCount) badges.push(`<span class="badge">${s.ignoredLosslessCount} lossless skipped</span>`);
    if (s.loadedFromFile) badges.push(`<span class="badge">Loaded from JSON</span>`);
  }
  $('scan-badges').innerHTML = badges.join('');

  const warnHtml = buildWarningsHtml(s);
  const warnBox = $('scan-warnings');
  warnBox.classList.toggle('hidden', !warnHtml);
  warnBox.innerHTML = warnHtml;

  $('series-pills').innerHTML = state.series.map((ser, idx) => {
    const count = (ser.sectionlist && ser.sectionlist.section && ser.sectionlist.section.length) || 0;
    const hiddenCount = getHiddenSet(ser).size;
    return `
      <button class="series-pill ${idx === state.selectedIndex ? 'active' : ''}" data-pick-series="${idx}">
        ${esc(ser.seriestypeName)} (${count}${hiddenCount ? `, ${hiddenCount} hidden` : ''})
      </button>
    `;
  }).join('');

  renderCurrentSeries();
  renderDatacard();
  checkSavePathsStatus();
}

function renderCurrentSeries() {
  const s = currentSeries();
  if (!s) return;

  $('cur-series-title').textContent = s.seriestypeName;
  $('ed-seriessetID').value = s.seriessetID || '';
  $('ed-seriestypeName').value = s.seriestypeName || '';
  $('ed-seriesID').value = s.seriesID ?? 1;
  $('ed-orientation').value = s.orientation || 'coronal';
  $('ed-species').value = s.species || 'mouse';
  $('ed-bitdepth').value = s.bitdepth ?? 8;
  $('ed-thickness').value = s.thickness ?? 20;
  $('ed-nchannels').value = s.nchannels ?? 3;
  $('ed-resx').value = s.resx ?? 0.92;
  $('ed-resy').value = s.resy ?? 0.92;
  $('ed-postfilepath').value = s.postfilepath || '';

  const cp = s.colorPreset || { mode: 'rgb', gamma: 1, red: { min: 0, max: 255 }, green: { min: 0, max: 255 }, blue: { min: 0, max: 255 } };
  s.colorPreset = cp;
  $('ed-cp-mode').value = cp.mode || 'rgb';
  $('ed-cp-gamma').value = cp.gamma ?? 1;
  const isGray = cp.mode === 'grayscale';
  $('ed-cp-gray-wrap').classList.toggle('hidden', !isGray);
  $('ed-cp-rgb-wrap').classList.toggle('hidden', isGray);
  if (isGray) {
    $('ed-cp-gray-min').value = (cp.gray && cp.gray.min) ?? 0;
    $('ed-cp-gray-max').value = (cp.gray && cp.gray.max) ?? 2000;
  } else {
    for (const ch of ['red', 'green', 'blue']) {
      $(`ed-cp-${ch}-min`).value = (cp[ch] && cp[ch].min) ?? 0;
      $(`ed-cp-${ch}-max`).value = (cp[ch] && cp[ch].max) ?? 255;
    }
  }

  let matchedQuick = '';
  if (isGray && cp.gray) {
    if (Number(cp.gray.min) === 0 && Number(cp.gray.max) === 2000) matchedQuick = 'gray2000';
    else if (Number(cp.gray.min) === 0 && Number(cp.gray.max) === 45000) matchedQuick = 'gray45000';
  } else if (!isGray && cp.red && cp.green && cp.blue) {
    const mins = [cp.red.min, cp.green.min, cp.blue.min].map(Number);
    const maxs = [cp.red.max, cp.green.max, cp.blue.max].map(Number);
    if (mins.every((v) => v === 0) && maxs.every((v) => v === 255)) matchedQuick = 'rgb255';
    else if (mins.every((v) => v === 0) && maxs.every((v) => v === 4000)) matchedQuick = 'rgb4000';
  }
  document.querySelectorAll('[data-cp-quick]').forEach((btn) => {
    btn.classList.toggle('active-chip', btn.dataset.cpQuick === matchedQuick);
  });

  renderSectionsTable();
}

function renderDatacard() {
  const enabled = $('dc-enabled').checked;
  $('dc-body').classList.toggle('hidden', !enabled);
  $('dc-path-wrap').classList.toggle('hidden', !enabled);
  $('btn-download-dc').classList.toggle('hidden', !enabled);
  if (!state.datacard) syncDatacardFromSeries();

  $('dc-internal-id').value = state.datacard.internal_id || '';
  $('dc-num-sections').value = state.datacard.num_sections ?? 0;
  $('dc-thickness').value = state.datacard.thickness || '20.0';
  $('dc-resolution').value = state.datacard.resolution || '0.92';
  $('dc-series-types').value = state.datacard.series_types || '';

  const wrap = $('dc-injections');
  if (!state.injections.length) {
    wrap.innerHTML = '<p class="muted small" style="margin-top:8px;">No injections added (click <strong>+ Add Injection</strong> if this brain has tracer/AAV injections).</p>';
    return;
  }
  wrap.innerHTML = state.injections.map((inj, idx) => `
    <div class="inj-row">
      <span class="muted small" style="padding-bottom:8px;">#${idx + 1}</span>
      <div class="field">
        <label>construct_${idx + 1}</label>
        <input type="text" list="dl-construct" data-inj="${idx}" data-ifield="construct" value="${esc(inj.construct)}" placeholder="e.g. CTb, AAV-tdTOM" />
      </div>
      <div class="field">
        <label>AP</label>
        <input type="number" step="any" data-inj="${idx}" data-ifield="ap" value="${esc(inj.ap)}" placeholder="e.g. -4.5" />
      </div>
      <div class="field">
        <label>ML</label>
        <input type="number" step="any" data-inj="${idx}" data-ifield="ml" value="${esc(inj.ml)}" placeholder="e.g. -0.8" />
      </div>
      <div class="field">
        <label>SI</label>
        <input type="number" step="any" data-inj="${idx}" data-ifield="si" value="${esc(inj.si)}" placeholder="e.g. 2.25" />
      </div>
      <div class="field">
        <label>region_${idx + 1}</label>
        <input type="text" data-inj="${idx}" data-ifield="region" value="${esc(inj.region)}" placeholder="e.g. Visual area 2" />
      </div>
      <button class="btn btn-ghost btn-sm" data-remove-inj="${idx}">&times;</button>
    </div>
  `).join('');
}

function renderSectionsTable() {
  const s = currentSeries();
  if (!s) return;
  const all = (s.sectionlist && s.sectionlist.section) || [];
  const hiddenSet = getHiddenSet(s);
  const filtered = filteredSections();

  $('sec-stats').textContent = `${all.length} sections • ${hiddenSet.size} hidden (click thumb to zoom, Shift-click Hide for range)`;
  const totalPages = Math.max(1, Math.ceil(filtered.length / state.pageSize));
  if (state.page > totalPages) state.page = totalPages;
  const start = (state.page - 1) * state.pageSize;
  const slice = filtered.slice(start, start + state.pageSize);
  $('page-info').textContent = `Page ${state.page} / ${totalPages}`;

  $('sec-tbody').innerHTML = slice.map((sec) => {
    const isHidden = hiddenSet.has(sec.secnumber);
    const src = thumbUrl(s, sec.thumbname);
    return `
      <tr class="${isHidden ? 'row-hidden' : ''}">
        <td><strong>${sec.secnumber}</strong></td>
        <td><img class="thumb-preview" data-lightbox-sec="${sec.secnumber}" src="${esc(src)}" alt="" title="Click to preview section ${sec.secnumber}" onerror="this.style.opacity=0.15" /></td>
        <td class="small">
          <div><code>${esc(sec.imgfname)}</code></div>
          <div class="muted">${esc(sec.thumbname)}</div>
        </td>
        <td class="small">${sec.width} &times; ${sec.height}</td>
        <td><input type="checkbox" data-hide-sec="${sec.secnumber}" ${isHidden ? 'checked' : ''} /></td>
      </tr>
    `;
  }).join('');
}

/* -------------------- LIGHTBOX -------------------- */
function getLightboxList() {
  const s = currentSeries();
  if (!s) return [];
  const filtered = filteredSections();
  if (filtered.some((sec) => sec.secnumber === state.lightboxSec)) return filtered;
  return (s.sectionlist && s.sectionlist.section) || [];
}

function renderLightbox() {
  const s = currentSeries();
  if (!s || state.lightboxSec === null) return;
  const list = getLightboxList();
  const idx = list.findIndex((sec) => sec.secnumber === state.lightboxSec);
  if (idx < 0) return;
  const sec = list[idx];
  const hiddenSet = getHiddenSet(s);
  const isHidden = hiddenSet.has(sec.secnumber);

  $('lb-title').textContent = `${s.seriestypeName} — Section ${sec.secnumber}`;
  $('lb-sub').textContent = `${idx + 1} of ${list.length}`;
  $('lb-meta').textContent = `${sec.imgfname} • ${sec.width} × ${sec.height}`;
  $('lb-hidden-badge').classList.toggle('hidden', !isHidden);
  $('lb-toggle-hide').textContent = isHidden ? 'Unhide Section' : 'Hide Section';
  $('lb-prev').disabled = idx <= 0;
  $('lb-next').disabled = idx >= list.length - 1;

  const img = $('lb-img');
  const missing = $('lb-missing');
  img.classList.remove('hidden');
  missing.classList.add('hidden');
  img.onerror = () => {
    img.classList.add('hidden');
    missing.classList.remove('hidden');
  };
  img.src = thumbUrl(s, sec.thumbname);
}

function openLightbox(secnum) {
  state.lightboxSec = Number(secnum);
  $('modal-lightbox').classList.remove('hidden');
  renderLightbox();
}

function closeLightbox() {
  state.lightboxSec = null;
  $('modal-lightbox').classList.add('hidden');
}

function stepLightbox(delta) {
  const list = getLightboxList();
  const idx = list.findIndex((sec) => sec.secnumber === state.lightboxSec);
  const next = list[idx + delta];
  if (!next) return;
  state.lightboxSec = next.secnumber;
  renderLightbox();
}

/* -------------------- SAVE / DOWNLOAD -------------------- */
async function saveJson() {
  const path = $('output-path').value.trim();
  if (!path) return toast('Enter a Seriesset JSON file path', 'err');
  try {
    const res = await api('/api/seriesset/save', {
      method: 'POST',
      body: JSON.stringify({
        path,
        topLevel: 'array',
        backup: true,
        series: state.series,
      }),
    });
    state.outputPath = res.path;

    if ($('dc-enabled').checked) {
      const dcPath = $('dc-output-path').value.trim() || deriveDatacardPathFromOutput(res.path);
      const dcRes = await api('/api/datacard/save', {
        method: 'POST',
        body: JSON.stringify({
          path: dcPath,
          backup: true,
          datacard: buildFinalDatacardObject(),
        }),
      });
      state.datacardPath = dcRes.path;
      toast(`Saved ${res.path} + ${dcRes.path}`);
    } else {
      toast(`Saved ${res.path}`);
    }
    checkSavePathsStatus();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function openBrowser(target, initialPath = '') {
  state.browserTarget = target;
  state.browserPath = initialPath;
  $('modal-browser').classList.remove('hidden');
  await browseTo(initialPath);
}

async function browseTo(path) {
  try {
    const data = await api(`/api/browse?path=${encodeURIComponent(path || '')}`);
    state.browserPath = data.path;
    $('browser-path-input').value = data.path;
    $('browser-summary').textContent = `${data.directories.length} folders • ${data.directJp2Count} JP2s here`;
    $('browser-roots').innerHTML = (data.mountCandidates || [])
      .map((m) => `<button class="chip" data-browse-jump="${esc(m)}">${esc(m)}</button>`)
      .join('');
    $('browser-list').innerHTML = data.directories.map((d) => `
      <div class="browser-item" data-browse-jump="${esc(d.path)}">
        <span>📁 ${esc(d.name)}</span>
        <span class="small muted">open</span>
      </div>
    `).join('') || '<div class="browser-item muted">No subfolders</div>';
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* -------------------- EVENTS -------------------- */
$('btn-smart-scan').onclick = runScan;
$('btn-reset-all').onclick = resetWorkspace;
$('scan-input-dir').addEventListener('keydown', (e) => { if (e.key === 'Enter') runScan(); });
$('btn-browse-input').onclick = () => openBrowser('scan-input-dir', $('scan-input-dir').value.trim());
$('btn-browse-thumb').onclick = () => openBrowser('opt-thumb-dir', $('opt-thumb-dir').value.trim());
$('btn-browse-save').onclick = () => openBrowser('output-path', (state.bootstrap && state.bootstrap.defaultOutputDir) || '');
$('btn-browse-dc').onclick = () => openBrowser('dc-output-path', (state.bootstrap && state.bootstrap.defaultDatacardDir) || (state.bootstrap && state.bootstrap.defaultOutputDir) || '');

$('ss-upload').onchange = (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  file.text().then((txt) => {
    const parsed = JSON.parse(txt);
    const loadedSeries = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.series) ? parsed.series : null);
    if (!loadedSeries || !loadedSeries.length || !loadedSeries[0].sectionlist || !Array.isArray(loadedSeries[0].sectionlist.section)) {
      throw new Error('Invalid seriesset JSON (expected a non-empty array of series)');
    }
    const id = String(loadedSeries[0].seriessetID || '').trim() || file.name.replace(/^seriesset/i, '').replace(/\.json$/i, '');
    const webRoot = String(loadedSeries[0].postfilepath || '');
    const outDir = (state.bootstrap && state.bootstrap.defaultOutputDir) || '';
    const dcDir = (state.bootstrap && state.bootstrap.defaultDatacardDir) || outDir;

    state.series = loadedSeries;
    state.summary = buildSummaryFromLoadedSeries(loadedSeries);
    state.warningsExpanded = false;
    state.selectedIndex = 0;
    state.page = 1;
    state.lastClickedSec = null;
    state.datacardDirty = false;
    state.injections = [];
    state.datacard = null;
    syncDatacardFromSeries();

    state.outputPath = outDir ? `${outDir}/${file.name}` : file.name;
    const dcFile = deriveDatacardPathFromOutput(file.name);
    state.datacardPath = dcDir ? `${dcDir}/${dcFile}` : dcFile;

    $('opt-seriesset-id').value = id;
    $('opt-web-root').value = webRoot;
    state.lastAutoSeriessetId = id;
    state.lastAutoWebRoot = webRoot;

    renderWorkspace();
    toast(`Loaded ${loadedSeries.length} series (${state.summary.selectedSections} sections) from ${file.name}`);
  }).catch((err) => toast(err.message, 'err'));
};

$('opt-thumb-ext').onchange = (e) => {
  if (!state.series.length) return;
  if (e.target.value === '.jpg' || e.target.value === '.png') {
    applyThumbExtToAll(e.target.value);
    renderSectionsTable();
    toast(`Updated thumbnails to ${e.target.value}`);
  } else {
    runScan();
  }
};

$('opt-seriesset-id').onchange = (e) => {
  const val = e.target.value.trim();
  if (!val || !state.series.length) return;
  for (const s of state.series) s.seriessetID = val;
  if (state.datacard && !state.datacardDirty) state.datacard.internal_id = val;
  const dir = state.outputPath.includes('/') ? state.outputPath.slice(0, state.outputPath.lastIndexOf('/')) : '';
  state.outputPath = dir ? `${dir}/seriesset${val}.json` : `seriesset${val}.json`;
  const dcDir = state.datacardPath.includes('/') ? state.datacardPath.slice(0, state.datacardPath.lastIndexOf('/')) : dir;
  state.datacardPath = dcDir ? `${dcDir}/seriesset${val}_datacard.json` : `seriesset${val}_datacard.json`;
  renderWorkspace();
};

$('opt-web-root').onchange = (e) => {
  const raw = e.target.value.trim();
  if (!raw || !state.series.length) return;
  const newRoot = raw.endsWith('/') ? raw : `${raw}/`;
  for (const s of state.series) {
    const oldRoot = s.postfilepath || '';
    s.postfilepath = newRoot;
    for (const sec of (s.sectionlist && s.sectionlist.section) || []) {
      if (oldRoot && sec.imgfname.startsWith(oldRoot)) sec.imgfname = newRoot + sec.imgfname.slice(oldRoot.length);
      if (oldRoot && sec.thumbname.startsWith(oldRoot)) sec.thumbname = newRoot + sec.thumbname.slice(oldRoot.length);
    }
  }
  renderWorkspace();
};

$('output-path').onchange = (e) => {
  state.outputPath = e.target.value.trim();
  const sameDir = !state.bootstrap || state.bootstrap.defaultDatacardDir === state.bootstrap.defaultOutputDir;
  if (sameDir) {
    state.datacardPath = deriveDatacardPathFromOutput(state.outputPath);
  } else {
    const base = deriveDatacardPathFromOutput(state.outputPath.split('/').pop() || 'seriesset.json');
    state.datacardPath = `${state.bootstrap.defaultDatacardDir}/${base}`;
  }
  $('dc-output-path').value = state.datacardPath;
  checkSavePathsStatus();
};

$('dc-output-path').onchange = (e) => {
  state.datacardPath = e.target.value.trim();
  checkSavePathsStatus();
};

$('btn-copy-meta-all').onclick = () => {
  const cur = currentSeries();
  if (!cur) return;
  for (const s of state.series) {
    for (const k of ['seriessetID', 'orientation', 'species', 'bitdepth', 'thickness', 'nchannels', 'resx', 'resy']) {
      s[k] = cur[k];
    }
  }
  syncDatacardFromSeries();
  renderWorkspace();
  toast('Applied metadata to all series');
};

$('btn-copy-cp-all').onclick = () => {
  const cur = currentSeries();
  if (!cur) return;
  for (const s of state.series) s.colorPreset = clone(cur.colorPreset);
  renderWorkspace();
  toast('Applied color preset to all series');
};

$('dc-enabled').onchange = () => {
  renderDatacard();
  checkSavePathsStatus();
};
$('btn-add-inj').onclick = () => {
  state.injections.push({ construct: '', ap: '', ml: '', si: '', region: '' });
  renderDatacard();
};

$('dc-upload').onchange = (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  file.text().then((txt) => {
    const parsed = JSON.parse(txt);
    state.datacardDirty = true;
    state.datacard = {
      internal_id: parsed.internal_id || (state.datacard && state.datacard.internal_id) || '',
      num_sections: parsed.num_sections ?? (state.datacard && state.datacard.num_sections) ?? 0,
      thickness: parsed.thickness ?? '20.0',
      series_types: parsed.series_types ?? '',
      resolution: parsed.resolution ?? '0.46',
    };
    const indices = new Set();
    for (const key of Object.keys(parsed)) {
      const m = key.match(/^(?:construct|AP_ML_SI|region)_(\d+)$/);
      if (m) indices.add(Number(m[1]));
    }
    state.injections = Array.from(indices).sort((a, b) => a - b).map((idx) => {
      const coords = Array.isArray(parsed[`AP_ML_SI_${idx}`]) ? parsed[`AP_ML_SI_${idx}`] : [0, 0, 0];
      return {
        construct: parsed[`construct_${idx}`] || '',
        ap: coords[0] ?? 0,
        ml: coords[1] ?? 0,
        si: coords[2] ?? 0,
        region: parsed[`region_${idx}`] || '',
      };
    });
    renderDatacard();
    toast(`Loaded datacard ${file.name}`);
  }).catch((err) => toast(err.message, 'err'));
};

$('btn-hide-range').onclick = () => {
  const s = currentSeries();
  if (!s) return;
  try {
    const nums = parseSectionRanges($('hide-range-input').value);
    if (!nums.length) return;
    const set = getHiddenSet(s);
    for (const n of nums) set.add(n);
    setHiddenSet(s, set);
    $('hide-range-input').value = '';
    renderWorkspace();
    toast(`Hid ${nums.length} section number(s)`);
  } catch (err) {
    toast(err.message, 'err');
  }
};

$('btn-unhide-all').onclick = () => {
  const s = currentSeries();
  if (!s) return;
  setHiddenSet(s, new Set());
  state.lastClickedSec = null;
  renderWorkspace();
  toast('All sections visible');
};

$('btn-prev-page').onclick = () => { if (state.page > 1) { state.page--; renderSectionsTable(); } };
$('btn-next-page').onclick = () => { state.page++; renderSectionsTable(); };
$('sec-search').oninput = () => { state.page = 1; renderSectionsTable(); };
$('sec-only-hidden').onchange = () => { state.page = 1; renderSectionsTable(); };

function renderPreviewModal(which = 'seriesset') {
  const showDc = which === 'datacard' && $('dc-enabled').checked;
  $('pv-tab-seriesset').className = `btn btn-sm ${showDc ? 'btn-ghost' : 'btn-primary'}`;
  $('pv-tab-datacard').className = `btn btn-sm ${showDc ? 'btn-primary' : 'btn-ghost'}`;
  $('pv-tab-datacard').classList.toggle('hidden', !$('dc-enabled').checked);
  if (showDc) {
    $('pv-path').textContent = $('dc-output-path').value.trim() || 'seriesset_datacard.json';
    $('pv-code').textContent = JSON.stringify(buildFinalDatacardObject(), null, 2);
  } else {
    $('pv-path').textContent = $('output-path').value.trim() || 'seriesset.json';
    $('pv-code').textContent = JSON.stringify(state.series, null, 2);
  }
}

$('btn-preview-json').onclick = () => {
  renderPreviewModal('seriesset');
  $('modal-preview').classList.remove('hidden');
};
$('pv-tab-seriesset').onclick = () => renderPreviewModal('seriesset');
$('pv-tab-datacard').onclick = () => renderPreviewModal('datacard');
$('pv-close').onclick = () => $('modal-preview').classList.add('hidden');
$('pv-cancel').onclick = () => $('modal-preview').classList.add('hidden');
$('pv-copy').onclick = () => {
  navigator.clipboard.writeText($('pv-code').textContent);
  toast('Copied JSON');
};
$('pv-save').onclick = async () => {
  await saveJson();
  $('modal-preview').classList.add('hidden');
};

$('lb-close').onclick = closeLightbox;
$('lb-done').onclick = closeLightbox;
$('lb-prev').onclick = () => stepLightbox(-1);
$('lb-next').onclick = () => stepLightbox(1);
$('lb-toggle-hide').onclick = () => {
  const s = currentSeries();
  if (!s || state.lightboxSec === null) return;
  const set = getHiddenSet(s);
  if (set.has(state.lightboxSec)) set.delete(state.lightboxSec);
  else set.add(state.lightboxSec);
  setHiddenSet(s, set);
  renderWorkspace();
  renderLightbox();
};

$('btn-save').onclick = saveJson;
$('btn-download').onclick = () => {
  const blob = new Blob([JSON.stringify(state.series, null, 2) + '\n'], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = ($('output-path').value.split('/').pop() || 'seriesset.json');
  a.click();
};
$('btn-download-dc').onclick = () => {
  const dc = buildFinalDatacardObject();
  const blob = new Blob([JSON.stringify(dc, null, 2) + '\n'], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = ($('dc-output-path').value.split('/').pop() || 'seriesset_datacard.json');
  a.click();
};

// Browser modal
$('browser-go').onclick = () => browseTo($('browser-path-input').value.trim());
$('browser-up').onclick = () => {
  const parts = state.browserPath.split('/').filter(Boolean);
  parts.pop();
  browseTo('/' + parts.join('/'));
};
$('browser-select-current').onclick = () => {
  if (state.browserTarget === 'output-path') {
    const file = $('output-path').value.split('/').pop() || 'seriesset.json';
    $('output-path').value = `${state.browserPath}/${file}`;
    state.outputPath = $('output-path').value;
    if (!state.bootstrap || state.bootstrap.defaultDatacardDir === state.bootstrap.defaultOutputDir) {
      state.datacardPath = deriveDatacardPathFromOutput(state.outputPath);
      $('dc-output-path').value = state.datacardPath;
    }
    checkSavePathsStatus();
  } else if (state.browserTarget === 'dc-output-path') {
    const file = $('dc-output-path').value.split('/').pop() || 'seriesset_datacard.json';
    $('dc-output-path').value = `${state.browserPath}/${file}`;
    state.datacardPath = $('dc-output-path').value;
    checkSavePathsStatus();
  } else {
    $(state.browserTarget).value = state.browserPath;
  }
  $('modal-browser').classList.add('hidden');
};
$('browser-close').onclick = () => $('modal-browser').classList.add('hidden');
$('browser-cancel').onclick = () => $('modal-browser').classList.add('hidden');

document.addEventListener('click', (e) => {
  if (e.target.classList && e.target.classList.contains('modal-backdrop')) {
    const modal = e.target.closest('.modal');
    if (modal) {
      modal.classList.add('hidden');
      if (modal.id === 'modal-lightbox') state.lightboxSec = null;
    }
    return;
  }
  if (e.target.id === 'btn-toggle-warnings') {
    state.warningsExpanded = !state.warningsExpanded;
    renderWorkspace();
    return;
  }
  const thumb = e.target.closest('[data-lightbox-sec]');
  if (thumb) {
    openLightbox(Number(thumb.dataset.lightboxSec));
    return;
  }
  const hideCb = e.target.closest('[data-hide-sec]');
  if (hideCb) {
    const s = currentSeries();
    if (!s) return;
    const secnum = Number(hideCb.dataset.hideSec);
    const checked = hideCb.checked;
    const set = getHiddenSet(s);
    if (e.shiftKey && state.lastClickedSec !== null && state.lastClickedSec !== secnum) {
      const list = filteredSections();
      const idxA = list.findIndex((sec) => sec.secnumber === state.lastClickedSec);
      const idxB = list.findIndex((sec) => sec.secnumber === secnum);
      if (idxA >= 0 && idxB >= 0) {
        const low = Math.min(idxA, idxB);
        const high = Math.max(idxA, idxB);
        for (let i = low; i <= high; i++) {
          if (checked) set.add(list[i].secnumber);
          else set.delete(list[i].secnumber);
        }
      } else if (checked) {
        set.add(secnum);
      } else {
        set.delete(secnum);
      }
    } else if (checked) {
      set.add(secnum);
    } else {
      set.delete(secnum);
    }
    state.lastClickedSec = secnum;
    setHiddenSet(s, set);
    renderWorkspace();
    return;
  }
  const pill = e.target.closest('[data-pick-series]');
  if (pill) {
    state.selectedIndex = Number(pill.dataset.pickSeries);
    state.page = 1;
    state.lastClickedSec = null;
    renderWorkspace();
    return;
  }
  const cpQuick = e.target.closest('[data-cp-quick]');
  if (cpQuick) {
    const s = currentSeries();
    if (!s) return;
    const mode = cpQuick.dataset.cpQuick;
    if (mode === 'rgb255') s.colorPreset = { mode: 'rgb', gamma: 1, red: { min: 0, max: 255 }, green: { min: 0, max: 255 }, blue: { min: 0, max: 255 } };
    else if (mode === 'rgb4000') s.colorPreset = { mode: 'rgb', gamma: 1, red: { min: 0, max: 4000 }, green: { min: 0, max: 4000 }, blue: { min: 0, max: 4000 } };
    else if (mode === 'gray2000') s.colorPreset = { mode: 'grayscale', gamma: 1, gray: { min: 0, max: 2000 } };
    else if (mode === 'gray45000') s.colorPreset = { mode: 'grayscale', gamma: 1, gray: { min: 0, max: 45000 } };
    renderCurrentSeries();
    return;
  }
  const remInj = e.target.closest('[data-remove-inj]');
  if (remInj) {
    state.injections.splice(Number(remInj.dataset.removeInj), 1);
    renderDatacard();
    return;
  }
  const jump = e.target.closest('[data-browse-jump]');
  if (jump) browseTo(jump.dataset.browseJump);
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    for (const id of ['modal-lightbox', 'modal-preview', 'modal-browser']) {
      const m = $(id);
      if (m && !m.classList.contains('hidden')) {
        m.classList.add('hidden');
        if (id === 'modal-lightbox') state.lightboxSec = null;
        return;
      }
    }
    return;
  }
  const lb = $('modal-lightbox');
  if (lb && !lb.classList.contains('hidden')) {
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    if (e.key === 'ArrowLeft') { e.preventDefault(); stepLightbox(-1); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); stepLightbox(1); }
    else if (e.key === 'h' || e.key === 'H') { e.preventDefault(); $('lb-toggle-hide').click(); }
  }
});

document.addEventListener('input', (e) => {
  const t = e.target;
  if (t.dataset.inj !== undefined) {
    const inj = state.injections[Number(t.dataset.inj)];
    if (inj) inj[t.dataset.ifield] = t.value;
    return;
  }
  if (t.id && t.id.startsWith('dc-') && t.id !== 'dc-enabled' && t.id !== 'dc-output-path' && t.id !== 'dc-upload' && state.datacard) {
    state.datacardDirty = true;
    if (t.id === 'dc-internal-id') state.datacard.internal_id = t.value;
    else if (t.id === 'dc-num-sections') state.datacard.num_sections = t.value === '' ? null : Number(t.value);
    else if (t.id === 'dc-thickness') state.datacard.thickness = t.value;
    else if (t.id === 'dc-resolution') state.datacard.resolution = t.value;
    else if (t.id === 'dc-series-types') state.datacard.series_types = t.value;
  }
});

document.addEventListener('change', (e) => {
  const t = e.target;
  const s = currentSeries();
  if (!s) return;

  if (t.id && t.id.startsWith('ed-')) {
    if (t.id === 'ed-seriessetID') s.seriessetID = t.value;
    else if (t.id === 'ed-seriestypeName') { s.seriestypeName = t.value; if (!state.datacardDirty) syncDatacardFromSeries(); }
    else if (t.id === 'ed-seriesID') s.seriesID = Number(t.value);
    else if (t.id === 'ed-orientation') s.orientation = t.value;
    else if (t.id === 'ed-species') s.species = t.value;
    else if (t.id === 'ed-bitdepth') s.bitdepth = Number(t.value);
    else if (t.id === 'ed-thickness') { s.thickness = Number(t.value); if (!state.datacardDirty) syncDatacardFromSeries(); }
    else if (t.id === 'ed-nchannels') s.nchannels = Number(t.value);
    else if (t.id === 'ed-resx') { s.resx = Number(t.value); if (!state.datacardDirty) syncDatacardFromSeries(); }
    else if (t.id === 'ed-resy') s.resy = Number(t.value);
    else if (t.id === 'ed-postfilepath') s.postfilepath = t.value;
    else if (t.id === 'ed-cp-mode') {
      const g = (s.colorPreset && s.colorPreset.gamma) ?? 1;
      s.colorPreset = t.value === 'grayscale'
        ? { mode: 'grayscale', gamma: g, gray: { min: 0, max: 2000 } }
        : { mode: 'rgb', gamma: g, red: { min: 0, max: 255 }, green: { min: 0, max: 255 }, blue: { min: 0, max: 255 } };
    } else if (t.id === 'ed-cp-gamma') s.colorPreset.gamma = Number(t.value);
    else if (t.id === 'ed-cp-gray-min') s.colorPreset.gray.min = Number(t.value);
    else if (t.id === 'ed-cp-gray-max') s.colorPreset.gray.max = Number(t.value);
    else if (s.colorPreset && s.colorPreset.mode === 'rgb') {
      for (const ch of ['red', 'green', 'blue']) {
        if (t.id === `ed-cp-${ch}-min`) s.colorPreset[ch].min = Number(t.value);
        if (t.id === `ed-cp-${ch}-max`) s.colorPreset[ch].max = Number(t.value);
      }
    }
    renderWorkspace();
  }
});

init().catch((err) => toast(err.message, 'err'));
