import { openPage, providerMenu } from './steps.js'

/**
 * 本機的就緒提示與設定頁的本機卡片：轉錄頁預設選本機（裝置選單與就緒提示，#406），改選 CPU（選 CPU 時的說明，#410），
 * 再打開設定頁的本機卡片（預設的裝置、下載模型權重的按鈕）。改到本機的就緒提示、裝置選單、選 CPU 時的說明或設定頁的
 * 本機卡片時用。
 *
 * 錄影的 app 的本機是真的：偵測的是跑錄影的那台電腦（有沒有顯卡、CPU 型號、有沒有在用電池），模型權重在 app 的暫存
 * 資料夾裡、沒有下載，所以兩個版本都停在「到設定頁下載」。換一台電腦錄，裝置的名稱與選 CPU 時的說明跟著變。
 */

export const title = '本機的就緒提示與設定頁的本機卡片'

/** @param {import('./steps.js').Context} context */
export default async function localDevice(context) {
    const { page, step, expect } = context

    await step('打開轉錄頁（預設本機）', async () => {
        await openPage(context, 'transcribe')
        await expect(providerMenu(context)).toHaveValue('local')
        // 就緒檢查第一次要載入 PyTorch 與模型的套件，等它回來
        await expect(page.getByText(/模型權重尚未下載完成/)).toBeVisible({ timeout: 120_000 })
    })
    await step('轉錄頁改選 CPU', async () => {
        // 沒有裝置選單的版本（#406 之前）這一步什麼都不做；只有 CPU 的電腦本來就選著 CPU
        const device = page.getByRole('combobox', { name: '裝置' })
        if (await device.count() === 0) return
        await device.selectOption('cpu')
        await expect(device).toHaveValue('cpu')
    })
    await step('打開設定頁的本機卡片', async () => {
        await openPage(context, 'settings')
        await expect(page.getByRole('button', { name: /下載模型權重/ })).toBeVisible({ timeout: 60_000 })
    })
}
