import path from 'node:path'
import { performance } from 'node:perf_hooks'

export const VIEWPORT = { width: 1280, height: 800 }

const PAUSE_BEFORE = 600
/** 要比動作標示的 ACTION_MARK 長，截圖才不會拍到它。 */
const PAUSE_AFTER = 900
const ACTION_MARK = 700
export const ACTION_TIMEOUT = 15_000

/**
 * @typedef {import('./timeline.js').StepRecord} StepRecord
 * @typedef {(title: string, action: () => Promise<unknown>, options?: { only?: 'before' | 'after',
 *   mask?: (page: import('@playwright/test').Page) => import('@playwright/test').Locator[] }) => Promise<void>} Step
 * @typedef {{ page: import('@playwright/test').Page, step: Step, files: { audio: string },
 *   side: 'before' | 'after' }} FlowContext
 */

/**
 * @param {{ browser: import('@playwright/test').Browser, side: 'before' | 'after',
 *   run: (context: FlowContext) => Promise<void>, appUrl: string, outDir: string, files: { audio: string } }} options
 * @returns {Promise<{ steps: StepRecord[], screenshots: Array<string | null>, video: string, error: string | null }>}
 */
export async function recordSide({ browser, side, run, appUrl, outDir, files }) {
    const context = await browser.newContext({
        baseURL: appUrl,
        viewport: VIEWPORT,
        deviceScaleFactor: 1,
        locale: 'zh-TW',
        timezoneId: 'Asia/Taipei',
        colorScheme: 'light',
    })
    context.setDefaultTimeout(ACTION_TIMEOUT)
    const page = await context.newPage()
    const video = `${side}.webm`
    /** @type {StepRecord[]} */
    const steps = []
    /** @type {Array<string | null>} */
    const screenshots = []
    let failed = false
    let error = null
    try {
        await page.goto('/')
        await page.screencast.start({ path: path.join(outDir, video), size: VIEWPORT })
        const startedAt = performance.now()
        const now = () => (performance.now() - startedAt) / 1000
        await page.screencast.showActions({ cursor: 'pointer', duration: ACTION_MARK, fontSize: 16, position: 'top-right' })

        /** @type {Step} */
        const step = async (title, action, { only = undefined, mask = undefined } = {}) => {
            if (typeof title !== 'string' || typeof action !== 'function') {
                throw new Error('step 的寫法是 step(標題, async () => { … }, { only, mask })')
            }
            const record = { index: steps.length, title, only: only ?? null, status: 'passed', start: null, end: null, error: null }
            steps.push(record)
            screenshots.push(null)
            if (only && only !== side) {
                record.status = 'skipped'
                return
            }
            if (failed) {
                record.status = 'notRun'
                return
            }
            record.start = now()
            try {
                await page.waitForTimeout(PAUSE_BEFORE)
                await action()
            } catch (e) {
                failed = true
                record.status = 'failed'
                record.error = firstLine(e)
            }
            const file = `steps/${String(record.index + 1).padStart(2, '0')}-${side}.png`
            try {
                await page.waitForTimeout(PAUSE_AFTER)
                await page.screenshot({ path: path.join(outDir, file), animations: 'disabled', mask: mask?.(page) })
                screenshots[record.index] = file
            } catch (e) {
                if (!failed) {
                    failed = true
                    record.status = 'failed'
                    record.error = `截圖失敗：${firstLine(e)}`
                }
            }
            record.end = now()
        }

        await run({ page, step, files, side })
    } catch (e) {
        error = firstLine(e)
    } finally {
        await page.screencast.stop().catch(() => {})
        await context.close()
    }
    return { steps, screenshots, video, error }
}

/** @param {unknown} error */
export function firstLine(error) {
    const text = error instanceof Error ? error.message : String(error)
    // eslint-disable-next-line no-control-regex -- 要去掉的正是終端機的控制碼
    return text.replace(/\u001b\[[0-9;]*m/g, '').split('\n').map((line) => line.trim()).find(Boolean) ?? '沒有錯誤訊息'
}
