// Sekcja "Reference photos" panelu /debug: zdjęcia referencyjne -> propozycje masek -> poprawki
// kliknięciami (SAM) -> budowa modelu -> podmiana w działającym wątku kamer.
// Przeniesione ze strony prob_map_poc (static/index.html); API: routers/object_model.py.
// Zdjęcia z kamer Spota zapisuje przycisk "Save as reference" na kafelkach kamer (debug.html),
// który po zapisie wysyła zdarzenie "references-changed".

const $ = id => document.getElementById(id);
const API = '/object-model';
const enc = encodeURIComponent;
let images = [], busy = false;

function setStatus(id, text, kind = '') { const el = $(id); el.textContent = text; el.className = 'status ' + kind; }
function loadImage(src) {
  return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = src; });
}
async function api(path, opts = {}) {
  const res = await fetch(API + path, opts);
  if (!res.ok) { let msg = res.statusText; try { msg = (await res.json()).detail || msg; } catch {} throw new Error(msg); }
  return res;
}
const postJSON = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

// ---------------------------------------------------------------- state + grid
async function refresh() {
  const st = await (await api('/api/state')).json();
  images = st.images;
  showLiveModel(st);
  const grid = $('ref-grid');
  grid.innerHTML = '';
  for (const it of images) {
    const card = document.createElement('div');
    card.className = 'card';
    const badge = !it.mask ? ['b-none', 'no mask'] : it.check ? ['b-check', 'please check']
      : it.source === 'auto' ? ['b-auto', 'auto'] : ['b-edited', 'edited'];
    card.innerHTML = `<canvas></canvas><div class="meta"><span class="name" title="${it.name}">${it.name}</span>
      <span class="badge ${badge[0]}">${badge[1]}</span><button title="delete">✕</button></div>`;
    card.querySelector('canvas').onclick = () => openEditor(it);
    card.querySelector('button').onclick = async () => {
      if (!confirm(`Delete ${it.name}?`)) return;
      await api('/api/images/' + enc(it.name), { method: 'DELETE' });
      refresh();
    };
    grid.appendChild(card);
    drawThumb(card.querySelector('canvas'), it);
  }
  const n = images.length, masked = images.filter(i => i.mask).length, check = images.filter(i => i.check).length;
  if (!busy) setStatus('mask-status', n ? `${n} photos, ${masked} with masks` + (check ? `, ${check} to check` : '') : 'No reference photos yet.');
  $('build').disabled = busy || masked < 2;
}

function showLiveModel(st) {
  const cm = st.camera_model;
  $('live-model').textContent = !cm ? 'No exploration session — a new model is used by the next session.'
    : cm.enabled ? `Live camera thread uses the model loaded at ${cm.loaded_at || '?'} (${cm.references ?? '?'} references).`
    : `Live camera thread: P(object) off (${cm.error || 'disabled'}).`;
}

async function drawThumb(canvas, it) {
  const img = await loadImage(API + '/references/' + enc(it.name));
  const W = 320, H = Math.round(W * img.height / img.width);
  canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0, W, H);
  if (!it.mask) return;
  const m = await loadImage(API + '/masks/' + enc(it.name) + '?t=' + Date.now());
  shadeMask(ctx, m, W, H);
}

// Przyciemnia tło i obrysowuje obiekt na żółto.
function shadeMask(ctx, maskImg, W, H) {
  const off = document.createElement('canvas'); off.width = W; off.height = H;
  const o = off.getContext('2d'); o.drawImage(maskImg, 0, 0, W, H);
  const md = o.getImageData(0, 0, W, H).data;
  const im = ctx.getImageData(0, 0, W, H), d = im.data;
  const on = i => md[i * 4] > 127;
  const edge = Math.max(1, Math.round(W / 300));
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const i = y * W + x;
    let border = false;
    if (on(i)) for (const [dx, dy] of [[edge, 0], [-edge, 0], [0, edge], [0, -edge]]) {
      const xx = x + dx, yy = y + dy;
      if (xx >= 0 && yy >= 0 && xx < W && yy < H && !on(yy * W + xx)) { border = true; break; }
    }
    if (border) { d[i * 4] = 255; d[i * 4 + 1] = 220; d[i * 4 + 2] = 0; }
    else if (!on(i)) { d[i * 4] *= 0.3; d[i * 4 + 1] *= 0.3; d[i * 4 + 2] *= 0.3; }
  }
  ctx.putImageData(im, 0, 0);
}

// ---------------------------------------------------------------- upload + propose
async function uploadFiles(files) {
  files = [...files].filter(f => f.type.startsWith('image/'));
  if (!files.length) return;
  busy = true;
  try {
    const dups = [];
    for (let i = 0; i < files.length; i++) {
      setStatus('upload-status', `Uploading ${i + 1} / ${files.length}…`, 'busy');
      const r = await (await api('/api/upload?name=' + enc(files[i].name), { method: 'POST', body: files[i] })).json();
      if (r.duplicate) dups.push(`${files[i].name} (same as ${r.name})`);
    }
    setStatus('upload-status', `Uploaded ${files.length - dups.length} photo(s).` +
      (dups.length ? ` Skipped ${dups.length} duplicate(s): ${dups.join(', ')}` : ''));
    await refresh();
  } catch (e) { setStatus('upload-status', 'Upload failed: ' + e.message, 'error'); }
  busy = false;
  await propose(false);
}

