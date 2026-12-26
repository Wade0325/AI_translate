export function retentionNote(retained) {
  if (!retained.enabled) return '保留音檔已關閉：轉錄結束後就刪掉上傳的音檔。';
  const kept = '轉錄結束後（不論成功、失敗或取消），音檔會留在下面的資料夾，日後校正時可以重聽。';
  if (retained.retention_days <= 0) return `${kept}不會自動刪除。`;
  return `${kept}留 ${retained.retention_days} 天：從上傳算起，校正或標過確認狀態的從最後一次算起，`
    + '關閉 app 時沒做完的從記成失敗時算起。超過的在下次開啟 app 時刪除。';
}

export function deletedMessage({ deleted, failed }) {
  const done = `已刪除 ${deleted} 個保留音檔`;
  return failed > 0 ? `${done}；${failed} 個正在使用中，沒刪掉，請稍後再試` : done;
}
