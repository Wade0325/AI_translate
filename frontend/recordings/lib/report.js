import path from 'node:path'

/**
 * @typedef {import('./timeline.js').StepRecord} StepRecord
 * @typedef {{ changed: number, total: number, ratio: number }} Diff
 * @typedef {'same' | 'changed' | 'onlyAfter' | 'onlyBefore' | 'failed' | 'notRun'} Verdict
 */

export const VERDICT_COLORS = /** @type {const} */ ({
    same: '#6b7280', changed: '#c2410c', onlyAfter: '#1d4ed8', onlyBefore: '#1d4ed8', failed: '#b91c1c', notRun: '#6b7280',
})

/**
 * @param {string} file
 * @param {string} repoRoot
 * @param {path.PlatformPath} [platform]
 */
export function shownFile(file, repoRoot, platform = path) {
    const relative = platform.relative(repoRoot, file)
    // 兩個路徑在不同的磁碟時，Windows 的 path.relative 直接回完整路徑
    const outside = relative.startsWith('..') || platform.isAbsolute(relative)
    return outside ? platform.basename(file) : relative.split(platform.sep).join('/')
}

/**
 * @param {StepRecord} before
 * @param {StepRecord} after
 * @param {Diff | null} diff
 * @returns {Verdict}
 */
export function verdictOf(before, after, diff) {
    if (before.status === 'failed' || after.status === 'failed') return 'failed'
    if (before.status === 'notRun' || after.status === 'notRun') return 'notRun'
    if (before.status === 'skipped') return 'onlyAfter'
    if (after.status === 'skipped') return 'onlyBefore'
    if (!diff) throw new Error('兩邊都做完這一步，卻沒有截圖的比對結果')
    return diff.changed === 0 ? 'same' : 'changed'
}

/** @param {StepRecord} step */
export function sideText(step) {
    switch (step.status) {
        case 'passed': return `${(step.end - step.start).toFixed(1)} 秒`
        case 'failed': return '失敗'
        case 'skipped': return '沒有這一步'
        default: return '沒有執行'
    }
}

/**
 * @param {Verdict} verdict
 * @param {StepRecord} before
 * @param {StepRecord} after
 * @param {Diff | null} diff
 */
export function verdictText(verdict, before, after, diff) {
    switch (verdict) {
        case 'same': return '相同'
        case 'changed': return `不同（${percent(diff.ratio)}）`
        case 'onlyAfter': return '只有改後'
        case 'onlyBefore': return '只有改前'
        case 'failed': {
            const failed = after.status === 'failed' ? ['改後', after] : ['改前', before]
            return `${failed[0]}失敗：${failed[1].error ?? '沒有錯誤訊息'}`
        }
        default: return '沒有執行（前一步失敗）'
    }
}

/** @param {number} ratio */
export function percent(ratio) {
    if (ratio > 0 && ratio < 0.0001) return '不到 0.01%'
    return `${(ratio * 100).toFixed(2)}%`
}

const COUNTED = /** @type {const} */ ([
    ['changed', '不同'],
    ['onlyAfter', '只有改後'],
    ['onlyBefore', '只有改前'],
    ['failed', '失敗'],
    ['notRun', '沒有執行'],
])

/**
 * @param {Verdict[]} verdicts
 * @returns {{ allSame: boolean, text: string }}
 */
export function conclusion(verdicts) {
    if (!verdicts.length) return { allSame: false, text: '操作腳本沒有任何一步' }
    if (verdicts.every((v) => v === 'same')) return { allSame: true, text: `${verdicts.length} 步的畫面都相同` }
    const parts = COUNTED
        .map(([key, label]) => [verdicts.filter((v) => v === key).length, label])
        .filter(([count]) => count > 0)
        .map(([count, label]) => `${count} 步${label}`)
    return { allSame: false, text: `${verdicts.length} 步裡 ${parts.join('、')}` }
}

/**
 * @param {{ flow: { name: string, title: string }, before: { description: string },
 *   after: { description: string }, steps: Array<{ index: number, title: string, before: StepRecord,
 *   after: StepRecord, verdict: Verdict, diff: Diff | null }>, conclusion: { text: string } }} report
 */
export function markdownSummary(report) {
    const rows = report.steps.map((s) => '| ' + [
        `${s.index + 1}. ${s.title}`,
        sideText(s.before),
        sideText(s.after),
        verdictText(s.verdict, s.before, s.after, s.diff),
    ].map(cell).join(' | ') + ' |')
    return [
        `**錄影比對：${cell(report.flow.title)}**（操作腳本 \`${report.flow.name}\`）`,
        '',
        `改前：${report.before.description}；改後：${report.after.description}`,
        '',
        '| 步驟 | 改前 | 改後 | 畫面 |',
        '| --- | --- | --- | --- |',
        ...rows,
        '',
        `結果：${report.conclusion.text}。`,
        '',
    ].join('\n')
}

/** @param {string} text */
function cell(text) {
    return String(text).replace(/\s*\n\s*/g, ' ').replace(/\|/g, '\\|')
}
