import {
    addTestAudio, chooseProvider, openPage, openResults, providerMenu, startTranscription, waitUntilDone,
} from './steps.js'

/**
 * 轉錄一個檔案到看結果：選假供應商、上傳測試音檔、開始轉錄並等任務完成、從檔案卡下載 SRT、打開結果頁。
 * 改到轉錄頁、任務進度、檔案卡的下載或結果頁時用。
 */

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
        // 「1 個任務已完成」先收起來，之後跳出的訊息才是下載的
        await expect(notices).toHaveCount(0)
        // 檔案卡上沒有下載的版本，這一步就到這裡
        if (await download.count() === 0) return
        await Promise.all([
            // 拿到檔案、跳出訊息說明為什麼沒有，兩種都算做完：是哪一種看錄影與截圖。拿到檔案時畫面上沒有訊息
            Promise.race([page.waitForEvent('download'), notices.first().waitFor()]),
            download.hover().then(() => srt.click()),
        ])
        // 游標停在選單上時，選單有時不收起來，兩邊的截圖就可能不一樣
        await page.mouse.move(0, 0)
        await expect(srt).toBeHidden()
    })
    await step('打開結果頁', async () => {
        await openResults(context)
        // 上一步的訊息收起來再截圖，這一步比的才是結果頁
        await expect(notices).toHaveCount(0)
    })
}
