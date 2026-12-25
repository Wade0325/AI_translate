import {
    addTestAudio, chooseProvider, openPage, openResults, providerMenu, startTranscription, waitUntilDone,
} from './steps.js'

/**
 * 轉錄一個檔案到看結果：選假供應商、上傳測試音檔、開始轉錄並等任務完成、打開結果頁。
 * 改到轉錄頁、任務進度或結果頁時用。
 */

export const title = '轉錄一個檔案到看結果'

/** @param {import('./steps.js').Context} context */
export default async function transcribe(context) {
    const { step, expect } = context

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
    await step('打開結果頁', async () => {
        await openResults(context)
    })
}
