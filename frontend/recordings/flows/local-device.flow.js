/**
 * 本機的就緒提示與設定頁的本機卡片：轉錄頁預設選本機（裝置選單與就緒提示，#406），再打開設定頁的本機卡片（預設的
 * 裝置、下載模型權重的按鈕）。改到本機的就緒提示、裝置選單或設定頁的本機卡片時用。
 *
 * 錄影的 app 的本機是真的：偵測的是跑錄影的那台電腦（有沒有顯卡、CPU 型號），模型權重在 app 的暫存資料夾裡、沒有
 * 下載，所以兩個版本都停在「到設定頁下載」。換一台電腦錄，裝置的名稱跟著變。
 */

export const title = '本機的就緒提示與設定頁的本機卡片'

/** @param {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} context */
export default async function localDevice({ page, step, expect }) {
    await step('打開轉錄頁（預設本機）', async () => {
        await page.goto('/transcribe')
        await expect(page.getByRole('combobox', { name: '供應商' })).toHaveValue('local')
        // 就緒檢查第一次要載入 PyTorch 與模型的套件，等它回來
        await expect(page.getByText(/模型權重尚未下載完成/)).toBeVisible({ timeout: 120_000 })
    })
    await step('打開設定頁的本機卡片', async () => {
        await page.goto('/settings')
        await expect(page.getByRole('button', { name: /下載模型權重/ })).toBeVisible({ timeout: 60_000 })
    })
}
