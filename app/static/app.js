'use strict';
const $ = (s, e = document) => e.querySelector(s), $$ = (s, e = document) => [...e.querySelectorAll(s)];
const S = {status: {}, card: null, cards: [], busy: {}};

// ---------- helpers
function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k in n && !['list', 'form', 'style'].includes(k)) n[k] = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kidsOf(kids));
  return n;
}
const kidsOf = k => k.flat(9).filter(x => x !== null && x !== undefined && x !== false);
const put = (n, ...k) => n.replaceChildren(...kidsOf(k));
async function api(path, method = 'GET', body) {
  const o = {method};
  if (body instanceof FormData) o.body = body;
  else if (body !== undefined) { o.body = JSON.stringify(body); o.headers = {'Content-Type': 'application/json'}; }
  let r;
  try { r = await fetch('/api/' + path, o); } catch { throw new Error('The server did not answer. Is the container running?'); }
  if (r.status === 401) { location = '/login'; throw new Error('Sign in first.'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.error === 'string' ? d.error : 'That did not work (' + r.status + ').');
  return d;
}
let toastT;
function toast(m) { $('#toast').textContent = m; clearTimeout(toastT); toastT = setTimeout(() => $('#toast').textContent = '', 5000); }
const safe = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };
const time = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s % 60).padStart(2, '0'); };
const mb = b => (b / 1e6).toFixed(b < 1e7 ? 1 : 0) + ' MB';
const codec = t => (t.codec || '').toUpperCase() + (t.bitrate ? ' ' + Math.round(t.bitrate / 1000) + ' kbps' : '');
function art(id, title) {
  const box = el('div', {className: 'art'}, (title || '?').trim().charAt(0).toUpperCase());
  if (id) { const im = el('img', {className: 'art', alt: '', loading: 'lazy', src: '/api/art/' + id}); im.onerror = () => im.replaceWith(box); return im; }
  return box;
}
async function watch(job, onstep) {
  for (;;) {
    onstep(job);
    if (job.state !== 'running') return job;
    await new Promise(r => setTimeout(r, 900));
    job = await api('jobs/' + job.id);
  }
}

// ---------- LED drawing
function led(src, gap = 0, canvas = el('canvas')) {
  canvas.width = canvas.height = 128;
  const im = new Image();
  im.onload = () => {
    const t = el('canvas', {width: 16, height: 16}), a = t.getContext('2d'); a.drawImage(im, 0, 0, 16, 16);
    const d = a.getImageData(0, 0, 16, 16).data, c = canvas.getContext('2d'); c.clearRect(0, 0, 128, 128);
    for (let i = 0; i < 256; i++) if (d[i * 4 + 3] > 127) { c.fillStyle = `rgb(${d[i * 4]},${d[i * 4 + 1]},${d[i * 4 + 2]})`; c.fillRect(i % 16 * 8, (i >> 4) * 8, 8 - gap, 8 - gap); }
  };
  im.src = src; return canvas;
}

// ---------- player
const A = $('#audio'); let playing = '';
function play(url, title) {
  if (playing === url) { A.paused ? A.play() : A.pause(); return; }
  playing = url; A.src = url; $('#player').hidden = false; $('#ptitle').textContent = title; $('#ptime').textContent = 'Loading…';
  A.play().catch(e => { if (e.name === 'NotAllowedError') toast('Press play again to start.'); });
}
function marks() {
  const on = playing && !A.paused;
  $('#pp').textContent = on ? '❚❚' : '▶'; $('#pp').ariaLabel = on ? 'Pause' : 'Play';
  $$('[data-play]').forEach(b => { const me = b.dataset.play === playing && on; b.textContent = me ? '❚❚' : '▶'; });
}
['play', 'pause', 'ended'].forEach(e => A.addEventListener(e, marks));
A.addEventListener('timeupdate', () => { if (A.duration) { $('#seek').value = A.currentTime / A.duration * 1000; $('#ptime').textContent = time(A.currentTime) + ' / ' + time(A.duration); } });
A.addEventListener('error', async () => { if (!playing) return; const u = playing; playing = ''; marks(); $('#player').hidden = true;
  try { const r = await fetch(u); toast(r.ok ? 'This browser could not play that track.' : (await r.json()).error); } catch { toast('That track could not be played.'); } });
$('#seek').oninput = e => { if (A.duration) A.currentTime = e.target.value / 1000 * A.duration; };
$('#pp').onclick = () => A.paused ? A.play() : A.pause();
$('#px').onclick = () => { A.pause(); playing = ''; $('#player').hidden = true; marks(); };
const playBtn = (url, title) => el('button', {className: 'round', 'data-play': url, 'aria-label': 'Play ' + title, onclick: () => play(url, title)}, '▶');

