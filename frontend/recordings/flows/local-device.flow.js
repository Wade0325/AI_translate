import { openPage, providerMenu } from './steps.js'

export const title = '本機的就緒提示與設定頁的本機卡片'

/** @param {import('./steps.js').Context} context */
export default async function localDevice(context) {
    const { page, step, expect } = context

    await step('打開轉錄頁（預設本機）', async () => {
        await openPage(context, 'transcribe')
        await expect(providerMenu(context)).toHaveValue('local')
        await expect(page.getByText(/模型權重尚未下載完成/)).toBeVisible({ timeout: 120_000 })
    })
    await step('轉錄頁改選 CPU', async () => {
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
