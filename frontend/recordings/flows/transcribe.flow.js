/**
 * 轉錄一個檔案到看結果：選假供應商、上傳測試音檔、開始轉錄並等任務完成、打開結果頁。
 * 改到轉錄頁、任務進度或結果頁時用。
 */

export const title = '轉錄一個檔案到看結果'

/** @param {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} context */
export default async function transcribe({ page, step, files, expect }) {
    const provider = page.getByRole('combobox', { name: '供應商' })

    await step('打開轉錄頁', async () => {
        await page.goto('/transcribe')
        await expect(provider).toBeVisible()
    })
    await step('選假供應商', async () => {
        await provider.selectOption({ label: '假供應商' })
    })
    await step('上傳測試音檔', async () => {
        await page.locator('.ant-upload input[type=file]').first().setInputFiles(files.audio)
        await expect(page.getByText('meeting.wav').first()).toBeVisible()
    })
    await step('開始轉錄，等任務完成', async () => {
        await page.getByRole('button', { name: 'Start' }).click()
        await expect(page.getByText('任務完成').first()).toBeVisible({ timeout: 60_000 })
    })
    await step('打開結果頁', async () => {
        await page.getByRole('link', { name: 'Result Viewer' }).click()
        await expect(page.getByRole('link', { name: '校正' })).toBeVisible()
    })
}