// ---------- library
let sTimer, sSeq = 0, view = {q: '', page: 0, album: ''};
function trackRow(t, withArt) {
  return el('li', {}, withArt ? art(t.album_id, t.album) : el('span', {className: 'dim num', style: 'width:22px;text-align:right'}, t.track_no || ''),
    el('div', {className: 'txt'}, el('strong', {}, t.title), el('span', {}, withArt ? [t.artist, t.album].filter(Boolean).join(' · ') : [t.artist, codec(t)].filter(Boolean).join(' · '))),
    el('span', {className: 'dim small num'}, time(t.duration)), playBtn('/api/preview/' + t.id, t.title),
    el('button', {className: 'round main', 'aria-label': 'Add ' + t.title, onclick: safe(() => add([t.id], t.title))}, '+'));
}
async function search(more) {
  const seq = ++sSeq; if (!more) view = {q: $('#q').value, page: 0, album: ''}; else view.page++;
  const d = await api('search?q=' + encodeURIComponent(view.q) + '&page=' + view.page);
  if (seq !== sSeq) return;
  const box = $('#results'); if (!more) put(box); $('#more')?.remove();
  if (!d.indexed) return put(box, el('p', {className: 'dim'}, S.status.scan ? 'Reading your music. Results appear here as folders finish.' : 'No music is indexed yet. Check the music folder, then press Scan now in Settings.'));
  if (!more && !d.albums.length && !d.tracks.length) return put(box, el('p', {className: 'dim'}, 'Nothing matches “' + view.q + '”. Try fewer words.'));
  if (d.albums.length) box.append(el('h2', {}, view.q ? 'Albums' : 'Recently added'), el('div', {className: 'albums'}, d.albums.map(a =>
    el('button', {className: 'album', onclick: safe(() => openAlbum(a.id))}, art(a.id, a.title), el('strong', {}, a.title), el('span', {}, a.artist)))));
  if (d.tracks.length) box.append(el('h2', {}, 'Songs'), el('ul', {className: 'rows'}, d.tracks.map(t => trackRow(t, true))));
  if (d.albums.length === 40 || d.tracks.length === 40) box.append(el('button', {id: 'more', onclick: safe(() => search(true))}, 'Show more'));
  marks();
}
async function openAlbum(id) {
  ++sSeq; const a = await api('albums/' + id); view.album = id;
  put($('#results'), el('button', {onclick: safe(() => search())}, '← Back'),
    el('div', {className: 'hero'}, art(a.id, a.title), el('div', {}, el('h1', {}, a.title), el('p', {className: 'dim'}, [a.artist, a.year, a.tracks.length + ' tracks', time(a.tracks.reduce((s, t) => s + t.duration, 0))].filter(Boolean).join(' · ')),
      el('button', {className: 'main', onclick: safe(() => add(a.tracks.map(t => t.id), a.title))}, 'Add whole album'))),
    el('ul', {className: 'rows'}, a.tracks.map(t => trackRow(t))));
  marks(); scrollTo(0, 0);
}
$('#search').onsubmit = e => { e.preventDefault(); $('#q').blur(); clearTimeout(sTimer); safe(search)(); };
$('#q').oninput = () => { clearTimeout(sTimer); sTimer = setTimeout(safe(() => search()), 250); };
async function add(ids, name) {
  if (!S.card) await pick((await api('cards', 'POST', {name: 'New card'})).id);
  setCard(await api(`cards/${S.card.id}/items`, 'POST', {ids})); toast('Added ' + name);
}

// ---------- card
async function pick(id) { localStorage.setItem('card', id); setCard(await api('cards/' + id)); S.cards = await api('cards'); drawCard(); }
function setCard(c) { S.card = c; $('#badge').textContent = c && c.items.length || ''; drawCard(); }
const patch = async (p, b, m = 'PATCH') => setCard(await api('cards/' + S.card.id + p, m, b));
const optLabels = {format: {mp3: 'MP3 (recommended)', m4a: 'M4A (AAC)', opus: 'Opus', flac: 'FLAC (lossless)', wav: 'WAV (uncompressed)'},
  mode: {cbr: 'Constant', vbr: 'Variable (MP3 only)'}, quality: {0: 'V0, about 245 kbps', 2: 'V2, about 190 kbps', 4: 'V4, about 165 kbps', 5: 'V5, about 130 kbps', 7: 'V7, about 100 kbps'},
  rate: {44100: '44.1 kHz', 48000: '48 kHz', 32000: '32 kHz', 22050: '22.05 kHz', source: 'Same as the file'}, channels: {stereo: 'Stereo', mono: 'Mono', source: 'Same as the file'},
  loudness: {off: 'Leave as is', '-16': 'Even out (-16 LUFS)', '-14': 'Even out, louder (-14 LUFS)', '-18': 'Even out, quieter (-18 LUFS)'}};
