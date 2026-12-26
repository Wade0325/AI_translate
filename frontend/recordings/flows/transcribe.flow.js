import {
    addTestAudio, chooseProvider, openPage, openResults, providerMenu, startTranscription, waitUntilDone,
} from './steps.js'

export const title = '轉錄一個檔案到看結果'

/** @param {import('./steps.js').Context} context */
export default async function transcribe(context) {
    const { page, step, expect } = context
    const notices = page.locator('.ant-message-notice')

    await step('打開轉錄頁', async () => {
        await openPage(context, 'transcribe')
        await expect(providerMenu(context)).toBeVisible()
    })
    await step('選假供應商', async () => {
        await chooseProvider(context, '假供應商')
    })
    await step('上傳測試音檔', async () => {
        await addTestAudio(context)
    })
    await step('開始轉錄，等任務完成', async () => {
        await startTranscription(context)
        await waitUntilDone(context)
    })
    await step('檔案卡的下載選 SRT', async () => {
        const download = page.locator('button:has(.lucide-download)')
        const srt = page.getByRole('menuitem', { name: 'SRT' })
        await expect(notices).toHaveCount(0)
        if (await download.count() === 0) return
        await Promise.all([
            Promise.race([page.waitForEvent('download'), notices.first().waitFor()]),
            download.hover().then(() => srt.click()),
        ])
        await page.mouse.move(0, 0)
        await expect(srt).toBeHidden()
    })
    await step('打開結果頁', async () => {
        await openResults(context)
        await expect(notices).toHaveCount(0)
    })
}
