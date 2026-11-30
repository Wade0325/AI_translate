import fs from 'node:fs'
import path from 'node:path'
import { escapeHtml } from './html.js'

const VIEWER_DIR = path.join(import.meta.dirname, '..', 'viewer')

/**
 * 比對頁：viewer/template.html 填上比對結果與 viewer/ 的程式，寫成一個不靠別的檔案（影片、截圖除外）的 HTML。
 *
 * 比對頁可能從 file:// 打開，瀏覽器不讓它載入別的檔案裡的模組，所以程式直接寫進頁面：sync.js 與 player.js
 * 去掉 import 與 export 之後接在一起。
 *
 * @param {object} report report.json 的內容
 * @returns {string}
 */
export function renderViewer(report) {
    const template = fs.readFileSync(path.join(VIEWER_DIR, 'template.html'), 'utf8')
    const script = ['sync.js', 'player.js']
        .map((file) => inlineModule(fs.readFileSync(path.join(VIEWER_DIR, file), 'utf8'), file))
        .join('\n')
    // 用函式取代：字串的取代會把資料裡的 $&、$' 之類當成特殊符號
    return template
        .replace('{{TITLE}}', () => escapeHtml(`${report.flow.title}（錄影比對）`))
        .replace('/*{{DATA}}*/', () => jsonForScript(report))
        .replace('/*{{SCRIPT}}*/', () => script)
}

/**
 * 模組的原始碼改成可以直接放進 <script> 的程式：拿掉 import 那幾行與宣告前面的 export。
 * 只認得這幾個檔案用到的寫法，其他的 export（例如 export default、export { … }）直接拒絕，免得默默壞掉。
 *
 * @param {string} source
 * @param {string} name 錯誤訊息用的檔名
 */
export function inlineModule(source, name) {
    const body = source
        .replace(/^import\s[^\n]*\bfrom\s+['"][^'"]+['"];?[ \t]*$/gm, '')
        .replace(/^export\s+(?=(?:async\s+)?function\b|const\b|let\b|class\b)/gm, '')
    const leftover = body.match(/^\s*(?:import|export)\b.*$/m)
    if (leftover) throw new Error(`${name} 有比對頁放不進去的 import／export：${leftover[0].trim()}`)
    return body
}

/**
 * 放進 <script type="application/json"> 的 JSON：<、>、& 換成跳脫字元，資料裡的 </script> 才不會提早結束這段。
 * 頁面用 JSON.parse 讀回來，跳脫字元還原成原本的字。
 *
 * @param {unknown} value
 */
export function jsonForScript(value) {
    return JSON.stringify(value)
        .replace(/</g, '\\u003c')
        .replace(/>/g, '\\u003e')
        .replace(/&/g, '\\u0026')
}