const labels = {format: 'File type', mode: 'Bitrate mode', bitrate: 'Bitrate', quality: 'Quality', rate: 'Sample rate', channels: 'Channels', loudness: 'Volume'};
function audioFields(o, change) {
  const rates = S.status.formats?.[o.format] || [], sel = (k, opts) => el('label', {}, labels[k], el('select', {onchange: e => change({[k]: e.target.value})},
    Object.entries(opts).map(([v, t]) => el('option', {value: v, selected: String(o[k]) === v}, t))));
  const f = [sel('format', optLabels.format)];
  if (o.format === 'mp3') f.push(sel('mode', optLabels.mode));
  if (o.format === 'mp3' && o.mode === 'vbr') f.push(sel('quality', optLabels.quality));
  else if (rates.length) f.push(sel('bitrate', Object.fromEntries(rates.map(r => [r, r + ' kbps']))));
  if (o.format !== 'opus') f.push(sel('rate', optLabels.rate));
  f.push(sel('channels', optLabels.channels), sel('loudness', optLabels.loudness));
  const chk = (k, t, s) => el('label', {className: 'check'}, el('input', {type: 'checkbox', checked: o[k] === 'true', onchange: e => change({[k]: String(e.target.checked)})}), el('span', {}, t, el('small', {}, s)));
  return el('div', {}, el('div', {className: 'fields'}, f), chk('keep', 'Keep files that already fit', 'Skips a second lossy pass when type and bitrate are already fine.'), chk('trim', 'Trim silence at both ends', 'Cuts anything quieter than -55 dB.'));
}
let audioOpen = false;
function drawCard() {
  const box = $('#p-card'), c = S.card, top = box.scrollTop;
  const chooser = el('div', {className: 'bar'}, S.cards.length > 1 && el('select', {className: 'grow', style: 'width:auto', 'aria-label': 'Choose a card', onchange: e => safe(pick)(e.target.value)}, S.cards.map(x => el('option', {value: x.id, selected: c && x.id === c.id}, (c && x.id === c.id ? c.name : x.name)))),
    el('button', {onclick: safe(async () => pick((await api('cards', 'POST', {name: 'New card'})).id))}, 'New card'));
  if (!c) return put(box, chooser, el('p', {className: 'dim'}, 'Add a song from the library to start a card.'));
  const busy = S.busy, missing = c.items.filter(i => !i.icon).length;
  const lim = (v, m, t) => [el('div', {className: 'small num'}, t), el('div', {className: 'meter'}, el('i', {className: v > m ? 'over' : '', style: `width:${Math.min(100, v / m * 100)}%`}))];
  const cover = el('button', {className: 'art', 'aria-label': 'Change cover', onclick: coverDialog}, '▣');
  const im = el('img', {className: 'art', alt: '', src: `/api/cards/${c.id}/cover?v=${c.cover}${c.cover_v}${c.items[0]?.album_id || ''}`}); im.onload = () => put(cover, im); im.onerror = () => {};
  const o = c.audio, sum = [o.format.toUpperCase(), o.format === 'mp3' && o.mode === 'vbr' ? 'V' + o.quality : (S.status.formats?.[o.format] || []).length ? o.bitrate + ' kbps' : '', o.loudness !== 'off' ? 'evened volume' : ''].filter(Boolean).join(', ');
  const list = el('ul', {className: 'rows', id: 'items'}, c.items.map(itemRow));
  const task = k => busy[k] && el('div', {className: 'note'}, busy[k].message || 'Starting…', busy[k].total ? el('div', {className: 'meter'}, el('i', {style: `width:${busy[k].done / busy[k].total * 100}%`})) : '', el('button', {onclick: () => api('jobs/' + busy[k].id, 'DELETE')}, 'Stop'));
  put(box, chooser,
    el('div', {className: 'panel'},
      el('div', {className: 'cardhead'}, cover, el('div', {className: 'grow'}, el('input', {value: c.name, maxLength: 120, 'aria-label': 'Card name', onchange: safe(e => patch('', {name: e.target.value}))}), el('span', {className: 'dim small'}, c.items.length + ' of 100 tracks'))),
      lim(c.duration, 18000, `${time(c.duration)} of 5:00:00`), lim(c.bytes, 5e8, `About ${mb(c.bytes)} of 500 MB`),
      c.warnings.map(w => el('div', {className: 'note warn'}, w)),
      c.bytes > 5e8 && el('button', {onclick: safe(async () => { await patch('/fit', {}, 'POST'); toast('Bitrate set to ' + S.card.audio.bitrate + ' kbps'); })}, 'Lower the bitrate to fit'),
      el('details', {open: audioOpen, ontoggle: e => audioOpen = e.target.open}, el('summary', {style: 'cursor:pointer;padding:8px 0;font-weight:650'}, 'Audio: ' + sum), audioFields(o, safe(d => patch('', {audio: d}))))),
    c.items.length ? [el('div', {className: 'bar'}, el('h2', {className: 'grow', style: 'margin:0'}, 'Tracks'),
        missing > 0 && el('select', {style: 'width:auto', disabled: !!busy.icons, 'aria-label': 'Fill missing icons', onchange: e => { const v = e.target.value; e.target.blur(); safe(() => genAll(v))(); }},
          el('option', {value: ''}, `Fill ${missing} missing icon${missing > 1 ? 's' : ''}…`), S.status.comfyui && el('option', {value: 'comfyui'}, 'Draw them with ComfyUI'), !S.status.comfyui && S.status.ollama && el('option', {value: 'ollama'}, 'Draw them with Ollama (rough)'), el('option', {value: 'yotoicons'}, 'Best match on yotoicons.com'))), task('icons'), list,
      el('div', {className: 'panel'}, el('h2', {}, 'Finish'), task('export'), task('yoto'),
        el('div', {className: 'bar'}, el('button', {className: 'main', disabled: !!busy.export, onclick: safe(exportCard)}, 'Download as ZIP'),
          el('a', {href: `/api/cards/${c.id}/label.png`, target: '_blank', style: 'padding:10px'}, 'Printable label'),
          S.status.yoto && el('button', {disabled: !!busy.yoto || c.warnings.length > 0, onclick: safe(pushYoto)}, c.yoto_card ? 'Update on Yoto' : 'Send to Yoto')),
        busy.ready && el('p', {}, el('a', {className: 'btn', href: busy.ready.url}, 'Save ' + busy.ready.name + ' (' + mb(busy.ready.size) + ')')),
        (busy.warn || []).map(w => el('p', {className: 'bad small'}, w)),
        busy.sent && el('p', {className: 'good'}, 'The playlist is in your Yoto library. In the Yoto app, open it, press the three dots, then Link to a Card.'),
        el('p', {className: 'dim small', style: 'margin:0'}, S.status.yoto ? 'Send to Yoto uploads the audio, icons and cover for you.' : ['The ZIP has audio, icons and steps to follow. To skip the manual upload, ', el('a', {href: '#settings'}, 'connect your Yoto account'), '.']))]
      : el('p', {className: 'dim'}, 'This card is empty. Add songs from the library.'),
    el('button', {className: 'ghost danger', onclick: safe(async () => { if (!confirm(`Delete the card “${c.name}” from Cardmix?`)) return; await api('cards/' + c.id, 'DELETE'); S.cards = await api('cards'); S.cards.length ? pick(S.cards[0].id) : setCard(null); })}, 'Delete this card'));
  box.scrollTop = top; marks();
}
function itemRow(i) {
  const url = `/api/cards/${S.card.id}/items/${i.uid}/preview`;
  const h = el('button', {className: 'ghost handle', 'aria-label': `Move ${i.title}. Use the arrow keys.`}, '⠿');
  const li = el('li', {'data-uid': i.uid}, h, el('button', {className: 'led', 'aria-label': (i.icon ? 'Change' : 'Add') + ' icon for ' + i.title, onclick: () => iconDialog(i)}, i.icon ? led('/api/icons/' + i.icon + '.png') : '+'),
    el('div', {className: 'txt'}, el('input', {className: 'name', value: i.title, maxLength: 120, 'aria-label': 'Track name', onchange: safe(e => patch('/items/' + i.uid, {title: e.target.value}))}),
      el('span', {className: i.flag ? 'bad' : ''}, i.flag || [time(i.duration), mb(i.est), i.keep ? codec(i) + ' kept' : (i.codec || '').toUpperCase() + ' → ' + S.card.audio.format.toUpperCase()].join(' · '))),
    playBtn(url, i.title), el('button', {className: 'ghost', 'aria-label': 'Remove ' + i.title, onclick: safe(() => patch('/items/' + i.uid, undefined, 'DELETE'))}, '✕'));
  const save = safe(() => patch('/order', {uids: $$('#items li').map(x => x.dataset.uid)}, 'PUT'));
  h.onkeydown = async e => { const d = {ArrowUp: -1, ArrowDown: 1}[e.key]; if (!d) return; e.preventDefault(); const o = d < 0 ? li.previousElementSibling : li.nextElementSibling; if (!o) return; d < 0 ? o.before(li) : o.after(li); await save(); $(`[data-uid="${i.uid}"] .handle`)?.focus(); };
  h.onpointerdown = e => {
    e.preventDefault(); h.setPointerCapture(e.pointerId); li.classList.add('drag'); let moved = false;
    h.onpointermove = m => { const y = m.clientY, p = li.previousElementSibling, n = li.nextElementSibling;
      if (p && y < p.getBoundingClientRect().top + p.offsetHeight / 2) { p.before(li); moved = true; h.setPointerCapture(m.pointerId); }
      else if (n && y > n.getBoundingClientRect().top + n.offsetHeight / 2) { n.after(li); moved = true; h.setPointerCapture(m.pointerId); } };
    h.onpointerup = h.onpointercancel = () => { h.onpointermove = h.onpointerup = h.onpointercancel = null; li.classList.remove('drag'); if (moved) save(); };
  };
  return li;
}
async function runJob(kind, job) {
  const cid = S.card.id; S.busy.warn = []; let last = -1;
  try {
    const j = await watch(job, async x => { S.busy[kind] = x; if (kind === 'icons' && x.done !== last) { last = x.done; if (S.card?.id === cid && !editing()) S.card = await api('cards/' + cid); } if (!editing()) drawCard(); });
    S.busy.warn = j.warnings; if (j.state === 'failed') throw new Error(j.error); if (j.state === 'cancelled') { toast('Stopped.'); return null; } return j.result;
  } finally { delete S.busy[kind]; if (S.card?.id === cid) S.card = await api('cards/' + cid); drawCard(); }
}
const editing = () => $('#p-card').contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName) || !!$('.drag');
async function genAll(engine) { if (!engine) return; const r = await runJob('icons', await api(`cards/${S.card.id}/generate`, 'POST', {engine})); if (r) toast(r.icons.length + ' icons added. Press any icon to change it.'); }
async function exportCard() {
  delete S.busy.ready; const r = await runJob('export', await api(`cards/${S.card.id}/export`, 'POST')); if (!r) return;
  S.busy.ready = {url: `/api/download/${r.file}?filename=${encodeURIComponent(r.name)}`, name: r.name, size: r.size}; drawCard(); location = S.busy.ready.url;
}
async function pushYoto() { delete S.busy.sent; const r = await runJob('yoto', await api(`cards/${S.card.id}/yoto`, 'POST')); if (r) { S.busy.sent = 1; drawCard(); } }

