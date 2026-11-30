/**
 * 比對頁的播放：時間軸上的某一秒，一邊該顯示影片的哪一格，或說明卡。
 *
 * 比對頁打開的可能是本機的檔案（file://），瀏覽器不讓它載入別的模組，所以 lib/viewer.js 把這個檔案去掉
 * export 之後直接寫進頁面：這裡不能 import，也不能用到瀏覽器與 Node 以外的東西。
 */

/**
 * @param {import('../lib/timeline.js').Timeline} timeline
 * @param {number} t 時間軸上的秒數；超出範圍時當成頭或尾
 * @param {'before' | 'after'} side
 * @returns {{ segment: number, kind: 'video', time: number, frozen: boolean }
 *   | { segment: number, kind: 'card', text: string } | null} frozen 是這一邊已經播完這一步、停在最後一格；
 *   沒有任何一步時是 null
 */
export function sideStateAt(timeline, t, side) {
    const segments = timeline.segments
    if (!segments.length) return null
    let index = segments.findIndex((s) => t < s.start + s.duration)
    if (index < 0) index = segments.length - 1
    const segment = segments[index]
    const clip = segment[side]
    if (clip.kind === 'card') return { segment: index, kind: 'card', text: clip.text }
    const length = clip.to - clip.from
    const local = Math.min(Math.max(t - segment.start, 0), segment.duration)
    return { segment: index, kind: 'video', time: clip.from + Math.min(local, length), frozen: local >= length }
}

/**
 * 時間軸上第 index 段從第幾秒開始；index 超出範圍時是頭或尾。
 *
 * @param {import('../lib/timeline.js').Timeline} timeline
 * @param {number} index
 */
export function segmentStart(timeline, index) {
    const segment = timeline.segments[Math.min(Math.max(index, 0), timeline.segments.length - 1)]
    return segment ? segment.start : 0
}

/** 秒數寫成「分:秒」，例如 75.4 → "1:15"。 @param {number} seconds */
export function clock(seconds) {
    const whole = Math.max(0, Math.floor(seconds))
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}
