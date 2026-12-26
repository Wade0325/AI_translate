const STORED_ADDRESSES = ['/', '/transcribe', '/result', '/tasks', '/history', '/billing', '/settings'];

/**
 * v0.1.0 沒有告訴瀏覽器頁面可以留多久，瀏覽器照檔案時間自己推算，有好幾天不問伺服器。
 * 不會再有人從 v0.1.0 直接升級時，這個檔案就可以刪。
 *
 * @param {string} search
 */
export async function refreshStoredPages(search) {
  if (!new URLSearchParams(search).has('v')) return;
  await Promise.allSettled(STORED_ADDRESSES.map((address) => fetch(address, { cache: 'reload' })));
}
