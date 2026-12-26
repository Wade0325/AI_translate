import { defineConfig, devices } from '@playwright/test'

const PORT = 5179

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
        command: `node node_modules/vite/bin/vite.js --host 127.0.0.1 --port ${PORT} --strictPort`,
        url: `http://127.0.0.1:${PORT}`,
        reuseExistingServer: false,
        timeout: 60_000,
        // /api 的 proxy 不指向後端預設的 8000：萬一有請求沒被 mock 攔到，也接不到開發者本機
        // 正在跑的後端（和它的資料庫），只會連線失敗
        env: { VITE_PROXY_TARGET: 'http://127.0.0.1:9' },
    },
})
