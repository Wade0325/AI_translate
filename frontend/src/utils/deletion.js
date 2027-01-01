/** @param {import('../services/api').Deletion} deletion */
export function deletionNote({ retained_audio, transcripts, corrected_segments, minutes, minutes_items }) {
  const things = [
    retained_audio > 0 && `${retained_audio} 個錄音`,
    transcripts > 0 && `${transcripts} 份逐字稿`,
    corrected_segments > 0 && `${corrected_segments} 句校正`,
    minutes && '會議紀錄',
    minutes_items > 0 && `會議紀錄裡只根據它的 ${minutes_items} 項`,
  ].filter(Boolean);
  return things.length > 0 ? `會刪掉 ${things.join('、')}，無法復原。` : '無法復原。';
}
