import { addTestAudio, chooseProvider, openPage, startTranscription, switchPage, waitUntilDone } from './steps.js'

export const title = '設定頁的保留音檔，和刪除一筆紀錄'

const NAMES = ['週會.wav', '訪談.wav']

/** @param {import('@playwright/test').Page} page */
const times = (page) => [page.getByText(/\d{1,2}:\d{2}/)]

/** @param {import('@playwright/test').Page} page */
const weightsFolder = (page) => [page.getByText(/權重存放於/)]

/** @param {import('./steps.js').Context} context */
export default async function retainedAudio(context) {
    const { page, step, expect } = context
    const card = page.locator('.ant-card').filter({ hasText: '資料與隱私' })
    const confirm = page.locator('.ant-popconfirm').getByRole('button').last()
    const gone = async (text) => {
        await expect(page.getByText(text)).toBeVisible()
        await expect(page.getByText(text)).toBeHidden()
    }

    await step('轉好兩個檔案', async () => {
        await openPage(context, 'transcribe')
        await chooseProvider(context, '假供應商')
        await addTestAudio(context, NAMES)
        await startTranscription(context)
        await waitUntilDone(context, NAMES.length)
    })
    await step('打開歷史頁，按刪除會先問一次', async () => {
        await switchPage(context, 'history')
        await page.getByRole('row', { name: NAMES[0] }).getByRole('button').last().click()
        await expect(confirm).toBeVisible()
    }, { mask: times })
    await step('確定之後少了一筆', async () => {
        await confirm.click()
        await gone('紀錄已刪除')
        await expect(page.getByRole('row', { name: NAMES[0] })).toHaveCount(0)
    }, { mask: times })
    await step('設定頁寫出還保留幾個、多大', async () => {
        await switchPage(context, 'settings')
        await expect(card.getByText(/目前保留 1 個音檔/)).toBeVisible()
        await expect(weightsFolder(page)[0]).toBeVisible({ timeout: 60_000 })  // 這張卡片在上面，載入完會把下面的往下推
        await card.scrollIntoViewIfNeeded()
        // 兩邊的暫存資料夾名稱不同
        await card.getByText(/-data/).evaluateAll((paths) => paths.forEach((path) => { path.textContent = '（資料夾）' }))
    }, { mask: weightsFolder })
    await step('按「立即刪除全部保留音檔」會先問一次', async () => {
        await card.getByRole('button', { name: '立即刪除全部保留音檔' }).click()
        await expect(confirm).toBeVisible()
    }, { mask: weightsFolder })
    await step('刪除之後是 0 個', async () => {
        await confirm.click()
        await gone('已刪除 1 個保留音檔')
        await expect(card.getByText(/目前保留 0 個音檔/)).toBeVisible()
    }, { mask: weightsFolder })
}
