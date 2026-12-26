/**
 * @param {Blob|string} content
 * @param {string} fileName
 * @param {string} [mimeType]
 */
export function downloadBlob(content, fileName, mimeType = 'text/plain;charset=utf-8') {
  const blob = content instanceof Blob ? content : new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function renameExtension(fileName, newExt) {
  const stem = fileName.split('.').slice(0, -1).join('.') || fileName;
  return `${stem}.${newExt}`;
}

/**
 * 比對不分大小寫：Windows 的檔案系統不分大小寫，A.srt 與 a.srt 解壓縮到同一個資料夾一樣會互相覆蓋。
 *
 * @param {string[]} fileNames
 * @param {string} newExt
 * @returns {string[]}
 */
export function uniqueFileNames(fileNames, newExt) {
  const renamed = fileNames.map((name) => renameExtension(name, newExt));
  const sources = new Map();
  renamed.forEach((name, i) => {
    const key = name.toLowerCase();
    if (!sources.has(key)) sources.set(key, new Set());
    sources.get(key).add(fileNames[i].toLowerCase());
  });

  const taken = new Set();
  return fileNames.map((fileName, i) => {
    const preferred = sources.get(renamed[i].toLowerCase()).size > 1 ? `${fileName}.${newExt}` : renamed[i];
    const stem = preferred.slice(0, -(newExt.length + 1));
    let name = preferred;
    for (let n = 2; taken.has(name.toLowerCase()); n += 1) {
      name = `${stem} (${n}).${newExt}`;
    }
    taken.add(name.toLowerCase());
    return name;
  });
}
