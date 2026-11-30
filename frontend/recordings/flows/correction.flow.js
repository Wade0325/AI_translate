/**
 * 校正一個任務：轉錄測試音檔、從結果頁打開校正頁、改一句的文字、標成已確認、篩選還沒看過的片段。
 * 改到校正頁（片段列表、編輯、確認狀態、篩選）時用。
 *
 * 片段是 tools/recording_app.py 預設的兩人會議（8 句）。
 */

export const title = '從結果頁打開校正頁，改一句、標成已確認'

/** @param {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} context */
export default async function correction({ page, step, files, expect }) {
    const row = (index) => page.locator(`[data-index="${index}"]`)
    const editor = page.getByLabel('片段的文字')

    await step('轉錄測試音檔', async () => {
        await page.goto('/transcribe')
        await page.getByRole('combobox', { name: '供應商' }).selectOption({ label: '假供應商' })
        await page.locator('.ant-upload input[type=file]').first().setInputFiles(files.audio)
        await page.getByRole('button', { name: 'Start' }).click()
        await expect(page.getByText('任務完成').first()).toBeVisible({ timeout: 60_000 })
    })
    await step('打開結果頁', async () => {
        await page.getByRole('link', { name: 'Result Viewer' }).click()
        await expect(page.getByRole('link', { name: '校正' })).toBeVisible()
    })
    await step('打開校正頁', async () => {
        await page.getByRole('link', { name: '校正' }).click()
        await expect(row(7)).toBeVisible()
    })
    await step('改第 2 句的文字', async () => {
        await row(1).locator('.correction-text').click()
        await editor.fill('好，我先報告前端的進度。')
        await editor.press('Enter')
        await expect(row(1)).toContainText('好，我先報告前端的進度。')
    })
    await step('第 2 句標成已確認', async () => {
        const verified = row(1).getByRole('button', { name: '已確認', exact: true })
        await verified.click()
        await expect(verified).toHaveAttribute('aria-pressed', 'true')
    })
    await step('只看還沒看過的片段', async () => {
        await page.getByRole('radiogroup', { name: '篩選片段' }).getByText('只看還沒看過的').click()
        await expect(page.getByText('好，我先報告前端的進度。')).toHaveCount(0)
    })
}
