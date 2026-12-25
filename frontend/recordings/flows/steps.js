import { PAGES, START_LABEL } from '../../src/constants/pages.js'

/**
 * 內建的操作腳本共用的步驟：打開某一頁、選供應商、放測試音檔、按開始、等轉好、打開結果。
 *
 * 同一份操作腳本要在改前、改後兩個版本上都跑得完，而兩邊的名稱可能不同，所以新舊名稱都列在 NAMES，畫面上是哪一個都認得，
 * 不看現在是哪一邊。網址新舊都一樣（#422 的決定 1），從 src/constants/pages.js 拿。
 *
 * @typedef {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} Context
 */

/**
 * 選單上每一頁與開始按鈕的名稱：現在的（改名只改 src/constants/pages.js）、改成分頁之前的、分頁的（#422）。
 * 轉好的結果在改成分頁之前是結果頁，之後是「已完成」。改名時舊的名稱沒有列在這裡的話，把它加進來：改前的版本還是舊的。
 */
const NAMES = {
    transcribe: [PAGES.transcribe.name, 'New Transcription', '加入檔案'],
    tasks: [PAGES.tasks.name, 'Tasks', '轉錄中'],
    history: [PAGES.history.name, 'History', '已完成'],
    settings: [PAGES.settings.name, 'Settings', '設定'],
    result: [PAGES.result.name, 'Result Viewer', '已完成'],
    start: [START_LABEL, 'Start', '開始轉錄'],
}

/** 以其中一個名稱開頭：分頁的標籤後面接著數字，例如「已完成 5」。 @param {keyof typeof NAMES} key */
const named = (key) => new RegExp(`^(${NAMES[key].join('|')})`)

/** 用網址打開某一頁。 @param {Context} context @param {keyof typeof PAGES} key */
export const openPage = ({ page }, key) => page.goto(PAGES[key].path)

/** 從選單換到某一頁：不重新載入，轉錄頁的檔案清單還在。 @param {Context} context @param {keyof typeof NAMES} key */
export const switchPage = ({ page }, key) => page.getByRole('link', { name: named(key) }).click()

/** @param {Context} context */
export const providerMenu = ({ page }) => page.getByRole('combobox', { name: '供應商' })

/** @param {Context} context @param {string} label 選單上的名稱；不送到外面的是「假供應商」（tools/recording_app.py） */
export const chooseProvider = (context, label) => providerMenu(context).selectOption({ label })

/** 放測試音檔，等它出現在清單上。 @param {Context} context */
export async function addTestAudio({ page, files, expect }) {
    await page.locator('.ant-upload input[type=file]').first().setInputFiles(files.audio)
    await expect(page.getByText('meeting.wav').first()).toBeVisible()
}

/** 按開始轉錄的按鈕。 @param {Context} context */
export const startTranscription = ({ page }) => page.getByRole('button', { name: named('start') }).click()

/** 等那個檔案轉好。 @param {Context} context */
export const waitUntilDone = ({ page, expect }) => (
    expect(page.getByText('任務完成').first()).toBeVisible({ timeout: 60_000 }))

/** 打開轉好的結果，等到看得見「校正」的連結。 @param {Context} context */
export async function openResults(context) {
    await switchPage(context, 'result')
    await context.expect(context.page.getByRole('link', { name: '校正' })).toBeVisible()
}
