import { expect } from '@playwright/test'
import { PAGES, START_LABEL } from '../../src/constants/pages.js'
import { COMPLETED_TEXT } from './backend.js'

/**
 * 瀏覽器測試共用的步驟：打開某一頁、放檔案、按開始、等轉好、打開結果。
 *
 * 各個測試寫要檢查什麼，這幾步怎麼做寫在這裡，做法改了就只改這個檔案。頁面的名稱、網址與開始按鈕的字從
 * src/constants/pages.js 拿，改名或搬家時這裡也不必動。target 是 PAGES 的其中一頁；校正頁的網址帶任務 id，用
 * correctionPage(taskUuid)。
 */

/** 一個任務的校正頁，和 PAGES 的其他頁一樣用。 */
export const correctionPage = (taskUuid) => ({
    ...PAGES.correction, path: PAGES.correction.path.replace(':taskUuid', taskUuid),
})

/** 用網址打開某一頁：整個畫面重新載入。 */
export const openPage = (page, target) => page.goto(target.path)

/** 側欄：每一頁的選單在裡面。 */
export const sidebar = (page) => page.locator('.ant-layout-sider')
/** 從側欄的選單換到某一頁：不重新載入，轉錄頁的檔案清單還在。 */
export const switchPage = (page, target) => sidebar(page).getByRole('link', { name: target.name }).click()

/** 切到別的分頁（shown 是 false）或切回來：照瀏覽器的做法改 document 的可見狀態，送出 visibilitychange。 */
export async function showTab(page, shown) {
    await page.evaluate((visible) => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (visible ? 'visible' : 'hidden') })
        Object.defineProperty(document, 'hidden', { configurable: true, get: () => !visible })
        document.dispatchEvent(new Event('visibilitychange'))
    }, shown)
}

/** 假的音檔。內容不重要：只經過假後端，不會被解碼。 */
export const audioFile = (name) => ({ name, mimeType: 'audio/wav', buffer: Buffer.from('RIFF0000WAVE') })
export const AUDIO = audioFile('meeting.wav')

export const fileInput = (page) => page.locator('.ant-upload input[type=file]')
/** 在轉錄頁放檔案：一個或一組，格式是 Playwright 的 setInputFiles 收的。 */
export const addFiles = (page, files) => fileInput(page).setInputFiles(files)
/** 放一個音檔（AUDIO），等它出現在清單上。 */
export async function addAudio(page) {
    await addFiles(page, AUDIO)
    await expect(page.getByText(AUDIO.name)).toBeVisible()
}

export const startButton = (page) => page.getByRole('button', { name: START_LABEL })
/** 按開始轉錄的按鈕。 */
export const startTranscription = (page) => startButton(page).click()

/** 等 count 個檔案轉好。 */
export async function waitUntilDone(page, count = 1) {
    const done = page.getByText(COMPLETED_TEXT, { exact: true })
    await expect(done).toHaveCount(count)
    await expect(done.first()).toBeVisible()
}

/** 打開轉好的結果。 */
export async function openResults(page) {
    await switchPage(page, PAGES.result)
    await expect(page).toHaveURL(PAGES.result.path)
}
