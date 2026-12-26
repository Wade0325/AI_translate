/**
 * 瀏覽器只在安全的網址（https、localhost、127.0.0.1）提供剪貼簿：用區網 IP 開 Docker 模式時沒有 navigator.clipboard
 *
 * @param {string} text
 * @param {Pick<Clipboard, 'writeText'> | undefined} [clipboard]
 * @returns {Promise<boolean>}
 */
export async function copyText(text, clipboard = globalThis.navigator?.clipboard) {
  if (!clipboard?.writeText) return false;
  try {
    await clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
