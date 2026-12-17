/**
 * 共用格式化工具：時間、檔案大小等顯示用 helper。
 */

/** 把秒數轉成「剛剛 / N 分鐘前 / N 小時前 / N 天前」。 */
export function formatElapsed(seconds) {
  if (!seconds || seconds < 0) return '';
  const m = Math.floor(seconds / 60);
  if (m < 1) return '剛剛';
  if (m < 60) return `${m} 分鐘前`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} 小時前`;
  return `${Math.floor(h / 24)} 天前`;
}

/** 秒數 → 「H:MM:SS」或「M:SS」。 */
export function formatDuration(seconds) {
  if (!seconds) return '0:00';
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const ss = String(Math.floor(seconds % 60)).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

/**
 * 原音檔上的時間 → 「MM:SS」，一小時以上是「H:MM:SS」；秒以下捨去。和後端寫在訊息裡的時間同一種寫法
 * （backend/app/transcription/chunked_transcription.py 的 _clock）。
 */
export function formatClock(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(total / 3600);
  const mm = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
  const ss = String(total % 60).padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** 位元組 → 「12.3 MB」或「1.5 GB」（小數一位）；不是 0 的至少顯示 0.1 MB。 */
export function formatFileSize(bytes) {
  if (bytes <= 0) return '0 MB';
  const mb = bytes / (1024 * 1024);
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
  return `${Math.max(mb, 0.1).toFixed(1)} MB`;
}

/**
 * ISO/timestamp → zh-TW 的「MM/DD 上午/下午hh:mm」（12 小時制），例如 01/05 上午12:30、
 * 10/20 下午01:05；解析失敗時原樣回傳。
 */
export function formatDateTime(dateStr) {
  if (!dateStr) return '';
  const d = new Date(dateStr);
  // Invalid Date 不會 throw（toLocaleString 會直接回傳 "Invalid Date" 字串），需明確檢查
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleString('zh-TW', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/**
 * Date → 本地日期字串 YYYY-MM-DD。
 * 後端 /history/usage 的 daily[].date 是伺服器本地日期（後端以 datetime.now() 寫入本地時間），
 * 前後端同機部署，所以用瀏覽器本地日期即可對齊；勿改用 toISOString()（那是 UTC）。
 * 無效的日期（Invalid Date）回傳 null。
 */
export function localDateKey(date) {
  if (Number.isNaN(date.getTime())) return null;
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

/**
 * 圖表 Y 軸 token 刻度：1.2M / 12k / 3.5k / 400。
 * 先四捨五入到要顯示的位數，再決定單位：9,999 進位成 10.0k 就顯示成 10k，
 * 999,999 進位成 1000k 就顯示成 1.0M。
 */
export function formatTokensTick(v) {
  if (v < 1_000) return String(v);
  const thousands = Math.round(v / 100) / 10; // 四捨五入到小數一位
  if (thousands < 10) return `${thousands.toFixed(1)}k`;
  const wholeThousands = Math.round(v / 1_000);
  if (wholeThousands < 1_000) return `${wholeThousands}k`;
  const millions = Math.round(v / 100_000) / 10; // 四捨五入到小數一位
  return `${millions.toFixed(1)}M`;
}
