// 深淺色：在 <head> 裡同步載入（不加 defer），畫面畫出來以前就決定好，不會先閃一下深色。
// 使用者按過切換鈕就照他選的（存在 localStorage）；沒按過跟著系統設定，系統改了也跟著改。
// 換了以後發 themechange 事件（home.js 的報價牆重讀顏色）；同一個瀏覽器的其他分頁、監控名單拉出的個股頁（iframe）也跟著換。
(() => {
  const root = document.documentElement, KEY = 'theme', light = matchMedia('(prefers-color-scheme: light)');
  const saved = () => { try { const t = localStorage.getItem(KEY); return t === 'light' || t === 'dark' ? t : null; } catch { return null; } };
  // 瀏覽器上方的顏色（theme-color，用 style.css 的 --bg）、切換鈕的開關狀態：跟著目前的主題
  function sync() {
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim();
    for (const b of document.querySelectorAll('.theme-btn')) b.setAttribute('aria-checked', root.dataset.theme === 'light');
  }
  function apply(t) {
    if (root.dataset.theme === t) return;
    root.dataset.theme = t;
    sync();
    dispatchEvent(new Event('themechange'));
  }
  const current = () => saved() || (light.matches ? 'light' : 'dark');
  apply(current());
  light.addEventListener('change', () => apply(current()));
  addEventListener('storage', e => { if (e.key === KEY) apply(current()); });
  document.addEventListener('DOMContentLoaded', sync);   // meta、切換鈕在這支程式之後才讀到：讀完再對一次
  document.addEventListener('click', e => {
    if (!e.target.closest('.theme-btn')) return;
    const t = root.dataset.theme === 'light' ? 'dark' : 'light';
    try { localStorage.setItem(KEY, t); } catch { /* 無痕模式存不了：這一頁照樣換 */ }
    apply(t);
  });
})();
