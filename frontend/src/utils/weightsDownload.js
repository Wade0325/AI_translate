export function formatWeightsSize(bytes) {
  if (bytes < 1e9) return `${Math.round(bytes / 1e6)} MB`;
  return `${(bytes / 1e9).toFixed(1)} GB`;
}

export function downloadProgress({ downloaded_bytes: done, total_bytes: total }) {
  if (!total) return { percent: 0, text: '正在向 Hugging Face 確認要下載的檔案…' };
  const downloaded = done ?? 0;
  return {
    percent: Math.floor((downloaded / total) * 100),
    text: `已下載 ${formatWeightsSize(downloaded)} / ${formatWeightsSize(total)}`,
  };
}
