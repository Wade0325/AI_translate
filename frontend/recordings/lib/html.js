/**
 * HTML 的文字跳脫：步驟標題、commit 的說明、錯誤訊息都是操作腳本與 git 給的字，放進 HTML 之前一律跳脫。
 *
 * @param {unknown} text
 */
export function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c])
}
