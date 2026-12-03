// 從下面拉出個股頁的面板（iframe 載入 ?stock=…&embed=1）。卡片牆和首頁（home.js）共用。
//   Sheet.create({ short, onClose }) → { open(href, opener), close(), isOpen(), el }
//     short：矮一點的面板（首頁用，.sheet-short）；onClose：使用者自己關掉時（✕、點旁邊的暗處、Esc）才呼叫，程式叫 close() 不呼叫。
//     open(href, opener)：href 是個股頁的網址（「開成整頁」用這個），opener 是關掉後焦點要回去的元素。
//   面板打開時 Tab 只在面板裡轉（開成整頁、關閉、iframe），不會跑到後面的東西。
// 卡片牆（有 .row 的頁面）：點一檔不換頁，拉出面板；網址會換成個股頁的網址（pushState），上一頁、Esc、點旁邊的暗處都會關掉；
// 關掉後焦點回到原本那一列；按「下一頁」回到個股頁的網址會再打開面板。
// 沒有 JavaScript、或按著 Ctrl／⌘／Shift 點（另開分頁）時，照樣是一般連結。
window.Sheet = {
  create({ short = false, onClose } = {}) {
    const sheet = document.createElement('div');
    sheet.className = short ? 'sheet sheet-short' : 'sheet';
    sheet.hidden = true;
    sheet.innerHTML = '<div class="sheet-scrim"></div><div class="sheet-panel" role="dialog" aria-modal="true" aria-label="個股頁">'
      + '<div class="sheet-bar"><a class="sheet-full" href="#">開成整頁 ↗</a><button type="button" class="sheet-close" aria-label="關閉">✕</button></div>'
      + '<iframe title="個股頁"></iframe><span class="sheet-end" tabindex="0"></span></div>';
    document.body.append(sheet);
    const frame = sheet.querySelector('iframe'), full = sheet.querySelector('.sheet-full'), closeBtn = sheet.querySelector('.sheet-close');
    // 在 iframe 裡按 Tab 走出最後一個連結時，焦點會落到 iframe 後面的這一格：轉回面板最前面
    sheet.querySelector('.sheet-end').addEventListener('focus', () => full.focus());
    // 不用 frame.src：iframe 換網址會在上一頁紀錄多疊一筆，history.back() 就只退 iframe、網址留在個股頁
    const load = url => frame.contentWindow.location.replace(url);
    let opener = null;

    function open(href, from) {
      opener = from;
      const url = new URL(href, location.href);
      full.href = url.href;
      url.searchParams.set('embed', '1');
      load(url.href);
      sheet.hidden = false;
      document.documentElement.classList.add('sheet-open');
      closeBtn.focus();
    }
    function close() {
      if (sheet.hidden) return;
      sheet.hidden = true;
      load('about:blank');
      document.documentElement.classList.remove('sheet-open');
      opener?.focus();
    }
    // 使用者自己關掉：先關，再讓頁面做自己的事（卡片牆要退回上一筆網址）
    function dismiss() { if (sheet.hidden) return; close(); onClose?.(); }
    sheet.querySelector('.sheet-scrim').addEventListener('click', dismiss);
    closeBtn.addEventListener('click', dismiss);
    // Esc 關掉面板；preventDefault 讓頁面自己的 Esc（首頁的解除鎖定）知道這一下已經用掉了
    const onEsc = e => { if (e.key === 'Escape' && !sheet.hidden) { e.preventDefault(); dismiss(); } };
    document.addEventListener('keydown', onEsc);
    // 焦點在 iframe 裡時，Esc 送到 iframe 的頁面（同一個網站，可以直接聽）
    frame.addEventListener('load', () => { try { frame.contentDocument?.addEventListener('keydown', onEsc); } catch { /* 讀不到就算了 */ } });
    // 「開成整頁」後按上一頁、瀏覽器從快取（bfcache）還原時，面板還開著：關掉
    window.addEventListener('pageshow', e => { if (e.persisted) close(); });
    // 焦點鎖在面板裡
    // Shift+Tab 從面板第一個按鈕往回：跳到 iframe 裡最後一個能按的東西（同一個網站，讀得到）；讀不到就停在 iframe
    function focusLastInFrame() {
      try {
        const all = frame.contentDocument.querySelectorAll('a[href], button, summary, input, select, textarea, [tabindex]:not([tabindex="-1"])');
        const last = [...all].reverse().find(n => !n.closest('[hidden]') && n.getClientRects().length);
        if (last) { last.focus(); return; }
      } catch { /* 讀不到 iframe 的內容 */ }
      frame.focus();
    }
    sheet.addEventListener('keydown', e => {
      if (e.key !== 'Tab') return;
      const items = [full, closeBtn, frame];
      const i = items.indexOf(document.activeElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); focusLastInFrame(); }
      else if (!e.shiftKey && i === items.length - 1) { e.preventDefault(); items[0].focus(); }
    });
    return { open, close, isOpen: () => !sheet.hidden, el: sheet };
  },
};

// 卡片牆：點一列拉出面板，網址跟著換
(() => {
  if (!document.querySelector('.row .nm a')) return;
  // backPending：關面板時叫了 history.back()、popstate 還沒回來；這段時間點別列不開，免得上一頁晚到把新開的面板關掉
  let listUrl = location.href, backPending = false;
  // 使用者關掉：退回開面板前的那一筆（不多疊一筆），上一頁才不會又回到個股頁的網址
  const sheet = Sheet.create({
    onClose: () => { if (history.state?.sheet) { backPending = true; history.back(); } else history.replaceState(null, '', listUrl); },
  });
  function open(link, push) {
    if (push) { listUrl = location.href; history.pushState({ sheet: true }, '', link.href); }
    sheet.open(link.href, link);
  }
  document.addEventListener('click', e => {
    const a = e.target.closest('.row .nm a');
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    if (!backPending) open(a, true);
  });
  // 開成整頁（同一個分頁）：先把這一筆換回卡片牆的網址，從整頁按上一頁才回到卡片牆，不會再載入一次個股整頁
  sheet.el.querySelector('.sheet-full').addEventListener('click', e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    history.replaceState(null, '', listUrl);
  });
  // 面板跟著目前這一筆網址：是面板那一筆就打開（找得到那一列就用那一列當 opener），不是就關掉
  function syncToHistory() {
    if (history.state?.sheet) {
      const id = new URL(location.href).searchParams.get('stock');
      const link = [...document.querySelectorAll('.row .nm a')].find(a => new URL(a.href).searchParams.get('stock') === id);
      if (link) { open(link, false); return; }
    }
    sheet.close();
  }
  // 上一頁、下一頁：面板跟著網址開關
  window.addEventListener('popstate', () => { backPending = false; syncToHistory(); });
  // bfcache 還原：Sheet 先關掉面板；停在面板那一筆（面板開著時直接打網址離開、再按上一頁）就再打開，網址和面板才對得上
  window.addEventListener('pageshow', e => { if (e.persisted) { backPending = false; syncToHistory(); } });
})();
