/**
 * 比對頁打開的可能是本機的檔案（file://），瀏覽器不讓它載入別的模組，所以 lib/viewer.js 把這個檔案去掉 export
 * 之後直接寫進頁面：這裡不能 import。
 */

/**
 * @param {import('../lib/timeline.js').Timeline} timeline
 * @param {number} t
 * @param {'before' | 'after'} side
 * @returns {{ segment: number, kind: 'video', time: number, frozen: boolean }
 *   | { segment: number, kind: 'card', text: string } | null}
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
 * @param {import('../lib/timeline.js').Timeline} timeline
 * @param {number} index
 */
export function segmentStart(timeline, index) {
    const segment = timeline.segments[Math.min(Math.max(index, 0), timeline.segments.length - 1)]
    return segment ? segment.start : 0
}

/** @param {number} seconds */
export function clock(seconds) {
    const whole = Math.max(0, Math.floor(seconds))
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}