// ---------- dialogs
const D = $('#dlg'); let onPaste = null;
D.addEventListener('click', e => { if (e.target === D) D.close(); }); D.addEventListener('close', () => { onPaste = null; put(D, ); });
document.addEventListener('paste', e => { const f = [...e.clipboardData.files][0]; if (f && onPaste) { e.preventDefault(); onPaste(f); } });
const dtop = t => el('div', {className: 'dtop'}, el('h2', {}, t), el('button', {className: 'ghost', 'aria-label': 'Close', onclick: () => D.close()}, '✕'));
const fileInput = fn => el('input', {type: 'file', accept: 'image/*', onchange: e => e.target.files[0] && fn(e.target.files[0])});
function coverDialog() {
  const c = S.card, ids = [...new Map(c.items.map(i => [i.album_id, i.album])).entries()], set = safe(async v => { await patch('', {cover: v}); D.close(); });
  put(D, dtop('Cover'), ids.length ? el('p', {}, 'Use the art from one of these albums:') : '', el('div', {className: 'albums'}, ids.map(([id, t]) => el('button', {className: 'album', onclick: () => set(id)}, art(id, t), el('span', {}, t)))),
    el('label', {}, 'Or upload a picture', fileInput(safe(async f => { const b = new FormData(); b.append('file', f); await patch('/cover', b, 'POST'); D.close(); })))); D.showModal();
}
let lastTab = '';
function iconDialog(it) {
  let icon = it.icon, all = false; const cid = S.card.id;
  const big = el('div', {className: 'led big'}), info = el('p', {className: 'small dim', style: 'text-align:center'}), body = el('div'), tabs = el('div', {className: 'tabs', role: 'tablist'});
  const show = m => { put(big, icon ? led('/api/icons/' + icon + '.png', 1) : ''); put(info, ...(m?.link ? ['From yotoicons.com', m.author ? ' by ' + m.author : '', ' · ', el('a', {href: m.link, target: '_blank', rel: 'noreferrer'}, 'Link')] : [m?.dark ? 'Mostly dark: this will be hard to see on the player.' : (m?.label || '')]), ...(icon ? [' · ', el('a', {href: `/api/icons/${icon}.png?name=${encodeURIComponent(it.title)}`}, 'Save PNG')] : [])); };
  const use = async m => { icon = m.id; show(m); all ? await patch('/icon-all', {icon}, 'POST') : await patch('/items/' + it.uid, {icon}); toast(all ? 'Icon set for every track' : 'Icon set'); };
  const grid = (list, fn, src) => el('div', {className: 'icons'}, list.map(m => el('button', {className: 'led', title: m.label || (m.tags || []).join(', '), 'aria-label': 'Use icon ' + (m.label || (m.tags || []).join(', ')), onclick: safe(() => fn(m))}, src(m))));
  const T = {
    'Draw with AI': () => {
      if (!S.status.ai) return put(body, el('p', {}, 'Add ComfyUI or Ollama in ', el('a', {href: '#settings', onclick: () => D.close()}, 'Settings'), ' to draw icons here.'));
      const what = el('input', {placeholder: S.status.ollama ? 'Leave empty and Ollama picks something' : 'For example: yellow submarine', maxLength: 100}), out = el('div'), msg = el('p', {className: 'dim small'});
      const eng = el('select', {}, S.status.comfyui && el('option', {value: 'comfyui'}, 'ComfyUI (better)'), S.status.ollama && el('option', {value: 'ollama'}, 'Ollama draws the pixels (rough)'));
      const go = el('button', {className: 'main', onclick: safe(async () => { go.disabled = true; put(out);
        try { const j = await watch(await api('generate', 'POST', {cid, uid: it.uid, subject: what.value, engine: eng.value, count: 4}), x => msg.textContent = x.message || 'Starting…');
          if (j.state !== 'done') throw new Error(j.error || 'Stopped.'); msg.textContent = 'Pick one:'; what.value = j.result.subject; put(out, grid(j.result.icons, use, m => led('/api/icons/' + m.id + '.png'))); }
        catch (e) { msg.textContent = e.message; } finally { go.disabled = false; } })}, 'Draw 4 options');
      put(body, el('div', {className: 'two'}, el('label', {}, 'What to draw', what), el('label', {}, 'Drawn by', eng)), el('div', {className: 'bar'}, go), msg, out);
    },
    'yotoicons.com': () => {
      const q = el('input', {type: 'search', value: it.title.replace(/\(.*?\)|\[.*?\]/g, '').trim().split(/\s+/).slice(0, 3).join(' '), 'aria-label': 'Search yotoicons.com'}), out = el('div'); let page = 1;
      const go = safe(async more => { page = more === true ? page + 1 : 1; if (page === 1) put(out, el('p', {className: 'dim'}, 'Searching…'));
        let d; try { d = await api('yotoicons?q=' + encodeURIComponent(q.value) + '&page=' + page); } catch (e) { put(out, el('p', {className: 'bad'}, e.message)); return; }
        if (page === 1) { put(out); if (d.q !== q.value.trim()) q.value = d.q; } $('#ymore', out)?.remove();
        out.append(d.icons.length ? grid(d.icons, async m => use(await api('yotoicons', 'POST', {ref: m.id, label: m.tags.join(', '), author: m.author})), m => el('img', {src: m.url, alt: '', loading: 'lazy', referrerPolicy: 'no-referrer'})) : el('p', {className: 'dim'}, page === 1 ? 'No icons with that tag. Try one simple word, like “moon”.' : 'That is all of them.'),
          el('div', {className: 'bar', id: 'ymore'}, d.icons.length > 0 && el('button', {onclick: () => go(true)}, 'Show more'), el('a', {href: d.site, target: '_blank', rel: 'noreferrer'}, 'Open this search on yotoicons.com'))); });
      const link = el('input', {placeholder: 'https://www.yotoicons.com/static/uploads/278.png', 'aria-label': 'Link to an icon'});
      put(body, el('form', {className: 'bar', onsubmit: e => { e.preventDefault(); go(); }}, el('div', {className: 'grow'}, q), el('button', {className: 'main'}, 'Search')), out,
        el('label', {}, 'Or paste a link to an icon'), el('form', {className: 'bar', onsubmit: e => { e.preventDefault(); safe(async () => use(await api('yotoicons', 'POST', {ref: link.value})))(); }}, el('div', {className: 'grow'}, link), el('button', {}, 'Use link'))); go();
    },
    'Upload': () => {
      const rm = el('input', {type: 'checkbox', checked: true}); const up = safe(async f => { const b = new FormData(); b.append('file', f); b.append('remove_bg', rm.checked); await use(await api('icons/upload', 'POST', b)); }); onPaste = up;
      put(body, el('label', {}, 'Picture (PNG, GIF, JPG or WebP)', fileInput(up)), el('label', {className: 'check'}, rm, el('span', {}, 'Remove a plain background', el('small', {}, 'A 16×16 picture is used exactly as it is.'))), el('p', {className: 'dim small'}, 'You can also paste a picture. Larger ones are cut out and reduced to 16×16. Only the first frame of an animated GIF is used.'));
    },
    'Edit pixels': async () => {
      let px = Array(256).fill(''), cur = '#ffc531', hist = [];
      const colors = ['#ffffff', '#ff4d4d', '#ff9a3d', '#ffc531', '#5ad46b', '#3ccfd6', '#4f7dff', '#a86bff', '#ff7ac2', '#a0632f', '#9aa3b8'];
      if (icon) await new Promise(r => { const im = new Image(); im.onload = () => { const c = el('canvas', {width: 16, height: 16}).getContext('2d'); c.drawImage(im, 0, 0); const d = c.getImageData(0, 0, 16, 16).data; px = px.map((_, n) => d[n * 4 + 3] > 127 ? '#' + [0, 1, 2].map(k => d[n * 4 + k].toString(16).padStart(2, '0')).join('') : ''); r(); }; im.onerror = r; im.src = '/api/icons/' + icon + '.png'; });
      const cells = px.map(() => el('i')), paint = () => cells.forEach((c, n) => c.style.background = px[n] || ''), g = el('div', {className: 'pix', 'aria-label': 'Pixel editor'}, cells); paint();
      const at = e => { const b = g.getBoundingClientRect(), x = Math.floor((e.clientX - b.left) / b.width * 16), y = Math.floor((e.clientY - b.top) / b.height * 16); if (x >= 0 && x < 16 && y >= 0 && y < 16) { px[y * 16 + x] = cur; paint(); } };
      g.onpointerdown = e => { hist.push([...px]); g.setPointerCapture(e.pointerId); at(e); g.onpointermove = at; }; g.onpointerup = g.onpointercancel = () => g.onpointermove = null;
      const used = [...new Set(px.filter(Boolean))].slice(0, 12), sw = el('div', {className: 'swatches'});
      const choose = (c, b) => { cur = c; $$('button', sw).forEach(x => x.classList.toggle('on', x === b)); };
      const mk = c => el('button', {style: 'background:' + c, 'aria-label': 'Colour ' + c, onclick: e => choose(c, e.target)});
      sw.append(...[...new Set([...used, ...colors])].map(mk), el('input', {type: 'color', value: cur, 'aria-label': 'Any colour', oninput: e => choose(e.target.value)}), el('button', {'aria-label': 'Eraser', onclick: e => choose('', e.target)}, '⌫'));
      put(body, g, sw, el('div', {className: 'bar', style: 'justify-content:center'}, el('button', {onclick: () => { if (hist.length) { px = hist.pop(); paint(); } }}, 'Undo'), el('button', {onclick: () => { hist.push([...px]); px.fill(''); paint(); }}, 'Clear'), el('button', {className: 'main', onclick: safe(async () => use(await api('icons/pixels', 'POST', {pixels: px, label: it.title})))}, 'Use this icon')));
    },
    'My icons': async () => { const l = await api('icons'); put(body, l.length ? grid(l, use, m => led('/api/icons/' + m.id + '.png')) : el('p', {className: 'dim'}, 'Icons you use show up here.')); },
  };
  const open = n => { lastTab = n; onPaste = null; $$('button', tabs).forEach(b => b.ariaSelected = String(b.textContent === n)); safe(T[n])(); };
  tabs.append(...Object.keys(T).map(n => el('button', {role: 'tab', onclick: () => open(n)}, n)));
  put(D, dtop(it.title), big, info, el('div', {className: 'bar', style: 'justify-content:center'}, el('label', {className: 'check'}, el('input', {type: 'checkbox', onchange: e => all = e.target.checked}), 'Use for every track'), it.icon && el('button', {onclick: safe(async () => { await patch('/items/' + it.uid, {icon: ''}); D.close(); })}, 'Remove icon')), tabs, body);
  show(); D.showModal(); if (icon) api('icons').then(l => { const m = l.find(x => x.id === it.icon); if (m && icon === it.icon) show(m); }).catch(() => {});
  open(T[lastTab] ? lastTab : S.status.ai ? 'Draw with AI' : 'yotoicons.com');
}

