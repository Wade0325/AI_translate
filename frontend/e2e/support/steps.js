import { expect } from '@playwright/test'
import { PAGES, START_LABEL } from '../../src/constants/pages.js'
import { COMPLETED_TEXT } from './backend.js'

export const correctionPage = (taskUuid) => ({
    ...PAGES.correction, path: PAGES.correction.path.replace(':taskUuid', taskUuid),
})

export const openPage = (page, target) => page.goto(target.path)

export const tabStrip = (page) => page.getByRole('navigation', { name: '分頁' })
export const tab = (page, name) => tabStrip(page).getByRole('link', { name })
export const litTab = (page) => tabStrip(page).locator('[aria-current="page"]')
export const switchPage = (page, target) => tab(page, target.name).click()

export async function showTab(page, shown) {
    await page.evaluate((visible) => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (visible ? 'visible' : 'hidden') })
        Object.defineProperty(document, 'hidden', { configurable: true, get: () => !visible })
        document.dispatchEvent(new Event('visibilitychange'))
    }, shown)
}

export const audioFile = (name) => ({ name, mimeType: 'audio/wav', buffer: Buffer.from('RIFF0000WAVE') })
export const AUDIO = audioFile('meeting.wav')

export const fileInput = (page) => page.locator('.ant-upload input[type=file]')
export const addFiles = (page, files) => fileInput(page).setInputFiles(files)
export async function addAudio(page) {
    await addFiles(page, AUDIO)
    await expect(page.getByText(AUDIO.name)).toBeVisible()
}

export const startButton = (page) => page.getByRole('button', { name: START_LABEL })
export const startTranscription = (page) => startButton(page).click()

export async function waitUntilDone(page, count = 1) {
    const done = page.getByText(COMPLETED_TEXT, { exact: true })
    await expect(done).toHaveCount(count)
    await expect(done.first()).toBeVisible()
}

export const resultsLink = (page) => page.getByRole('link', { name: '看結果' })
export async function openResults(page) {
    await resultsLink(page).click()
    await expect(page).toHaveURL(PAGES.result.path)
}
