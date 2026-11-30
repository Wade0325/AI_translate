import path from 'node:path'
import { performance } from 'node:perf_hooks'

/** 錄影與截圖的大小。 */
export const VIEWPORT = { width: 1280, height: 800 }

/** 每一步開始前停多久（毫秒）：看影片的人先看清楚比對頁寫的是哪一步。 */
const PAUSE_BEFORE = 600
/** 每一步做完停多久：畫面穩定下來再截圖，看影片的人也看得到結果。要比動作標示的 ACTION_MARK 長，截圖才不會拍到它。 */
const PAUSE_AFTER = 900
/** 點擊等動作的標示（游標、藍框、右上角的動作說明）留在畫面上多久。 */
const ACTION_MARK = 700
/** 一個動作（點擊、填字）或檢查（expect）最多等多久；操作腳本可以在動作或檢查上另外指定 timeout。 */
export const ACTION_TIMEOUT = 15_000

/**
 * @typedef {import('./timeline.js').StepRecord} StepRecord
 * @typedef {(title: string, action: () => Promise<unknown>, options?: { only?: 'before' | 'after',
 *   mask?: (page: import('@playwright/test').Page) => import('@playwright/test').Locator[] }) => Promise<void>} Step
 * @typedef {{ page: import('@playwright/test').Page, step: Step, files: { audio: string },
 *   side: 'before' | 'after' }} FlowContext 操作腳本拿到的東西
 */

/**
 * 錄一邊：開一個瀏覽器分頁照操作腳本做完每一步，錄成影片，每一步結束時截圖。
 *
 * 影片裡只有 Playwright 標出的動作（游標、被點的元件、右上角的動作說明，做完一下子就消失），不另外疊
 * 「改前」「改後」的標籤或步驟字幕：疊上去的字在截圖裡會蓋住 app、兩邊的標籤字又不同，截圖時藏起來
 * 則會讓影片閃一下。標籤與步驟名稱由比對頁與並排影片（media.js）加在影片外面。
 *
 * 一步失敗時記下錯誤、照樣截圖，之後的步驟不再執行（畫面已經不是腳本預期的樣子），只記下標題，
 * 兩邊的步驟才對得起來。操作腳本在步驟之外拋出的錯記在 error。
 *
 * @param {{ browser: import('@playwright/test').Browser, side: 'before' | 'after',
 *   run: (context: FlowContext) => Promise<void>, appUrl: string, outDir: string, files: { audio: string } }} options
 * @returns {Promise<{ steps: StepRecord[], screenshots: Array<string | null>, video: string, error: string | null }>}
 *   screenshots[i] 是第 i 步結束時的截圖（相對於 outDir）；沒有執行的步驟是 null
 */
export async function recordSide({ browser, side, run, appUrl, outDir, files }) {
    const context = await browser.newContext({
        baseURL: appUrl,
        viewport: VIEWPORT,
        deviceScaleFactor: 1,
        // 和 e2e（playwright.config.js）一樣：日期與時間照台北時間顯示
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
        // 先打開 app 再開始錄：影片不必從空白頁開始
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
            // 失敗了也截圖：看得到失敗時畫面停在哪裡
            const file = `steps/${String(record.index + 1).padStart(2, '0')}-${side}.png`
            try {
                await page.waitForTimeout(PAUSE_AFTER)
                // 動畫直接跳到結束，兩邊才拍到同一格；mask 蓋掉每次都不一樣的地方（例如現在時間），兩邊蓋成同樣的顏色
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

/** 錯誤訊息的第一行，去掉終端機的顏色碼（Playwright 的錯誤後面接著一長串呼叫紀錄）。 @param {unknown} error */
export function firstLine(error) {
    const text = error instanceof Error ? error.message : String(error)
    // eslint-disable-next-line no-control-regex -- 要去掉的正是終端機的控制碼
    return text.replace(/\u001b\[[0-9;]*m/g, '').split('\n').map((line) => line.trim()).find(Boolean) ?? '沒有錯誤訊息'
}
