import { describe, expect, it } from 'vitest'
import { compareImages, renderDiff } from './imagediff.js'

/** width×height 的單色 RGBA 影像。 */
function image(width, height, rgba = [20, 20, 30, 255]) {
    const data = new Uint8ClampedArray(width * height * 4)
    for (let i = 0; i < width * height; i++) data.set(rgba, i * 4)
    return data
}

/** 把 (x, y) 起、w×h 的方塊塗成 rgba。 */
function paint(data, width, x, y, w, h, rgba = [250, 250, 250, 255]) {
    for (let row = y; row < y + h; row++) {
        for (let col = x; col < x + w; col++) data.set(rgba, (row * width + col) * 4)
    }
    return data
}

describe('compareImages：每一步結束時的截圖逐像素比對', () => {
    it('一模一樣時沒有不同的像素，也沒有框', () => {
        const result = compareImages(image(64, 40), image(64, 40), 64, 40)

        expect(result).toMatchObject({ changed: 0, total: 64 * 40, boxes: [] })
    })

    it('不同的地方圈成剛好框住它的框', () => {
        const after = paint(image(64, 40), 64, 10, 5, 6, 3)

        const result = compareImages(image(64, 40), after, 64, 40)

        expect(result.changed).toBe(18)
        expect(result.boxes).toEqual([{ x: 10, y: 5, width: 6, height: 3 }])
        expect(result.mask[5 * 64 + 10]).toBe(1)
        expect(result.mask[0]).toBe(0)
    })

    it('離得遠的兩處分成兩個框，靠在一起的（相鄰的格子）算同一處', () => {
        const after = image(200, 100)
        paint(after, 200, 2, 2, 3, 3) // 左上
        paint(after, 200, 150, 80, 4, 4) // 右下，離左上很遠
        paint(after, 200, 20, 2, 2, 2) // 和左上那處在相鄰的格子（每格 16 像素）

        const result = compareImages(image(200, 100), after, 200, 100)

        expect(result.boxes).toEqual([
            { x: 2, y: 2, width: 20, height: 3 },
            { x: 150, y: 80, width: 4, height: 4 },
        ])
    })

    it('差不到門檻的（反鋸齒、壓縮的雜訊）不算不同；透明度也比', () => {
        const nearly = image(8, 8, [30, 30, 40, 255])
        const transparent = image(8, 8, [20, 20, 30, 0])

        expect(compareImages(image(8, 8), nearly, 8, 8).changed).toBe(0)
        expect(compareImages(image(8, 8), nearly, 8, 8, { threshold: 5 }).changed).toBe(64)
        expect(compareImages(image(8, 8), transparent, 8, 8).changed).toBe(64)
    })

    it('在瀏覽器裡用的是函式的原始碼：只靠原始碼重建也照樣能比（函式裡沒有用到外面的東西）', () => {
        const rebuilt = new Function(`return (${compareImages})`)()
        const after = paint(image(32, 32), 32, 4, 4, 2, 2)

        expect(rebuilt(image(32, 32), after, 32, 32).boxes).toEqual([{ x: 4, y: 4, width: 2, height: 2 }])
        expect(new Function(`return (${renderDiff})`)()(after, new Uint8Array(32 * 32)).length).toBe(32 * 32 * 4)
    })
})

describe('renderDiff：標出差異的圖', () => {
    it('不同的像素塗紅，其他的淡成淺灰當底', () => {
        const after = paint(image(4, 1, [0, 0, 0, 255]), 4, 3, 0, 1, 1)
        const mask = new Uint8Array([1, 0, 0, 0])

        const out = renderDiff(after, mask)

        expect([...out.slice(0, 4)]).toEqual([230, 0, 60, 255])
        // 黑色的底淡成 204 的灰；白色的地方最亮（255）
        expect([...out.slice(4, 8)]).toEqual([204, 204, 204, 255])
        expect([...out.slice(12, 16)]).toEqual([254, 254, 254, 255])
    })
})
