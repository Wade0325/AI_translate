import { afterEach, describe, expect, it, vi } from 'vitest';
import { refreshStoredPages } from './storedPages.js';

/** 瀏覽器收到的請求：[網址, 選項]。 */
function recordRequests(answer = async () => new Response('')) {
  const requests = [];
  vi.stubGlobal('fetch', (url, options) => {
    requests.push([url, options]);
    return answer();
  });
  return requests;
}

describe('refreshStoredPages：把 v0.1.0 存在瀏覽器裡的頁面換成這一版（#379）', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('啟動器打開的網址帶著版本號：首頁與每一個網址固定的頁面，都不看存著的那一份，重新抓一次', async () => {
    const requests = recordRequests();

    await refreshStoredPages('?v=v0.2.1.400');

    const reload = { cache: 'reload' };
    expect(requests).toEqual([
      ['/', reload], ['/transcribe', reload], ['/result', reload], ['/tasks', reload],
      ['/history', reload], ['/billing', reload], ['/settings', reload],
    ]);
  });

  it('平常打開不抓', async () => {
    const requests = recordRequests();

    await refreshStoredPages('');
    await refreshStoredPages('?segment=0.0001');

    expect(requests).toEqual([]);
  });

  it('抓不到就算了，不丟例外', async () => {
    recordRequests(async () => { throw new TypeError('Failed to fetch'); });

    await expect(refreshStoredPages('?v=v0.2.1.400')).resolves.toBeUndefined();
  });
});
