import { Buffer } from 'node:buffer'

/**
 * 每一步結束時的截圖逐像素比對：哪些像素不同、不同的地方圈成幾個框，以及一張標出差異的圖。
 *
 * compareImages 與 renderDiff 是純函式，在 Node（vitest）與瀏覽器裡都會跑：瀏覽器裡用的是它們的原始碼
 * （Function.prototype.toString），所以函式裡不能用到函式外的任何東西，連這個檔案裡的常數也不行。
 */

/**
 * 比較兩張一樣大的 RGBA 影像。
 *
 * 任一色版（含透明度）差超過 threshold 的像素算不同。不同的像素照所在的 cell×cell 格子分群：相鄰（含斜角）
 * 的格子算同一處，每一處給一個剛好框住那些像素的框。
 *
 * @param {ArrayLike<number>} a 改前的 RGBA，長度 width*height*4
 * @param {ArrayLike<number>} b 改後的 RGBA
 * @param {number} width
 * @param {number} height
 * @param {{ threshold?: number, cell?: number }} [options]
 * @returns {{ changed: number, total: number, boxes: Array<{ x: number, y: number, width: number, height: number }>,
 *   mask: Uint8Array }} mask 的每個元素是一個像素，不同的是 1
 */
export function compareImages(a, b, width, height, options) {
    const threshold = options && options.threshold !== undefined ? options.threshold : 24
    const cell = options && options.cell ? options.cell : 16
    const total = width * height
    const mask = new Uint8Array(total)
    const cols = Math.ceil(width / cell)
    const rows = Math.ceil(height / cell)
    const cells = new Int32Array(cols * rows) // 0：沒有不同；-1：有不同、還沒分群；>0：第幾處
    let changed = 0
    for (let i = 0; i < total; i++) {
        const o = i * 4
        if (Math.abs(a[o] - b[o]) > threshold || Math.abs(a[o + 1] - b[o + 1]) > threshold
            || Math.abs(a[o + 2] - b[o + 2]) > threshold || Math.abs(a[o + 3] - b[o + 3]) > threshold) {
            mask[i] = 1
            changed++
            const x = i % width
            const y = (i - x) / width
            cells[Math.floor(y / cell) * cols + Math.floor(x / cell)] = -1
        }
    }
    // 相鄰的格子分成同一處（深度優先）
    let regions = 0
    for (let start = 0; start < cells.length; start++) {
        if (cells[start] !== -1) continue
        regions++
        cells[start] = regions
        const stack = [start]
        while (stack.length) {
            const k = stack.pop()
            const cx = k % cols
            const cy = (k - cx) / cols
            for (let dy = -1; dy <= 1; dy++) {
                for (let dx = -1; dx <= 1; dx++) {
                    const nx = cx + dx
                    const ny = cy + dy
                    if (nx < 0 || ny < 0 || nx >= cols || ny >= rows) continue
                    const n = ny * cols + nx
                    if (cells[n] === -1) {
                        cells[n] = regions
                        stack.push(n)
                    }
                }
            }
        }
    }
    // 每一處剛好框住它的像素
    const bounds = []
    for (let r = 0; r < regions; r++) bounds.push([Infinity, Infinity, -1, -1])
    for (let i = 0; i < total; i++) {
        if (!mask[i]) continue
        const x = i % width
        const y = (i - x) / width
        const box = bounds[cells[Math.floor(y / cell) * cols + Math.floor(x / cell)] - 1]
        if (x < box[0]) box[0] = x
        if (y < box[1]) box[1] = y
        if (x > box[2]) box[2] = x
        if (y > box[3]) box[3] = y
    }
    const boxes = bounds.map(([x0, y0, x1, y1]) => ({ x: x0, y: y0, width: x1 - x0 + 1, height: y1 - y0 + 1 }))
    return { changed, total, boxes, mask }
}

/**
 * 標出差異的圖：改後的畫面淡成淺灰當底，不同的像素塗成紅色。
 *
 * @param {ArrayLike<number>} b 改後的 RGBA
 * @param {Uint8Array} mask compareImages 的 mask
 * @returns {Uint8ClampedArray} RGBA，和 b 一樣大
 */
export function renderDiff(b, mask) {
    const out = new Uint8ClampedArray(mask.length * 4)
    for (let i = 0; i < mask.length; i++) {
        const o = i * 4
        if (mask[i]) {
            out[o] = 230
            out[o + 1] = 0
            out[o + 2] = 60
        } else {
            // 亮度壓到 80%～100% 之間：看得出版面，又不會和紅色搶
            const gray = 204 + Math.round((0.299 * b[o] + 0.587 * b[o + 1] + 0.114 * b[o + 2]) * 0.2)
            out[o] = gray
            out[o + 1] = gray
            out[o + 2] = gray
        }
        out[o + 3] = 255
    }
    return out
}

/**
 * 在瀏覽器裡比對兩張 PNG（Node 沒有內建的 PNG 解碼，借用頁面的 canvas）。
 *
 * @param {import('@playwright/test').Page} page 空白的頁面；這裡會蓋掉它的內容
 * @param {Buffer} beforePng
 * @param {Buffer} afterPng
 * @returns {Promise<{ changed: number, total: number, ratio: number,
 *   boxes: Array<{ x: number, y: number, width: number, height: number }>, diffPng: Buffer }>}
 */
export async function diffScreenshots(page, beforePng, afterPng) {
    await page.setContent('<!doctype html><title>比對截圖</title>')
    await page.addScriptTag({ content: `window.compareImages = ${compareImages}\nwindow.renderDiff = ${renderDiff}` })
    const result = await page.evaluate(async ({ before, after }) => {
        const pixels = async (base64) => {
            const image = new Image()
            image.src = `data:image/png;base64,${base64}`
            await image.decode()
            const canvas = document.createElement('canvas')
            canvas.width = image.naturalWidth
            canvas.height = image.naturalHeight
            const context = canvas.getContext('2d', { willReadFrequently: true })
            context.drawImage(image, 0, 0)
            return context.getImageData(0, 0, canvas.width, canvas.height)
        }
        const [a, b] = await Promise.all([pixels(before), pixels(after)])
        if (a.width !== b.width || a.height !== b.height) {
            throw new Error(`截圖大小不同：改前 ${a.width}×${a.height}、改後 ${b.width}×${b.height}`)
        }
        const { changed, total, boxes, mask } = window.compareImages(a.data, b.data, b.width, b.height)
        const canvas = document.createElement('canvas')
        canvas.width = b.width
        canvas.height = b.height
        canvas.getContext('2d').putImageData(new ImageData(window.renderDiff(b.data, mask), b.width, b.height), 0, 0)
        return { changed, total, boxes, diff: canvas.toDataURL('image/png').split(',')[1] }
    }, { before: beforePng.toString('base64'), after: afterPng.toString('base64') })
    return {
        changed: result.changed,
        total: result.total,
        ratio: result.changed / result.total,
        boxes: result.boxes,
        diffPng: Buffer.from(result.diff, 'base64'),
    }
}
