import { describe, expect, it } from 'vitest'
import { CARD_SECONDS, buildTimeline } from './timeline.js'

/** 一邊的一步：start、end 是在這一邊影片裡的秒數。 */
const passed = (index, title, start, end) => ({ index, title, only: null, status: 'passed', start, end, error: null })
const skipped = (index, title, only) => ({ index, title, only, status: 'skipped', start: null, end: null, error: null })
const notRun = (index, title) => ({ index, title, only: null, status: 'notRun', start: null, end: null, error: null })
const failed = (index, title, start, end) => ({ ...passed(index, title, start, end), status: 'failed', error: 'Timeout' })

describe('buildTimeline：兩邊的步驟照順序對齊，每一段的長度取較慢的一邊', () => {
    it('改後較慢的一步，改前播完就停在最後一格等它', () => {
        const timeline = buildTimeline(
            [passed(0, '打開轉錄頁', 0.2, 2.2), passed(1, '開始轉錄', 2.2, 5.2)],
            [passed(0, '打開轉錄頁', 0.3, 2.8), passed(1, '開始轉錄', 2.8, 4.8)],
        )

        expect(timeline.segments.map((s) => [s.title, s.start, s.duration])).toEqual([
            ['打開轉錄頁', 0, 2.5],
            ['開始轉錄', 2.5, 3],
        ])
        expect(timeline.duration).toBeCloseTo(5.5)
        // 每一邊剪出的仍是它自己影片裡的那一段
        expect(timeline.segments[1].before).toEqual({ kind: 'video', from: 2.2, to: 5.2 })
        expect(timeline.segments[1].after).toEqual({ kind: 'video', from: 2.8, to: 4.8 })
    })

    it('只有改後才有的一步：改前那一段放「改前沒有這一步」的說明卡', () => {
        const timeline = buildTimeline(
            [passed(0, '打開校正頁', 0, 2), skipped(1, '只看說話者不確定的', 'after'), passed(2, '回到全部', 2, 4)],
            [passed(0, '打開校正頁', 0, 2), passed(1, '只看說話者不確定的', 2, 4.5), passed(2, '回到全部', 4.5, 6.5)],
        )

        expect(timeline.segments[1].before).toEqual({ kind: 'card', reason: 'skipped', text: '改前沒有這一步' })
        expect(timeline.segments[1].duration).toBe(2.5)
        // 下一步兩邊都接著自己的影片，改前從它跳過那一步之後的地方接著播
        expect(timeline.segments[2]).toMatchObject({ start: 4.5, before: { from: 2, to: 4 }, after: { from: 4.5, to: 6.5 } })
    })

    it('只有改前才有的一步（改後拿掉的功能）：改後那一段放「改後沒有這一步」', () => {
        const timeline = buildTimeline([passed(0, '打開舊選單', 0, 2)], [skipped(0, '打開舊選單', 'before')])

        expect(timeline.segments[0].after).toEqual({ kind: 'card', reason: 'skipped', text: '改後沒有這一步' })
        expect(timeline.segments[0].duration).toBe(2)
    })

    it('一邊失敗：失敗的那一步照樣播它錄到的，之後沒有執行的步驟放說明卡', () => {
        const timeline = buildTimeline(
            [passed(0, '上傳', 0, 2), failed(1, '開始轉錄', 2, 17), notRun(2, '打開結果頁')],
            [passed(0, '上傳', 0, 2), passed(1, '開始轉錄', 2, 5), passed(2, '打開結果頁', 5, 7)],
        )

        expect(timeline.segments[1].before).toEqual({ kind: 'video', from: 2, to: 17 })
        expect(timeline.segments[1].duration).toBe(15)
        expect(timeline.segments[2].before).toEqual({ kind: 'card', reason: 'notRun', text: '前一步失敗，這一步沒有執行' })
    })

    it('兩邊都沒錄到的一步也給說明卡固定的秒數，看得到它存在', () => {
        const timeline = buildTimeline([notRun(0, '打開結果頁')], [notRun(0, '打開結果頁')])

        expect(timeline.segments[0].duration).toBe(CARD_SECONDS)
    })

    it('兩邊的步驟數或標題對不起來時說清楚是哪裡，不硬湊', () => {
        expect(() => buildTimeline([passed(0, 'A', 0, 1)], [])).toThrow('兩邊的步驟數不同（改前 1 步、改後 0 步）')
        expect(() => buildTimeline([passed(0, 'A', 0, 1)], [passed(0, 'B', 0, 1)]))
            .toThrow('第 1 步兩邊的標題不同（改前「A」、改後「B」）')
    })
})
