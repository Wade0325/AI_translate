/** v0.1.0 的每一頁。寫在這裡，不從 constants/pages.js 拿：之後頁面換了網址，瀏覽器存著的還是這幾個。 */
const STORED_ADDRESSES = ['/', '/transcribe', '/result', '/tasks', '/history', '/billing', '/settings'];

/**
 * 把 v0.1.0 存在瀏覽器裡的頁面換成這一版（#379）。
 *
 * v0.1.0 沒有告訴瀏覽器頁面可以留多久，瀏覽器照檔案時間自己推算，有好幾天不問伺服器：升級之後自己打網址，看到的還是舊的
 * 畫面。啟動器打開的網址帶著版本號（/?v=…），一定是這一版，所以由它把瀏覽器存著的每一頁重新抓一次。
 *
 * 只為了 v0.1.0：之後的版本，瀏覽器每次打開頁面都會問伺服器（backend/main.py 的 _SPAStaticFiles）。不會再有人從 v0.1.0
 * 直接升級時，這個檔案就可以刪。
 *
 * @param {string} search 網址的查詢字串（location.search）
 */
export async function refreshStoredPages(search) {
  if (!new URLSearchParams(search).has('v')) return;
  await Promise.allSettled(STORED_ADDRESSES.map((address) => fetch(address, { cache: 'reload' })));
}