// ---------- settings
async function settings() {
  const s = await api('settings'), box = $('#p-settings'), st = S.status;
  const save = safe(async d => { Object.assign(s, await api('settings', 'PUT', d)); await refresh(); toast('Saved'); });
  const txt = (k, t, hint, type = 'text') => el('label', {}, t, el('input', {type, value: s[k], placeholder: type === 'password' && s[k + '_set'] ? 'Saved. Type to replace it.' : '', autocomplete: 'off', onchange: e => save({[k]: e.target.value})}), hint && el('small', {}, hint));
  const sel = (k, t, opts, hint) => el('label', {}, t, el('select', {onchange: e => save({[k]: e.target.value})}, opts.map(([v, l]) => el('option', {value: v, selected: s[k] === v}, l))), hint && el('small', {}, hint));
  const test = (what, ok) => { const out = el('span', {className: 'small'}); return el('div', {className: 'bar'}, el('button', {onclick: async () => { out.className = 'small'; out.textContent = 'Checking…'; try { const d = await api('test/' + what); if (d.ok === false) throw new Error(d.error); out.className = 'small good'; out.textContent = ok(d); } catch (e) { out.className = 'small bad'; out.textContent = e.message; } }}, 'Test'), out); };
  const cfModel = el('div'), olModel = el('div'); cfModel.append(sel('comfyui_model', 'Model', [...new Set(['auto', s.comfyui_model])].map(x => [x, x === 'auto' ? 'Pick for me' : x])));
  olModel.append(sel('ollama_model', 'Model', [...new Set(['', s.ollama_model])].map(x => [x, x || 'Pick for me'])));
  if (s.comfyui_url) api('test/comfyui').then(d => put(cfModel, sel('comfyui_model', 'Model', [...new Set(['auto', s.comfyui_model, ...d.models])].map(x => [x, x === 'auto' ? 'Pick for me' : x])), sel('comfyui_lora', 'LoRA', [...new Set(['auto', 'none', s.comfyui_lora, ...d.loras])].map(x => [x, x === 'auto' ? 'Pixel-art LoRA if there is one' : x === 'none' ? 'None' : x])))).catch(() => {});
  if (s.ollama_url) api('test/ollama').then(d => put(olModel, sel('ollama_model', 'Model', [...new Set(['', s.ollama_model, ...d.models])].map(x => [x, x || 'Pick for me'])))).catch(() => {});
  const ao = Object.fromEntries(Object.entries(s).filter(([k]) => k.startsWith('audio_')).map(([k, v]) => [k.slice(6), v])), af = el('div');
  const drawA = () => put(af, audioFields(ao, async d => { Object.assign(ao, d); drawA(); await save(Object.fromEntries(Object.entries(d).map(([k, v]) => ['audio_' + k, v]))); if (S.card) setCard(await api('cards/' + S.card.id)); })); drawA();
  const web = location.protocol === 'https:', here = location.origin + '/callback', local = 'http://127.0.0.1:8787/callback', paste = el('input', {placeholder: 'http://127.0.0.1:8787/callback?code=…', 'aria-label': 'Address after signing in'}), pasteBox = el('div', {hidden: true}, el('p', {}, 'After you sign in, the browser shows a page that cannot load. That is expected. Copy its whole address and paste it here:'), el('form', {className: 'bar', onsubmit: e => { e.preventDefault(); safe(async () => { await api('yoto/finish', 'POST', {url: paste.value}); await refresh(); toast('Yoto connected'); settings(); })(); }}, el('div', {className: 'grow'}, paste), el('button', {className: 'main'}, 'Connect')));
  put(box, el('h1', {}, 'Settings'),
    el('div', {className: 'panel'}, el('h2', {}, 'Yoto account'), el('p', {}, 'Optional. Lets Cardmix create the playlist for you, with audio, icons and cover.'),
      st.yoto ? el('div', {className: 'bar'}, el('strong', {className: 'good'}, 'Connected'), el('button', {onclick: safe(async () => { await api('yoto/disconnect', 'POST'); await refresh(); settings(); })}, 'Disconnect'))
      : [el('ol', {className: 'steps'}, el('li', {}, 'Sign in at ', el('a', {href: 'https://dashboard.yoto.dev/', target: '_blank', rel: 'noreferrer'}, 'dashboard.yoto.dev'), ' and create an app. Choose the ', el('b', {}, 'public client'), ' type.'), el('li', {}, 'Under Allowed Callback URLs, enter ', web ? [el('code', {}, here), ' and '] : '', el('code', {}, local), web ? ', with a comma between.' : '.'), el('li', {}, 'Under Scopes, tick ', el('code', {}, 'user:content:manage'), ' and ', el('code', {}, 'offline_access'), '. Leave the optional fields blank.'), el('li', {}, 'Paste the client ID here. No secret is needed.')),
        txt('yoto_client_id', 'Client ID'), el('div', {className: 'bar'}, web && el('button', {className: 'main', onclick: safe(async () => location = (await api('yoto/connect', 'POST', {redirect: here})).url)}, 'Connect Yoto'),
        el('button', {className: web ? '' : 'main', onclick: () => { const w = window.open('', '_blank'); api('yoto/connect', 'POST', {redirect: local}).then(d => { pasteBox.hidden = false; if (w) { w.opener = null; w.location = d.url; } else location = d.url; }).catch(e => { w?.close(); toast(e.message); }); }}, web ? 'Connect by pasting a link' : 'Connect Yoto')), el('p', {className: 'dim small'}, web ? 'Use the second button if the first does not work.' : 'Yoto refuses plain-http network addresses, so here you finish by pasting a link. If Cardmix also has an https address, connecting from there skips that step.'), pasteBox]),
    el('div', {className: 'panel'}, el('h2', {}, 'Icon drawing'), el('h3', {}, 'ComfyUI draws the pictures'), el('div', {className: 'two'}, txt('comfyui_url', 'Address', 'For example http://192.168.1.10:8188'), cfModel, txt('comfyui_steps', 'Steps', '0 picks a number that suits the model.'), sel('free_vram', 'After drawing', [['true', 'Unload the model from the GPU'], ['false', 'Keep it loaded']])), test('comfyui', d => `${d.device || 'Connected'}, ${d.models.length} usable model${d.models.length === 1 ? '' : 's'}`),
      el('details', {}, el('summary', {style: 'cursor:pointer;padding:8px 0'}, 'Use my own ComfyUI workflow'), el('label', {}, 'Workflow in API format', el('textarea', {value: s.comfyui_workflow, onchange: e => save({comfyui_workflow: e.target.value})}), el('small', {}, 'In ComfyUI, use Export (API). Put %prompt% where the prompt goes and "%seed%" as the seed. %negative% is optional. A plain black background works best.'))),
      el('h3', {style: 'margin-top:18px'}, 'Ollama picks what to draw'), el('div', {className: 'two'}, txt('ollama_url', 'Address', 'For example http://192.168.1.10:11434'), olModel), test('ollama', d => d.models.length + ' models found')),
    el('div', {className: 'panel'}, el('h2', {}, 'Audio for new downloads'), el('p', {className: 'dim small'}, 'Each card can change these. At 192 kbps, a full 5 hours is 432 MB, just under Yoto’s 500 MB.'), af),
    el('div', {className: 'panel'}, el('h2', {}, 'Music library'), el('p', {}, `${(st.tracks || 0).toLocaleString()} tracks in ${(st.albums || 0).toLocaleString()} albums, read from ${st.source === 'plex' ? 'Plex' : 'the folder' + (st.folders?.length > 1 ? 's ' : ' ') + (st.folders || []).join(', ')}.`, st.last_scan ? ' Last scan ' + new Date(st.last_scan * 1000).toLocaleString() + '.' : ''),
      el('div', {className: 'two'}, sel('library_source', 'Read music from', [['auto', 'Plex if set up, otherwise the folder'], ['folder', 'The music folder'], ['plex', 'Plex']]), txt('scan_hours', 'Scan every (hours)', '0 turns automatic scans off.'), txt('plex_url', 'Plex address', 'For example http://192.168.1.10:32400'), txt('plex_token', 'Plex token', 'In Plex Web: any item, Get Info, View XML. It is the end of the address.', 'password'), txt('plex_sections', 'Plex libraries', 'Names, with commas between. Empty means every music library.')), test('plex', d => 'Music libraries: ' + (d.sections.join(', ') || 'none')),
      el('button', {className: 'main', onclick: safe(async () => { await api('scan', 'POST'); await refresh(); toast('Scan started'); })}, 'Scan now')),
    el('p', {className: 'dim small'}, 'Cardmix ' + (st.version || '') + '. Not made by or connected with Yoto.'));
}

