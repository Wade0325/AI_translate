import { defineConfig, devices } from '@playwright/test'

const PORT = 5179
const VITE = 'node node_modules/vite/bin/vite.js'

export default defineConfig({
    testDir: './e2e',
    forbidOnly: !!process.env.CI,
    retries: 0,
    reporter: 'list',
    use: {
        baseURL: `http://127.0.0.1:${PORT}`,
        timezoneId: 'Asia/Taipei',
        locale: 'zh-TW',
        trace: 'retain-on-failure',
    },
    projects: [
        { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    ],
    webServer: {
        // Vite 已把 optimize 標成淘汰，這裡仍要先跑：硬碟慢的電腦第一次打包依賴要將近一分鐘，邊打包邊測時第一個測試會逾時
        command: `${VITE} optimize --logLevel error && ${VITE} --host 127.0.0.1 --port ${PORT} --strictPort`,
        // 不用 url 等：打包時埠還空著，另一份 checkout 先開了它也算數，測到的會是那邊的程式
        wait: { stdout: /ready in/ },
        timeout: 300_000,
        env: {
            // /api 的 proxy 不指向後端預設的 8000：萬一有請求沒被 mock 攔到，也接不到開發者本機
            // 正在跑的後端（和它的資料庫），只會連線失敗
            VITE_PROXY_TARGET: 'http://127.0.0.1:9',
            // node_modules 可能連到另一份 checkout：用預設的快取，會換掉那邊開著的 dev server 正在用的檔案。
            // 路徑裡要有 node_modules，React 外掛才不會去轉譯打包好的依賴
            VITE_CACHE_DIR: '.playwright/node_modules/.vite',
        },
    },
})
