// 首頁（templates/home.html）：全幅報價牆。
//   牆：卡片牆列出的股票散在格子裡（左邊色條＝狀態顏色），其他格是裝飾用的代號和跳動的小長條，整面一直往上捲、跟著游標微微浮動。
//   追蹤框：沒人動時自己飄；滑到一檔上框住它；點一下鎖定，右邊出現小卡（狀態、大字、進度、處置資訊）。
//   看個股頁：不換頁，從下面拉出個股頁（iframe 載入 ?stock=…&embed=1）；Ctrl／⌘／Shift 點照樣另開分頁。
//   捲動：滾輪、拖曳（手機也行）、方向鍵、PageUp／PageDown；手動捲的時候自動捲動先停，放手 3 秒後接回。
// 監視器效果是首頁的主角，不跟著系統的「減少動態效果」關掉；訊號干擾每 5 秒一次、0.15 秒，每秒閃動遠少於 3 次。
(() => {
  const DATA = JSON.parse(document.getElementById('home-data').textContent);
  const STOCKS = DATA.stocks;
  const $ = id => document.getElementById(id);
  const css = getComputedStyle(document.documentElement);
  const tones = new Map();   // 每個變數讀一次就好，不必每格每幀都查；換深淺色（static/theme.js 發 themechange）時清掉重讀
  const tone = t => { if (!tones.has(t)) { const v = css.getPropertyValue('--' + t).trim(); if (!v) return v; tones.set(t, v); } return tones.get(t); };
  const toneOf = s => s.tone || 'faint';   // 「其他」用灰色（藍色是連結）
  const stockHref = s => `?stock=${encodeURIComponent(s.id)}&date=${DATA.day}&from=home`;   // from=home：個股頁的返回連結回首頁
  const esc = t => String(t).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

  // 顆粒、時鐘（民國年，到分鐘）
  const g = document.createElement('canvas'); g.width = g.height = 160;
  const gx = g.getContext('2d'), img = gx.createImageData(160, 160);
  for (let i = 0; i < img.data.length; i += 4) { const v = Math.random() * 255; img.data[i] = img.data[i + 1] = img.data[i + 2] = v; img.data[i + 3] = 255; }
  gx.putImageData(img, 0, 0); $('grain').style.backgroundImage = `url(${g.toDataURL()})`;

  // 報價牆
  const cv = $('feed'), ctx = cv.getContext('2d');
  // 篩選：只亮選了的那幾區（views.SECTIONS 的代號），其他淡掉；一開始選哪幾區照主標框按鈕的 aria-pressed（home.html：預設全選）
  const only = new Set([...document.querySelectorAll('.targets a[aria-pressed="true"]')].map(a => a.dataset.section));
  const shown = cell => only.has(cell.stock.section);
  let W, H, dpr, cols, rows, cw, ch = 92, cells = [], stockCells = [], sweep = null;   // stockCells：有股票的格子（閃框、點擊、鎖定只找這些）
  let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  function build() {
    seed = 7; cells = [];
    const total = cols * rows, used = new Set();
    // 股票只放中間看得到的欄（第 0 欄、最後一欄是浮動時補邊的，幾乎看不到）
    const edge = k => k % cols === 0 || k % cols === cols - 1;
    const slots = STOCKS.map((_, i) => {
      let k = Math.floor((i + .5) / STOCKS.length * rows) * cols + 1 + (i * 3 + 1) % (cols - 2);
      while (used.has(k % total) || edge(k)) k++;
      used.add(k % total); return k % total;
    });
    const at = new Map(slots.map((k, i) => [k, STOCKS[i]]));
    for (let i = 0; i < total; i++) {
      cells.push({ r: Math.floor(i / cols), c: i % cols, stock: at.get(i) || null,
        code: String(1100 + Math.floor(rnd() * 8800)), bars: [rnd(), rnd(), rnd(), rnd(), rnd(), rnd()], flick: rnd() });
    }
    stockCells = cells.filter(c => c.stock);
  }
  function layout() {
    dpr = Math.min(devicePixelRatio || 1, 2); W = innerWidth; H = innerHeight;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const vis = Math.max(3, Math.round(W / 170)); cw = W / vis; cols = vis + 2; ch = W < 720 ? 84 : 96;   // 左右各多畫一欄，浮動時邊緣不會露空
    rows = Math.max(Math.ceil(H / ch) + 2, Math.ceil(STOCKS.length / (cols - 2)) + 2); build();
    makeSweep();
  }
  // 滾動亮帶：漸層從 0 到 120px，每幀用 translate 移到該在的位置；換大小、換深淺色時重建
  function makeSweep() {
    sweep = ctx.createLinearGradient(0, 0, 0, 120);
    const rgb = tone('deco-sweep');
    sweep.addColorStop(0, `rgba(${rgb}, 0)`); sweep.addColorStop(.5, `rgba(${rgb}, .05)`); sweep.addColorStop(1, `rgba(${rgb}, 0)`);
  }
  layout();
  // 重排後格子是新的物件：鎖定的那檔換成新格子（同一檔股票），閃框清掉，免得框到舊位置
  addEventListener('themechange', () => { tones.clear(); makeSweep(); });
  addEventListener('resize', () => { layout(); pings = []; if (locked) locked = stockCells.find(c => c.stock === locked.stock) || null; });

  let offset = 0;
  const pan = { x: 0, y: 0 };   // 視差：整面牆跟著游標微微反向位移，沒人動時自己慢慢漂
  const TOPBAR = 56;            // 導覽列高度：牆從它下面開始
  const cellRect = cell => { const T = rows * ch; return { x: (cell.c - 1) * cw + pan.x, y: ((((cell.r * ch + offset) % T) + T) % T) - ch + pan.y + TOPBAR, w: cw, h: ch }; };
  let pings = [], lastPing = 0, lastGlitch = 0, glitchUntil = 0, locked = null;
  function draw(t) {
    ctx.fillStyle = tone('surface'); ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = tone('line'); ctx.lineWidth = 1;
    for (const cell of cells) {
      const R = cellRect(cell); if (R.y > H || R.y + R.h < 0) continue;
      ctx.strokeRect(R.x + .5, R.y + .5, R.w, R.h);
      const s = cell.stock, px = R.x + 14, py = R.y + 30;
      if (s) {
        const c = tone(toneOf(s));
        ctx.globalAlpha = shown(cell) ? 1 : .15;   // 篩選時不是這一區的淡掉
        ctx.fillStyle = c; ctx.fillRect(R.x + 1, R.y + 1, 3, R.h - 1);
        ctx.font = '600 19px "IBM Plex Mono", Consolas, monospace'; ctx.fillStyle = tone('ink'); ctx.fillText(s.id, px, py);
        ctx.font = '500 13px "Noto Sans TC", sans-serif'; ctx.fillStyle = tone('muted'); ctx.fillText(s.name, px, py + 22);
        ctx.font = '700 12px "Noto Sans TC", sans-serif'; ctx.fillStyle = c; ctx.fillText('● ' + (s.status || s.headline), px, py + 42);
        if (s.close) {   // 右上角：收盤價，下面漲跌（漲紅▲、跌綠▼，平盤灰）
          const rx = R.x + R.w - 12; ctx.textAlign = 'right';
          ctx.font = '500 14px "IBM Plex Mono", Consolas, monospace'; ctx.fillStyle = tone('ink'); ctx.fillText(s.close, rx, py - 2);
          if (s.change) { ctx.font = '600 12px "IBM Plex Mono", Consolas, monospace'; ctx.fillStyle = tone({ up: 'up', down: 'down' }[s.change.kind] || 'faint'); ctx.fillText(s.change.text, rx, py + 18); }
          ctx.textAlign = 'left';
        }
        ctx.globalAlpha = 1;
      } else {
        const fl = ((t / 900 + cell.flick * 10) % 10) < .08;
        ctx.font = '500 17px "IBM Plex Mono", Consolas, monospace'; ctx.fillStyle = tone(fl ? 'deco-hi' : 'deco'); ctx.fillText(cell.code, px, py);
        ctx.fillStyle = tone('deco-bar');
        cell.bars.forEach((b, k) => { const v = b + .25 * Math.sin(t / 380 + cell.flick * 40 + k); const bh = 4 + Math.max(0, Math.min(1, v)) * 16; ctx.fillRect(px + k * 9, R.y + R.h - 14 - bh, 5, bh); });
      }
    }
    // 自動偵測：每隔一段時間在一檔看得到的股票上閃一個框
    if (t - lastPing > 1300) {
      const vis = stockCells.filter(c => c !== locked && shown(c) && (() => { const R = cellRect(c); return R.y > 0 && R.y + R.h < H; })());
      if (vis.length) pings.push({ cell: vis[Math.floor(Math.random() * vis.length)], t0: t });
      lastPing = t;
    }
    while (pings.length && t - pings[0].t0 >= 1400) pings.shift();   // 照時間先後放的，過期的都在最前面
    for (const p of pings) {
      const R = cellRect(p.cell), a = 1 - (t - p.t0) / 1400, c = tone(toneOf(p.cell.stock)), m = 6 + (1 - a) * 6, L = 10;
      ctx.globalAlpha = a; ctx.strokeStyle = c; ctx.lineWidth = 2;
      const x0 = R.x + m, y0 = R.y + m, x1 = R.x + R.w - m, y1 = R.y + R.h - m;
      ctx.beginPath();
      [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]].forEach(([x, y, dx, dy]) => { ctx.moveTo(x + dx * L, y); ctx.lineTo(x, y); ctx.lineTo(x, y + dy * L); });
      ctx.stroke(); ctx.globalAlpha = 1; ctx.lineWidth = 1;
    }
    // 滾動亮帶
    const by = ((t * .08) % (H + 200)) - 100;
    ctx.translate(0, by - 60); ctx.fillStyle = sweep; ctx.fillRect(0, 0, W, 120); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    // 訊號干擾：幾條水平切片錯位
    if (t - lastGlitch > 5000) { lastGlitch = t; glitchUntil = t + 150; }
    if (t < glitchUntil) {
      for (let i = 0; i < 3; i++) {
        const y = Math.random() * H, h = 6 + Math.random() * 26, dx = (Math.random() - .5) * 50;
        ctx.drawImage(cv, 0, y * dpr, W * dpr, h * dpr, dx, y, W, h);
      }
    }
  }

  // 追蹤框、捲動
  const box = $('tbox'), label = $('tlabel');
  const B = { x: innerWidth / 2 - 60, y: innerHeight / 2 - 40, w: 120, h: 80 };
  let pointer = null, lastMove = -1e9;
  const hitCell = (x, y) => stockCells.find(c => { if (!shown(c)) return false; const R = cellRect(c); return x >= R.x && x < R.x + R.w && y >= R.y && y < R.y + R.h; });
  let vel = 0, lastManual = -1e9, drag = null, dragged = false;
  cv.addEventListener('wheel', e => { if (e.ctrlKey) return;   // 觸控板捏合、Ctrl＋滾輪：照瀏覽器縮放
    e.preventDefault(); vel += -e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? innerHeight : 1) * .12; lastManual = performance.now(); }, { passive: false });
  cv.addEventListener('pointermove', e => {
    pointer = { x: e.clientX, y: e.clientY }; lastMove = performance.now();
    if (drag) { const dy = e.clientY - drag.y; if (Math.abs(e.clientY - drag.y0) > 6) dragged = true; offset += dy; vel = dy * .6; drag.y = e.clientY; lastManual = performance.now(); }
  });
  cv.addEventListener('pointerdown', e => { if (e.button !== 0) return;   // 只有左鍵（觸控、筆也是 0）拖曳；右鍵選單會吃掉放開
    pointer = { x: e.clientX, y: e.clientY }; lastMove = performance.now(); drag = { y: e.clientY, y0: e.clientY }; dragged = false; cv.setPointerCapture(e.pointerId); });
  const endDrag = () => { drag = null; };
  cv.addEventListener('pointerup', endDrag); cv.addEventListener('pointercancel', endDrag); cv.addEventListener('lostpointercapture', endDrag);
  cv.addEventListener('pointerleave', () => { pointer = null; });
  addEventListener('keydown', e => {
    if (e.target.closest('input, textarea, select, #panel') || sheet.isOpen()) return;
    const k = { ArrowDown: -60, ArrowUp: 60, PageDown: -innerHeight * .8, PageUp: innerHeight * .8 }[e.key];
    if (k) { e.preventDefault(); offset += k; vel = 0; lastManual = performance.now(); }
  });
  cv.addEventListener('click', e => { if (dragged) { dragged = false; return; } const cell = hitCell(e.clientX, e.clientY); if (cell) lock(cell); else if (locked) unlock(); });

  // 主標框：手機預設收起，畫面留給報價牆
  const titleEl = document.querySelector('.title'), foldBtn = $('foldTitle');
  const setFold = f => { titleEl.classList.toggle('folded', f); foldBtn.textContent = f ? '展開' : '收起'; foldBtn.setAttribute('aria-expanded', String(!f)); };
  setFold(matchMedia('(max-width: 720px)').matches);
  foldBtn.addEventListener('click', () => setFold(!titleEl.classList.contains('folded')));

  // 鎖定後的小卡
  const panel = $('panel');
  function lock(cell) {
    locked = cell; const s = cell.stock;
    panel.style.setProperty('--c', tone(toneOf(s)));
    $('pCode').textContent = s.id; $('pName').textContent = s.name;
    $('pPill').textContent = s.status; $('pPill').hidden = !s.status;
    $('pLead').textContent = s.headline;
    $('pProg').innerHTML = s.progress ? `<span class="bar">${s.progress.kept_cells.map(on => `<i class="${on ? 'on' : ''}"></i>`).join('')}</span><span>${esc(s.progress.label)}</span>` : '';
    const chg = s.change ? ` <span class="chg ${esc(s.change.kind)} mono">${esc(s.change.text)}</span>` : '';   // 收盤價後面的漲跌，顏色同卡片牆
    $('pFacts').innerHTML = s.facts.map(([a, b]) => `<dt>${esc(a)}</dt><dd>${esc(b)}${a === '收盤' ? chg : ''}</dd>`).join('');
    $('pTags').innerHTML = s.tags.map(t => `<span>${esc(t)}</span>`).join(''); $('pTags').hidden = !s.tags.length;
    $('pSum').textContent = s.summary; $('pSum').hidden = !s.summary;
    $('pGo').href = stockHref(s);
    panel.hidden = false;
  }
  // 焦點在小卡裡（✕、看個股頁）時，小卡藏起來焦點會掉到 body：移回牆上那一檔在 .pick 裡的連結
  function unlock() {
    const id = locked?.stock.id, hadFocus = panel.contains(document.activeElement);
    locked = null; panel.hidden = true;
    if (hadFocus) document.querySelector(`.pick a[data-id="${CSS.escape(id)}"]`)?.focus();
  }
  // 鍵盤：牆上股票的連結（.pick）按 Enter 就鎖定那一格，並把牆捲到看得到的位置
  document.querySelector('.pick').addEventListener('click', e => {
    const a = e.target.closest('a[data-id]');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const cell = stockCells.find(c => c.stock.id === a.dataset.id);
    if (!cell) return;
    e.preventDefault();
    const R = cellRect(cell); offset += (H / 2) - (R.y + R.h / 2); vel = 0; lastManual = performance.now();
    lock(cell); $('pGo').focus();
  });
  $('pClose').addEventListener('click', unlock);

  // 主標框裡的分頁按鈕：按一下關掉那一區、再按打開；Ctrl／⌘／Shift 點照樣開卡片牆
  const targets = document.querySelectorAll('.targets a[data-section]');
  for (const a of targets) a.addEventListener('click', e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const key = a.dataset.section;
    if (only.has(key)) only.delete(key); else only.add(key);
    a.setAttribute('aria-pressed', String(only.has(key)));
    pings = [];
    if (locked && !shown(locked)) unlock();
  });

  // 看個股頁：從下面拉出（static/sheet.js，和卡片牆同一種面板，矮一點）；關掉後焦點回到「看個股頁」
  const sheet = Sheet.create({ short: true });
  $('pGo').addEventListener('click', e => { if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || !locked) return; e.preventDefault(); sheet.open(stockHref(locked.stock), $('pGo')); });
  // Esc：面板開著時 sheet.js 先關面板（defaultPrevented），沒開才解除鎖定
  addEventListener('keydown', e => { if (e.key === 'Escape' && !e.defaultPrevented && !sheet.isOpen() && locked) unlock(); });

  // 特寫小窗：先縮小再放大，低畫質監控感
  const zoom = $('zoom'), zx = zoom.getContext('2d');
  const small = document.createElement('canvas'); small.width = 120; small.height = 52; const sx = small.getContext('2d');
  function drawZoom(R) {
    const cx = R.x + R.w / 2, cy = R.y + R.h / 2, zw = R.w * 1.4, zh = zw * (140 / 320);
    sx.drawImage(cv, (cx - zw / 2) * dpr, (cy - zh / 2) * dpr, zw * dpr, zh * dpr, 0, 0, small.width, small.height);
    zx.imageSmoothingEnabled = false; zx.drawImage(small, 0, 0, zoom.width, zoom.height);
    zx.fillStyle = 'rgba(0,0,0,.25)'; for (let y = 0; y < zoom.height; y += 3) zx.fillRect(0, y, zoom.width, 1);
  }

  let prev = performance.now();
  function frameLoop(t) {
    const dt = Math.min(64, t - prev); prev = t;
    offset += vel * dt / 16.7; vel *= Math.pow(.9, dt / 16.7); if (Math.abs(vel) < .01) vel = 0;   // 慣性
    const idle = performance.now() - lastManual, auto = idle < 3000 ? 0 : Math.min(1, (idle - 3000) / 1500);
    if (!drag && !locked) offset += dt * .035 * auto;   // 點了一檔（鎖定、小卡開著）：自動捲動停下，那一格待在原地；解除鎖定後接回
    const px = pointer ? (pointer.x / W - .5) * -36 : 0, py = pointer ? (pointer.y / H - .5) * -24 : 0;
    const tx = px + Math.sin(t / 4200) * 16, ty = py + Math.cos(t / 5300) * 10;
    const f = 1 - Math.pow(1 - .04, dt / 16.7); pan.x += (tx - pan.x) * f; pan.y += (ty - pan.y) * f;
    if (!sheet.isOpen()) draw(t);   // 面板蓋住牆時不畫牆（捲動、追蹤框照算，關掉後接得上）
    let T, text = '', c = tone('hud');
    const hover = pointer && !locked ? hitCell(pointer.x, pointer.y) : null;
    if (locked) {
      const R = cellRect(locked); T = { x: R.x + 5, y: R.y + 5, w: R.w - 10, h: R.h - 10 };
      text = `LOCKED · ${locked.stock.id}`; c = tone(toneOf(locked.stock)); drawZoom(R);
    } else if (hover) {
      const R = cellRect(hover); T = { x: R.x + 5, y: R.y + 5, w: R.w - 10, h: R.h - 10 };
      text = `TARGET ${hover.stock.id} · ${hover.stock.headline}`;
    } else if (pointer && t - lastMove < 5000) {
      T = { x: pointer.x - 60, y: pointer.y - 40, w: 120, h: 80 };
    } else {
      const ax = W * (.5 + .32 * Math.sin(t / 2600)), ay = H * (.42 + .25 * Math.sin(t / 1900 + 1));
      T = { x: ax - 60, y: ay - 40, w: 120, h: 80 };
    }
    const k = 1 - Math.pow(1 - .14, dt / 16.7);
    for (const key of ['x', 'y', 'w', 'h']) B[key] += (T[key] - B[key]) * k;
    box.style.transform = `translate(${B.x}px, ${B.y}px)`; box.style.width = B.w + 'px'; box.style.height = B.h + 'px';
    box.style.setProperty('--c', c); if (label.textContent !== text) { label.textContent = text; label.hidden = !text; }
    if (document.hidden) { running = false; return; }   // 分頁看不到時停下來，回來再接（visibilitychange）
    requestAnimationFrame(frameLoop);
  }
  let running = false, ready = false;
  const start = () => { if (running || !ready || document.hidden) return; running = true; prev = performance.now(); requestAnimationFrame(frameLoop); };
  document.addEventListener('visibilitychange', start);
  // canvas 用的字型不在畫面上出現時瀏覽器不會下載，先叫它載入再開始畫
  Promise.all(['600 19px "IBM Plex Mono"', '500 13px "Noto Sans TC"'].map(f => document.fonts.load(f))).catch(() => {})
    .finally(() => { ready = true; start(); });
})();