function help() {
  const a = (h, t) => el('a', {href: h, target: '_blank', rel: 'noreferrer'}, t);
  put($('#p-help'), el('h1', {}, 'Getting your card onto the player'),
    el('div', {className: 'panel'}, el('h2', {}, 'With a connected Yoto account'), el('ol', {className: 'steps'}, el('li', {}, 'Press ', el('b', {}, 'Send to Yoto'), ' on the Card page. Audio, icons and cover go up together.'), el('li', {}, 'Open the Yoto app and find the playlist in your library.'), el('li', {}, 'Press the three dots, then ', el('b', {}, 'Link to a Card'), '.'), el('li', {}, 'Put a Make Your Own card in the player and press Link. A green tick means it worked.'), el('li', {}, 'Take the card out and put it back in to play it.')), el('p', {className: 'dim'}, 'Changed the tracklist later? Press Update on Yoto. The same card keeps working.')),
    el('div', {className: 'panel'}, el('h2', {}, 'With the ZIP'), el('ol', {className: 'steps'}, el('li', {}, 'Press ', el('b', {}, 'Download as ZIP'), ' and unzip it on a computer.'), el('li', {}, 'Open ', a('https://my.yotoplay.com/my-cards', 'my.yotoplay.com/my-cards'), ' and sign in with your Yoto account.'), el('li', {}, 'Press New Playlist and add every file from the ', el('code', {}, 'audio'), ' folder. The numbers keep the order.'), el('li', {}, 'For each track, press the round icon beside it, open My Icons, and upload the picture with the same number from the ', el('code', {}, 'icons'), ' folder.'), el('li', {}, 'Add ', el('code', {}, 'cover.jpg'), ' if you like, then save.'), el('li', {}, 'Link it to a card in the Yoto app, as above.'), el('li', {}, 'Print ', el('code', {}, 'card-label.png'), ' at 100% (54 × 85.6 mm) as a sticker for the blank card.'))),
    el('div', {className: 'panel'}, el('h2', {}, 'Limits set by Yoto'), el('table', {}, el('tbody', {}, [['One card', '100 tracks, 500 MB, 5 hours'], ['One track', '100 MB, 60 minutes'], ['Icon', '16×16 pixels. Transparent and black pixels stay dark']].map(([x, y]) => el('tr', {}, el('th', {}, x), el('td', {}, y)))))),
    el('div', {className: 'panel'}, el('h2', {}, 'Which audio settings?'), el('p', {}, 'MP3 at 192 kbps suits music. For stories and spoken word, 96 kbps mono sounds fine and takes half the space. Use Even out when songs from different albums jump in volume. FLAC and WAV fill a card quickly and gain little on a small speaker.')));
}

