import { readFile } from 'node:fs/promises'
import { test as base, expect } from '@playwright/test'
import { mockBackend } from './backend.js'

/**
 * antd 的彈出元件打開與收起時有一段縮放的動畫。動畫中有幾段位置會連著好幾格畫面不動。
 * Playwright 看到連著兩格位置相同就算「穩定」，照當時的位置點下去；按鈕接著放大移開時，
 * 按下在按鈕上、放開卻落在旁邊，按鈕的 onClick 沒有跑。
 * 用到新的彈出元件時加進這份清單。
 */
const STEADY_POPUPS = `
:is(.ant-popover, .ant-dropdown, .ant-select-dropdown, .ant-modal, .ant-tooltip):is(
    [class*="-appear"], [class*="-enter"], [class*="-leave"]
) {
    transform: none !important;
}
`

export const test = base.extend({
    page: async ({ page }, use) => {
        await page.addInitScript((css) => {
            const style = document.createElement('style')
            style.textContent = css
            const add = () => document.head.append(style)
            if (document.head) add()
            else document.addEventListener('DOMContentLoaded', add, { once: true })
        }, STEADY_POPUPS)
        await use(page)
    },
    mockBackend: async ({ page }, use) => {
        const backends = []
        const pageErrors = []
        page.on('pageerror', (error) => pageErrors.push(error.message))

        await use(async (options) => {
            const backend = await mockBackend(page, options)
            backends.push(backend)
            return backend
        })

        for (const backend of backends) {
            expect(backend.unhandled, '畫面打了假後端沒有設定回應的端點或 WebSocket').toEqual([])
            expect(backend.external, '畫面向本機以外要了資源').toEqual([])
        }
        expect(pageErrors, '頁面丟出未處理的例外').toEqual([])
    },
})

export { expect }

export async function download(page, action) {
    const [file] = await Promise.all([page.waitForEvent('download'), action()])
    return { filename: file.suggestedFilename(), text: await readFile(await file.path(), 'utf8') }
}
