/**
 * 只看副檔名（瀏覽器給的 MIME 類型常是空的或對不上）
 *
 * @typedef {import('../services/api').UploadLimits} UploadLimits
 */

const ANY_AUDIO_OR_VIDEO = 'audio/*,video/*';

function extensionOf(name) {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(dot).toLowerCase() : '';
}

export function formatLabels(limits, kind) {
  return [...new Set(limits.formats.filter((f) => f.kind === kind).map((f) => f.label))].join('、');
}

export function sizeLabel(bytes) {
  const unit = bytes >= 1024 ** 3 ? 1024 ** 3 : 1024 ** 2;
  const tenths = Math.ceil((bytes * 10) / unit);
  const size = tenths % 10 === 0 ? String(tenths / 10) : (tenths / 10).toFixed(1);
  return `${size} ${unit === 1024 ** 3 ? 'GB' : 'MB'}`;
}

export function maxSizeLabel(limits) {
  return sizeLabel(limits.max_bytes);
}

/** @param {UploadLimits | null} limits */
export function acceptAttribute(limits) {
  return limits ? limits.formats.map((f) => f.extension).join(',') : ANY_AUDIO_OR_VIDEO;
}

export function rejectionOf(file, limits) {
  const extension = extensionOf(file.name);
  if (!limits.formats.some((f) => f.extension === extension)) {
    return `不支援這種格式：${file.name}（音檔可以用 ${formatLabels(limits, 'audio')}；`
      + `影片可以用 ${formatLabels(limits, 'video')}）`;
  }
  if (file.size <= 0) return `檔案是空的：${file.name}`;
  if (file.size > limits.max_bytes) {
    return `檔案太大：${file.name}（${sizeLabel(file.size)}，上限 ${maxSizeLabel(limits)}）`;
  }
  return null;
}

/**
 * @template {{ name: string, size: number }} F
 * @param {F[]} files
 * @param {UploadLimits | null} limits
 * @returns {{ accepted: F[], rejection: string | null }}
 */
export function checkFiles(files, limits) {
  if (!limits) return { accepted: files, rejection: null };
  const accepted = [];
  let rejection = null;
  for (const file of files) {
    const reason = rejectionOf(file, limits);
    if (reason) rejection = reason;
    else accepted.push(file);
  }
  return { accepted, rejection };
}
