/** 建置產物：檔名帶內容的雜湊，內容變了檔名就變（和 backend/main.py 的 _SPAStaticFiles 認的是同一個資料夾）。 */
const BUILT_FILE = /\/assets\/[^"?]+/g;

/**
 * 伺服器現在給的頁面，和正在跑的這一頁是不是不同的版本（#379）：頁面用到的建置產物，有沒有這一頁沒載入過的。
 *
 * 不看版本號：從原始碼執行時一直是 dev。開發模式的頁面沒有建置產物，當成同一個版本，畫面由 Vite 自己更新。
 *
 * @param {string} served 伺服器現在給的頁面（HTML）
 * @param {string[]} running 正在跑的這一頁載入的檔案（網址）
 */
export function isAnotherVersion(served, running) {
  const files = served.match(BUILT_FILE) ?? [];
  return files.some((file) => !running.some((url) => url.endsWith(file)));
}
