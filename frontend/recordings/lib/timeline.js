/**
 * 兩邊的步驟對齊成同一條時間軸：比對頁的播放與並排影片都照它走。
 *
 * 第 i 段是兩邊的第 i 步，長度取較慢的一邊；較快的一邊播完這一步就停在最後一格，等慢的一邊。
 * 一邊沒有錄到這一步（只有另一邊有這一步，或前一步失敗後沒有執行）時，那一邊在這一段顯示說明卡。
 */

/** 兩邊都沒有錄到的一步（例如兩邊都失敗在前面）也給說明卡這麼多秒，看得到它存在。 */
export const CARD_SECONDS = 2

/** 兩邊在畫面上的名稱。 */
export const SIDE_LABELS = /** @type {const} */ ({ before: '改前', after: '改後' })

/** 兩邊標籤的顏色：琥珀和藍色，色盲也分得出來。 */
export const SIDE_COLORS = /** @type {const} */ ({ before: '#b45309', after: '#1d4ed8' })

/**
 * @typedef {{ index: number, title: string, only: 'before' | 'after' | null,
 *   status: 'passed' | 'failed' | 'skipped' | 'notRun', start: number | null, end: number | null,
 *   error: string | null }} StepRecord 一邊的一步（recorder.js 記的）；start、end 是在這一邊影片裡的秒數
 * @typedef {{ kind: 'video', from: number, to: number }
 *   | { kind: 'card', reason: 'skipped' | 'notRun', text: string }} Clip 說明卡的 text 是卡上的字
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
