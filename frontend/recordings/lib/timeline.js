export const CARD_SECONDS = 2

export const SIDE_LABELS = /** @type {const} */ ({ before: '改前', after: '改後' })

export const SIDE_COLORS = /** @type {const} */ ({ before: '#b45309', after: '#1d4ed8' })

/**
 * @typedef {{ index: number, title: string, only: 'before' | 'after' | null,
 *   status: 'passed' | 'failed' | 'skipped' | 'notRun', start: number | null, end: number | null,
 *   error: string | null }} StepRecord
 * @typedef {{ kind: 'video', from: number, to: number }
 *   | { kind: 'card', reason: 'skipped' | 'notRun', text: string }} Clip
 * @typedef {{ index: number, title: string, start: number, duration: number, before: Clip, after: Clip }} Segment
 * @typedef {{ duration: number, segments: Segment[] }} Timeline
 */

/**
 * @param {StepRecord[]} before
 * @param {StepRecord[]} after
 * @returns {Timeline}
 */
export function buildTimeline(before, after) {
    if (before.length !== after.length) {
        throw new Error(`兩邊的步驟數不同（改前 ${before.length} 步、改後 ${after.length} 步）：`
            + '操作腳本要讓兩邊呼叫一樣多次 step()，只有一邊有的步驟用 { only } 標出來')
    }
    let start = 0
    const segments = before.map((b, i) => {
        const a = after[i]
        if (b.title !== a.title) {
            throw new Error(`第 ${i + 1} 步兩邊的標題不同（改前「${b.title}」、改後「${a.title}」）：兩邊要照同樣的順序呼叫 step()`)
        }
        const clips = { before: clipOf(b, 'before'), after: clipOf(a, 'after') }
        const duration = Math.max(clipSeconds(clips.before), clipSeconds(clips.after)) || CARD_SECONDS
        const segment = { index: i, title: b.title, start, duration, ...clips }
        start += duration
        return segment
    })
    return { duration: start, segments }
}

/** @param {StepRecord} step @param {'before' | 'after'} side @returns {Clip} */
function clipOf(step, side) {
    if (step.start !== null && step.end !== null) return { kind: 'video', from: step.start, to: step.end }
    return step.status === 'skipped'
        ? { kind: 'card', reason: 'skipped', text: `${SIDE_LABELS[side]}沒有這一步` }
        : { kind: 'card', reason: 'notRun', text: '前一步失敗，這一步沒有執行' }
}

/** @param {Clip} clip */
function clipSeconds(clip) {
    return clip.kind === 'video' ? clip.to - clip.from : 0
}