// ---------- start
function route() {
  const p = location.hash.slice(1) || 'library', page = ['library', 'card', 'settings', 'help'].includes(p) ? p : 'library', wide = page === 'settings' || page === 'help';
  $$('.page').forEach(x => x.classList.toggle('on', x.id === 'p-' + page)); $('main').classList.toggle('split', !wide);
  $$('#nav a').forEach(x => { const on = x.hash === '#' + page; x.classList.toggle('on', on); on ? x.setAttribute('aria-current', 'page') : x.removeAttribute('aria-current'); });
  if (page === 'settings') safe(settings)(); if (page === 'help') help(); scrollTo(0, 0);
}
let scanT;
async function refresh() {
  const was = S.status.scan; S.status = await api('status'); const j = S.status.scan, n = $('#scan'); n.hidden = !j; if (j) n.textContent = 'Reading your music. ' + (j.message || '');
  clearTimeout(scanT); if (j) scanT = setTimeout(() => refresh().catch(() => {}), 2500);
  if ((was && !j) || (j && !$('.albums', $('#results')) && !view.album)) safe(search)();
}
addEventListener('hashchange', route);
(async () => {
  try { await refresh(); S.cards = await api('cards'); const id = localStorage.getItem('card'), c = S.cards.find(x => x.id === id) || S.cards[0]; if (c) await pick(c.id); else setCard(null); route(); await search(); if (!S.status.last_scan) setTimeout(() => refresh().catch(() => {}), 4500); }
  catch (e) { toast(e.message); route(); }
})();
