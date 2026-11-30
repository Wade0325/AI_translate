/**
 * 比對結果的文字：每一步的判定、整體的結論，以及貼進 PR 內文的步驟摘要（Markdown）。
 *
 * 判定照每一步結束時的截圖：兩邊都做完這一步、截圖沒有任何像素算不同（門檻見 imagediff.js）才算「相同」。
 * docs/agents/merging.md 照這個結論決定改到畫面的 PR 能不能直接合併（每一步都相同才行），判定的規則改了要一起看那裡。
 */

/**
 * @typedef {import('./timeline.js').StepRecord} StepRecord
 * @typedef {{ changed: number, total: number, ratio: number }} Diff
 * @typedef {'same' | 'changed' | 'onlyAfter' | 'onlyBefore' | 'failed' | 'notRun'} Verdict
 */

/** 判定的顏色（並排影片的步驟列用；比對頁另有自己的深色、淺色兩套）。 */
export const VERDICT_COLORS = /** @type {const} */ ({
    same: '#6b7280', changed: '#c2410c', onlyAfter: '#1d4ed8', onlyBefore: '#1d4ed8', failed: '#b91c1c', notRun: '#6b7280',
})

/**
 * 一步的判定。一邊失敗就是失敗（優先於其他），一邊沒有執行（前一步失敗）是沒有執行。
 *
 * @param {StepRecord} before
 * @param {StepRecord} after
 * @param {Diff | null} diff 兩邊都有截圖時的比對結果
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

/** 一邊這一步的狀況，例如「2.1 秒」「失敗」。 @param {StepRecord} step */
export function sideText(step) {
    switch (step.status) {
        case 'passed': return `${(step.end - step.start).toFixed(1)} 秒`
        case 'failed': return '失敗'
        case 'skipped': return '沒有這一步'
        default: return '沒有執行'
    }
}

/**
 * 「畫面」那一欄，例如「相同」「不同（3.25%）」「改後失敗：…」。
 *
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

/** 不同的像素占多少，例如 0.0325 → "3.25%"；很小但不是 0 時寫「不到 0.01%」。 @param {number} ratio */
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
 * 整體的結論：每一步都相同才是 allSame。
 *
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
 * 貼進 PR 內文「使用者看得到的變更」的步驟摘要。
 *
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

/** 放進 Markdown 表格的一格：換行改成空白，| 跳脫。 @param {string} text */
function cell(text) {
    return String(text).replace(/\s*\n\s*/g, ' ').replace(/\|/g, '\\|')
}
