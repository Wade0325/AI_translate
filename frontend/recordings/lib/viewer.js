import fs from 'node:fs'
import path from 'node:path'
import { escapeHtml } from './html.js'

const VIEWER_DIR = path.join(import.meta.dirname, '..', 'viewer')

/**
 * 比對頁可能從 file:// 打開，瀏覽器不讓它載入別的檔案裡的模組，所以程式直接寫進頁面。
 *
 * @param {object} report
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
 * @param {string} source
 * @param {string} name
 */
export function inlineModule(source, name) {
    const body = source
        .replace(/^import\s[^\n]*\bfrom\s+['"][^'"]+['"];?[ \t]*$/gm, '')
        .replace(/^export\s+(?=(?:async\s+)?function\b|const\b|let\b|class\b)/gm, '')
    const leftover = body.match(/^\s*(?:import|export)\b.*$/m)
    if (leftover) throw new Error(`${name} 有比對頁放不進去的 import／export：${leftover[0].trim()}`)
    return body
}

/** @param {unknown} value */
export function jsonForScript(value) {
    return JSON.stringify(value)
        .replace(/</g, '\\u003c')
        .replace(/>/g, '\\u003e')
        .replace(/&/g, '\\u0026')
}
