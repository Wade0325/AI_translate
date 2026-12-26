import fs from 'node:fs'
import { PAGES, START_LABEL } from '../../src/constants/pages.js'

/**
 * 內建的操作腳本共用的步驟：打開某一頁、選供應商、放測試音檔、按開始、等轉好、打開結果。
 *
 * 同一份操作腳本要在改前、改後兩個版本上都跑得完，而兩邊的名稱可能不同，所以新舊名稱都列在 NAMES，畫面上是哪一個都認得，
 * 不看現在是哪一邊。網址新舊都一樣（#422 的決定 1），從 src/constants/pages.js 拿；哪天真的把頁面搬到別的網址，改前的版本
 * 沒有新的網址，openPage 要先改成兩個都走得到。
 *
 * @typedef {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} Context
 */

/**
 * 操作腳本用名稱找的東西。每一項都列出改成分頁之前的與分頁的（#422）名稱；頁面與開始按鈕再加上 src/constants/pages.js 裡
 * 現在的，所以改名只改那個檔案。以後換掉的名稱不在這裡時才加進來：改前的版本還是它。
 */
const NAMES = {
    transcribe: [PAGES.transcribe.name, 'New Transcription', '加入檔案'],
    tasks: [PAGES.tasks.name, 'Tasks', '轉錄中'],
    history: [PAGES.history.name, 'History', '已完成'],
    settings: [PAGES.settings.name, 'Settings', '設定'],
    // 看轉好的結果：改成分頁之前在結果頁，之後在「已完成」
    result: [PAGES.result.name, 'Result Viewer', '已完成'],
    start: [START_LABEL, 'Start', '開始轉錄'],
    provider: ['供應商', '在哪裡轉錄'],
    // 打開一個任務的校正頁
    correction: ['校正', '開啟'],
}

/** 以其中一個名稱開頭：分頁的標籤後面接著數字，例如「已完成 5」。 @param {keyof typeof NAMES} key */
const named = (key) => new RegExp(`^(${NAMES[key].join('|')})`)

/** 用網址打開某一頁。 @param {Context} context @param {keyof typeof PAGES} key */
export const openPage = ({ page }, key) => page.goto(PAGES[key].path)

/** 從選單換到某一頁：不重新載入，轉錄頁的檔案清單還在。 @param {Context} context @param {keyof typeof NAMES} key */
export const switchPage = ({ page }, key) => page.getByRole('link', { name: named(key) }).click()

/** 選供應商的選單。 @param {Context} context */
export const providerMenu = ({ page }) => page.getByRole('combobox', { name: named('provider') })

/** @param {Context} context @param {string} label 選單上的名稱；真的要轉錄時用「假供應商」（tools/recording_app.py） */
export const chooseProvider = (context, label) => providerMenu(context).selectOption({ label })

/**
 * 放測試音檔，等它出現在清單上。names 是一次放進去的檔案各叫什麼，內容都是同一段測試音檔。
 * @param {Context} context @param {string[]} [names]
 */
export async function addTestAudio({ page, files, expect }, names = ['meeting.wav']) {
    const buffer = fs.readFileSync(files.audio)
    await page.locator('.ant-upload input[type=file]').first()
        .setInputFiles(names.map((name) => ({ name, mimeType: 'audio/wav', buffer })))
    for (const name of names) await expect(page.getByText(name).first()).toBeVisible()
}

/** 按開始轉錄的按鈕。 @param {Context} context */
export const startTranscription = ({ page }) => page.getByRole('button', { name: named('start') }).click()

/** 等那個檔案轉好：檔案卡的狀態寫「完成」，#420 之前的版本寫「任務完成」。 @param {Context} context */
export const waitUntilDone = ({ page, expect }) => (
    expect(page.getByText(/^(任務)?完成$/).first()).toBeVisible({ timeout: 60_000 }))

/** 轉好的檔案打開校正頁的連結。 @param {Context} context */
export const correctionLink = ({ page }) => page.getByRole('link', { name: named('correction') })

/** 打開轉好的結果，等到看得見打開校正頁的連結。 @param {Context} context */
export async function openResults(context) {
    await switchPage(context, 'result')
    await context.expect(correctionLink(context)).toBeVisible()
}