async function propose(redo) {
  if (images.length < 2) { setStatus('mask-status', 'Add at least 2 photos so the object can be found automatically.'); return; }
  busy = true; $('build').disabled = true; $('propose').disabled = $('repropose').disabled = true;
  setStatus('mask-status', `Finding the object in ${images.length} photos and proposing masks…`, 'busy');
  try {
    const r = await (await postJSON('/api/propose', { redo })).json();
    busy = false;
    await refresh();
    if (!r.proposed.length) setStatus('mask-status', 'All photos already have masks.');
  } catch (e) { busy = false; setStatus('mask-status', 'Mask proposal failed: ' + e.message, 'error'); }
  $('propose').disabled = $('repropose').disabled = false;
  refresh();
}

const drop = $('drop');
drop.onclick = () => $('files').click();
$('files').onchange = e => { uploadFiles(e.target.files); e.target.value = ''; };
drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
drop.ondragleave = () => drop.classList.remove('over');
drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); uploadFiles(e.dataTransfer.files); };
$('propose').onclick = () => propose(false);
$('repropose').onclick = () => propose(true);

// ---------------------------------------------------------------- build
$('build').onclick = async () => {
  busy = true; $('build').disabled = true;
  $('summary').textContent = ''; $('build-log').style.display = 'none';
  setStatus('mask-status', 'Building the object model…', 'busy');
  try {
    const r = await (await api('/api/build', { method: 'POST' })).json();
    const s = r.summary;
    $('summary').innerHTML = `Built from ${s.images} photos. Held-out ROC-AUC <b>${s.auc.toFixed(3)}</b>
      (mean P(object): ${s.p_object.toFixed(2)} on the object, ${s.p_background.toFixed(2)} on background).
      ${r.reloaded_live ? 'Swapped into the running camera thread — switch the map / cameras to P(object).'
        : 'Will be used by the next exploration session.'}`;
    $('build-log').textContent = r.log; $('build-log').style.display = 'block';
  } catch (e) { $('summary').innerHTML = `<span style="color:#f87171">Build failed: ${e.message}</span>`; }
  busy = false;
  refresh();
};

// ---------------------------------------------------------------- mask editor
const ec = $('e-canvas'), ectx = ec.getContext('2d');
let ed = null;  // {name, img, mask, points}

async function openEditor(it) {
  const img = await loadImage(API + '/references/' + enc(it.name));
  ed = { name: it.name, img, mask: null, points: [], req: 0 };
  if (it.mask) ed.mask = await loadImage(API + '/masks/' + enc(it.name) + '?t=' + Date.now());
  ec.width = img.width; ec.height = img.height;
  $('editor').style.display = 'flex';
  drawEditor();
}
function closeEditor() { $('editor').style.display = 'none'; ed = null; }

function drawEditor() {
  ectx.drawImage(ed.img, 0, 0);
  if (ed.mask) shadeMask(ectx, ed.mask, ec.width, ec.height);
  const r = Math.max(5, ec.width / 150);
  for (const [x, y, l] of ed.points) {
    ectx.beginPath(); ectx.arc(x, y, r, 0, 2 * Math.PI);
    ectx.fillStyle = l ? '#22c55e' : '#ef4444'; ectx.fill();
    ectx.lineWidth = 2; ectx.strokeStyle = '#fff'; ectx.stroke();
  }
  $('e-hint').textContent = ed.points.length ? 'Left click = object, right click = background'
    : 'Current mask shown. Click to start a new one (left = object, right = background)';
}

async function segment() {
  if (!ed.points.length) { drawEditor(); return; }
  const id = ++ed.req, name = ed.name;
  const blob = await (await postJSON('/api/segment', { name, points: ed.points })).blob();
  if (!ed || id !== ed.req || ed.name !== name) return;  // nowsze kliknięcie już poszło
  ed.mask = await loadImage(URL.createObjectURL(blob));
  drawEditor();
}

function addPoint(e, label) {
  e.preventDefault();
  const rect = ec.getBoundingClientRect();
  ed.points.push([(e.clientX - rect.left) * ec.width / rect.width, (e.clientY - rect.top) * ec.height / rect.height, label]);
  drawEditor(); segment();
}
ec.addEventListener('click', e => addPoint(e, 1));
ec.addEventListener('contextmenu', e => addPoint(e, 0));

async function saveEditor(empty) {
  if (!empty && !ed.points.length) { closeEditor(); return; }  // nic nie zmieniono
  try {
    await postJSON('/api/save', { name: ed.name, points: ed.points, empty });
    closeEditor(); refresh();
  } catch (e) { alert(e.message); }
}
$('e-undo').onclick = () => { ed.points.pop(); segment(); };
$('e-clear').onclick = () => { ed.points = []; ed.mask = null; drawEditor(); };
$('e-save').onclick = () => saveEditor(false);
$('e-empty').onclick = () => saveEditor(true);
$('e-cancel').onclick = closeEditor;
document.addEventListener('keydown', e => {
  if (!ed) return;
  if (e.key === 'Enter') saveEditor(false);
  else if (e.key === 'Escape') closeEditor();
  else if (e.key === 'z' || e.key === 'Z') $('e-undo').onclick();
});

// ---------------------------------------------------------------- wiring
window.addEventListener('references-changed', () => { if (!busy && !ed) refresh(); });
setInterval(async () => { try { showLiveModel(await (await api('/api/state')).json()); } catch {} }, 5000);
refresh();
