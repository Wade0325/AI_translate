import { afterEach, describe, expect, it, vi } from 'vitest';
import { isAnotherVersion, servesAnotherVersion } from './pageVersion.js';

/** 建置好的首頁（Vite 的輸出）：JS 與 CSS 的檔名帶內容的雜湊。 */
const builtPage = ({ js = 'Xbn9JF0K', css = 'DGbzGfMH' } = {}) => `<!DOCTYPE html>
<html lang="zh-TW">
  <head>
    <title>Mimiji - 日文、中文語音轉錄與字幕</title>
    <link rel="icon" href="/icon.svg" type="image/svg+xml" />
    <script type="module" crossorigin src="/assets/index-${js}.js"></script>
    <link rel="stylesheet" crossorigin href="/assets/index-${css}.css">
  </head>
  <body class="font-sans antialiased"><div id="root"></div></body>
</html>`;

/** 正在跑的這一頁載入的檔案。 */
const RUNNING = [
  'http://127.0.0.1:8000/icon.svg',
  'http://127.0.0.1:8000/assets/index-Xbn9JF0K.js',
  'http://127.0.0.1:8000/assets/index-DGbzGfMH.css',
];

describe('isAnotherVersion：伺服器現在給的頁面，和正在跑的這一頁是不是不同的版本（#379）', () => {
  it('同一個版本：頁面用到的檔案，這一頁都載入過', () => {
    expect(isAnotherVersion(builtPage(), RUNNING)).toBe(false);
  });

  it('換了版本：程式或樣式的檔名不同', () => {
    expect(isAnotherVersion(builtPage({ js: 'BBBBBBBB' }), RUNNING)).toBe(true);
    expect(isAnotherVersion(builtPage({ css: 'BBBBBBBB' }), RUNNING)).toBe(true);
  });

  it('這一頁另外載入的檔案不影響：開 Usage & Billing 頁才載入的檔案、瀏覽器擴充功能加的', () => {
    const page = [...RUNNING, 'http://127.0.0.1:8000/assets/BillingPage-CCCCCCCC.js', 'chrome-extension://abcdefgh/inject.js'];

    expect(isAnotherVersion(builtPage(), page)).toBe(false);
  });

  it('開發模式不比：進入點的檔名固定，改過程式之後只多了時間，畫面由 Vite 自己更新', () => {
    const served = `<html><head><script type="module" src="/@vite/client"></script></head>
      <body><script type="module" src="/src/main.jsx?t=1798211706631"></script></body></html>`;

    expect(isAnotherVersion(served, ['http://localhost:5173/@vite/client', 'http://localhost:5173/src/main.jsx'])).toBe(false);
  });

  it('回來的不是這個 app 的頁面：不知道換了沒有，當成沒有', () => {
    expect(isAnotherVersion('<html><body><h1>502 Bad Gateway</h1></body></html>', RUNNING)).toBe(false);
  });
});

describe('servesAnotherVersion：問伺服器現在是不是另一個版本（#379）', () => {
  /** 瀏覽器的 fetch：存著 stored 這一份首頁，沒有說不要用它的時候就拿它來回答。 */
  const browser = ({ stored, served }) => vi.stubGlobal('fetch', async (url, { cache = 'default' } = {}) => (
    new Response(url === '/' && cache === 'no-store' ? served : stored)));
  afterEach(() => vi.unstubAllGlobals());

  it('瀏覽器還存著 v0.1.0 的首頁：比的是伺服器現在給的，不是它', async () => {
    browser({ stored: builtPage({ js: 'AAAAAAAA' }), served: builtPage() });

    expect(await servesAnotherVersion(RUNNING)).toBe(false);
  });

  it('伺服器換了版本，瀏覽器存著的還是正在跑的這一版', async () => {
    browser({ stored: builtPage(), served: builtPage({ js: 'BBBBBBBB' }) });

    expect(await servesAnotherVersion(RUNNING)).toBe(true);
  });
});
