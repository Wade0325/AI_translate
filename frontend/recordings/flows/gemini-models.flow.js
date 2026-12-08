/**
 * 轉錄頁選 Gemini 看模型選單與預設的模型，再打開 Billing 頁看計費表。
 * 改到 Gemini 的模型清單（後端 GET /providers）、價格表，或這兩個畫面時用。
 * 不送出任務：錄影的 app 沒有 Gemini 金鑰，也不呼叫雲端供應商。
 */

export const title = '選 Gemini 看模型選單，打開 Billing 頁的計費表'

/** @param {import('../lib/recorder.js').FlowContext & { expect: import('@playwright/test').Expect }} context */
export default async function geminiModels({ page, step, expect }) {
    const provider = page.getByRole('combobox', { name: '供應商' })
    const model = page.getByRole('combobox', { name: '模型' })

    await step('打開轉錄頁', async () => {
        await page.goto('/transcribe')
        await expect(provider).toBeVisible()
    })
    await step('選 Gemini，模型換成它的預設模型', async () => {
        await provider.selectOption({ label: 'Gemini' })
        await expect(model).toHaveValue(/^gemini-/)
    })
    await step('展開模型選單，列出 Gemini 的每個模型', async () => {
        // 原生的下拉選單不會出現在截圖裡：把選單撐開成清單，每個模型都看得到
        // 撐開之後角色從 combobox 變成 listbox
        await model.evaluate((select) => { select.size = select.options.length })
        await expect(page.getByRole('listbox', { name: '模型' })).toBeVisible()
    })
    await step('打開 Billing 頁的計費表', async () => {
        await page.goto('/billing')
        const pricing = page.locator('.ant-card').filter({ hasText: 'Gemini API Pricing Reference' })
        await expect(pricing.locator('.ant-table-row').first()).toBeVisible()
        await pricing.scrollIntoViewIfNeeded()
    })
}
