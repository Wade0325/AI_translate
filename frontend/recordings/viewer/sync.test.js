import { describe, expect, it } from 'vitest'
import { buildTimeline } from '../lib/timeline.js'
import { clock, segmentStart, sideStateAt } from './sync.js'

const step = (index, title, start, end, status = 'passed') => ({ index, title, only: null, status, start, end, error: null })

// 第 1 步：改前 2 秒、改後 3 秒；第 2 步：改前沒有（只有改後）、改後 2 秒
const timeline = buildTimeline(
    [step(0, '打開', 0.5, 2.5), { ...step(1, '新功能', null, null, 'skipped'), only: 'after' }],
    [step(0, '打開', 0.4, 3.4), { ...step(1, '新功能', 3.4, 5.4), only: 'after' }],
)

describe('sideStateAt：時間軸上的某一秒，一邊該顯示影片的哪一格或說明卡', () => {
    it('這一步還沒播完的一邊照自己的影片往下播', () => {
        expect(sideStateAt(timeline, 1, 'before')).toEqual({ segment: 0, kind: 'video', time: 1.5, frozen: false })
        expect(sideStateAt(timeline, 1, 'after')).toEqual({ segment: 0, kind: 'video', time: 1.4, frozen: false })
    })

    it('較快的一邊播完這一步就停在最後一格，等較慢的一邊', () => {
        expect(sideStateAt(timeline, 2.5, 'before')).toEqual({ segment: 0, kind: 'video', time: 2.5, frozen: true })
        expect(sideStateAt(timeline, 2.5, 'after')).toMatchObject({ time: 2.9, frozen: false })
    })

    it('沒錄到這一步的一邊顯示說明卡', () => {
        expect(sideStateAt(timeline, 4, 'before')).toEqual({ segment: 1, kind: 'card', text: '改前沒有這一步' })
        expect(sideStateAt(timeline, 4, 'after')).toMatchObject({ segment: 1, kind: 'video', time: 4.4 })
    })

    it('超出時間軸時當成頭或尾', () => {
        expect(sideStateAt(timeline, -1, 'after')).toMatchObject({ segment: 0, time: 0.4 })
        expect(sideStateAt(timeline, 99, 'after')).toEqual({ segment: 1, kind: 'video', time: 5.4, frozen: true })
    })

    it('沒有任何一步時沒有東西可以顯示', () => {
        expect(sideStateAt({ duration: 0, segments: [] }, 0, 'before')).toBeNull()
    })
})

describe('segmentStart 與 clock', () => {
    it('第幾段從第幾秒開始，超出範圍時是頭或尾', () => {
        expect(segmentStart(timeline, 1)).toBe(3)
        expect(segmentStart(timeline, 5)).toBe(3)
        expect(segmentStart(timeline, -1)).toBe(0)
        expect(segmentStart({ duration: 0, segments: [] }, 0)).toBe(0)
    })

    it('秒數寫成分:秒', () => {
        expect(clock(0)).toBe('0:00')
        expect(clock(75.9)).toBe('1:15')
    })
})
