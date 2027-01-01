import fs from 'node:fs'
import { PAGES, START_LABEL } from '../../src/constants/pages.js'

/** @typedef {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} Context */

const NAMES = {
    transcribe: [PAGES.transcribe.name, 'New Transcription', '加入檔案'],
    tasks: [PAGES.tasks.name, 'Tasks', '轉錄中'],
    history: [PAGES.history.name, 'History', '已完成'],
    settings: [PAGES.settings.name, 'Settings', '設定'],
    result: [PAGES.result.name, 'Result Viewer', '已完成'],
    start: [START_LABEL, 'Start', '開始轉錄'],
    provider: ['供應商', '在哪裡轉錄'],
    correction: ['校正', '開啟'],
}

/** @param {keyof typeof NAMES} key */
const named = (key) => new RegExp(`^(${NAMES[key].join('|')})`)

/** @param {Context} context @param {keyof typeof PAGES} key */
export const openPage = ({ page }, key) => page.goto(PAGES[key].path)

/** @param {Context} context @param {keyof typeof NAMES} key */
export const switchPage = ({ page }, key) => page.getByRole('link', { name: named(key) }).click()

/** @param {Context} context */
export const providerMenu = ({ page }) => page.getByRole('combobox', { name: named('provider') })

/** @param {Context} context @param {string} label */
export const chooseProvider = (context, label) => providerMenu(context).selectOption({ label })

/**
 * @param {Context} context
 * @param {string[]} [names]
 */
export async function addTestAudio({ page, files, expect }, names = ['meeting.wav']) {
    const buffer = fs.readFileSync(files.audio)
    await page.locator('.ant-upload input[type=file]').first()
        .setInputFiles(names.map((name) => ({ name, mimeType: 'audio/wav', buffer })))
    for (const name of names) await expect(page.getByText(name).first()).toBeVisible()
}

/** @param {Context} context */
export const startTranscription = ({ page }) => page.getByRole('button', { name: named('start') }).click()

/** @param {Context} context @param {number} [count] */
export const waitUntilDone = ({ page, expect }, count = 1) => (
    expect(page.getByText(/^(任務)?完成$/).nth(count - 1)).toBeVisible({ timeout: 60_000 }))

/** @param {Context} context */
export const correctionLink = ({ page }) => page.getByRole('link', { name: named('correction') })

/** @param {Context} context */
export async function openResults(context) {
    const seeResults = context.page.getByRole('link', { name: '看結果' })
    if (await seeResults.count() > 0) await seeResults.click()
    else await switchPage(context, 'result')
    await context.expect(correctionLink(context)).toBeVisible()
}
