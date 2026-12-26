import { spawn, spawnSync } from 'node:child_process'
import { escapeHtml } from './html.js'

/** 兩邊的錄影各轉一份 H.264 的 MP4（iPhone 的 Safari 也播得了） */

const H264 = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26', '-pix_fmt', 'yuv420p',
    '-g', '25', '-movflags', '+faststart', '-an']

/** 像素，要是偶數 */
export const HEADER_HEIGHT = 56
export const FOOTER_HEIGHT = 64

/** @returns {{ ok: true } | { ok: false, reason: string }} */
export function checkFfmpeg() {
    const found = spawnSync('ffmpeg', ['-hide_banner', '-encoders'], { encoding: 'utf8' })
    if (found.error || found.status !== 0) return { ok: false, reason: '找不到 ffmpeg' }
    if (!/\blibx264\b/.test(found.stdout)) return { ok: false, reason: 'ffmpeg 沒有 H.264 的編碼器（libx264）' }
    return { ok: true }
}

/** @param {string} input @param {string} output */
export function transcodeArgs(input, output) {
    return ['-hide_banner', '-loglevel', 'error', '-y', '-i', input, ...H264, output]
}

/**
 * @param {{ timeline: import('./timeline.js').Timeline, videos: { before: string, after: string },
 *   cardImage: (index: number, side: 'before' | 'after') => string, header: string,
 *   footerImage: (index: number) => string, output: string, size: { width: number, height: number },
 *   fps?: number }} options
 * @returns {string[]}
 */
export function compositeArgs({ timeline, videos, cardImage, header, footerImage, output, size, fps = 25 }) {
    if (!timeline.segments.length) throw new Error('時間軸是空的，沒有東西可以合成')
    const inputs = ['-i', videos.before, '-i', videos.after]
    const chains = []
    // 每一段的格率、像素格式一樣，才接得起來、疊得起來
    const normalize = (width, height) => `fps=${fps},scale=${width}:${height},setsar=1,format=yuv420p`
    let next = 2
    const still = (image, duration, width, height, label) => {
        inputs.push('-loop', '1', '-framerate', String(fps), '-t', seconds(duration), '-i', image)
        chains.push(`[${next}:v]${normalize(width, height)},trim=duration=${seconds(duration)},setpts=PTS-STARTPTS[${label}]`)
        next++
    }
    for (const segment of timeline.segments) {
        for (const [side, stream] of /** @type {const} */ ([['before', 0], ['after', 1]])) {
            const clip = segment[side]
            const label = `${side}${segment.index}`
            if (clip.kind === 'video') {
                const hold = segment.duration - (clip.to - clip.from)
                chains.push(`[${stream}:v]trim=start=${seconds(clip.from)}:end=${seconds(clip.to)},setpts=PTS-STARTPTS,`
                    + `${normalize(size.width, size.height)},tpad=stop_mode=clone:stop_duration=${seconds(hold)}[${label}]`)
            } else {
                still(cardImage(segment.index, side), segment.duration, size.width, size.height, label)
            }
        }
        chains.push(`[before${segment.index}][after${segment.index}]hstack=inputs=2[step${segment.index}]`)
        still(footerImage(segment.index), segment.duration, size.width * 2, FOOTER_HEIGHT, `footer${segment.index}`)
    }
    const all = (prefix) => timeline.segments.map((s) => `[${prefix}${s.index}]`).join('')
    const n = timeline.segments.length
    chains.push(`${all('step')}concat=n=${n}:v=1:a=0[body]`)
    chains.push(`${all('footer')}concat=n=${n}:v=1:a=0[footer]`)
    still(header, timeline.duration, size.width * 2, HEADER_HEIGHT, 'header')
    chains.push('[header][body][footer]vstack=inputs=3[out]')
    return ['-hide_banner', '-loglevel', 'error', '-y', ...inputs,
        '-filter_complex', chains.join(';'), '-map', '[out]', ...H264, output]
}

/** @param {number} value */
function seconds(value) {
    return Math.max(0, value).toFixed(3)
}

/**
 * @param {string[]} args
 * @returns {Promise<void>}
 */
export function runFfmpeg(args) {
    return new Promise((resolve, reject) => {
        const child = spawn('ffmpeg', args, { stdio: ['ignore', 'ignore', 'pipe'] })
        let stderr = ''
        child.stderr.on('data', (chunk) => { stderr += chunk })
        child.on('error', reject)
        child.on('close', (code) => {
            if (code === 0) resolve()
            else reject(new Error(`ffmpeg 失敗（結束碼 ${code}）：${stderr.trim().slice(-2000)}`))
        })
    })
}

const FONT = 'system-ui, "Noto Sans CJK TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif'

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ width: number, height: number, body: string }} options
 * @returns {Promise<Buffer>}
 */
async function renderHtml(page, { width, height, body }) {
    const original = page.viewportSize()
    await page.setViewportSize({ width, height })
    try {
        await page.setContent(`<!doctype html><meta charset="utf-8"><style>
            html, body { margin: 0; width: ${width}px; height: ${height}px; overflow: hidden; }
            body { font-family: ${FONT}; background: #15181e; color: #eceef2; }
            .pill { display: inline-block; padding: 3px 14px; border-radius: 999px; color: #fff; font-weight: 600; }
        </style>${body}`)
        return await page.screenshot()
    } finally {
        if (original) await page.setViewportSize(original)
    }
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ size: { width: number, height: number }, label: string, color: string, step: string, text: string }} card
 */
export function renderCard(page, { size, label, color, step, text }) {
    return renderHtml(page, {
        ...size,
        body: `<div style="height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:28px;background:#20242c">
            <span class="pill" style="background:${color};font-size:26px">${escapeHtml(label)}</span>
            <div style="font-size:44px;font-weight:600">${escapeHtml(text)}</div>
            <div style="font-size:26px;color:#b8bec9">${escapeHtml(step)}</div></div>`,
    })
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ width: number, sides: Array<{ label: string, color: string, badge: string, subject: string }> }} options
 */
export function renderHeader(page, { width, sides }) {
    const half = (side) => `<div style="width:${width}px;height:100%;display:flex;align-items:center;gap:14px;padding:0 18px;box-sizing:border-box;font-size:22px">
        <span class="pill" style="background:${side.color}">${escapeHtml(side.label)}</span>
        <span style="font-weight:600">${escapeHtml(side.badge)}</span>
        <span style="color:#a3a9b6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${escapeHtml(side.subject)}</span></div>`
    return renderHtml(page, {
        width: width * 2,
        height: HEADER_HEIGHT,
        body: `<div style="display:flex;height:100%">${sides.map(half).join('')}</div>`,
    })
}

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ width: number, step: string, verdict: string, color: string }} options
 */
export function renderFooter(page, { width, step, verdict, color }) {
    return renderHtml(page, {
        width: width * 2,
        height: FOOTER_HEIGHT,
        body: `<div style="height:100%;display:flex;align-items:center;justify-content:center;gap:22px;font-size:26px">
            <span>${escapeHtml(step)}</span>
            <span class="pill" style="background:${color};font-size:22px">${escapeHtml(verdict)}</span></div>`,
    })
}
