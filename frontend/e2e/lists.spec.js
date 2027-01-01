import { test, expect } from './support/test.js'
import { reply } from './support/backend.js'
import { litTab } from './support/steps.js'

const PAGES_WITH_LIST = [
    { name: '轉錄中', path: '/tasks', empty: '現在沒有在轉錄的檔案' },
    { name: '已完成', path: '/history', empty: '還沒有轉好的檔案' },
]

const record = (original_filename) => ({
    task_uuid: 'task-1', request_timestamp: '2026-12-20T10:00:00', completed_at: '2026-12-20T10:03:00', status: 'COMPLETED',
    original_filename, audio_duration_seconds: 300, model_used: 'moss-align', source_language: 'zh-TW', total_tokens: 0, cost: 0,
    error_code: null, error_message: null, is_batch: false, session_id: 'session-1', file_uid: 'file-1', service_tier_used: 'standard',
    tail_loss_from_seconds: null, correctable: true, has_corrections: false,
})

function oneFile(filename) {
    const server = { filename }
    return Object.assign(server, {
        routes: {
            'GET /history/active': () => [record(server.filename)],
            'GET /history': () => ({ items: [record(server.filename)], total: 1, page: 1, page_size: 10, total_pages: 1 }),
        },
    })
}

const toServer = (url) => url.pathname.startsWith('/api/v1/')
const closeServer = (page) => page.route(toServer, (route) => route.abort('connectionrefused'))
const openServer = (page) => page.unroute(toServer)

for (const { name, path, empty } of PAGES_WITH_LIST) {
    test(`「${name}」空的時候寫一句話，按「加入檔案」就過去`, async ({ page, mockBackend }) => {
        await mockBackend()
        await page.goto(path)
        await expect(page.getByText(empty)).toBeVisible()

        await page.getByRole('button', { name: '加入檔案' }).click()

        await expect(page).toHaveURL('/transcribe')
        await expect(litTab(page)).toHaveText('加入檔案')
    })

    test(`「${name}」讀不到時寫「讀不到清單」，不能看起來像空的；連上之後自己重讀`, async ({ page, mockBackend }) => {
        await mockBackend({ routes: oneFile('meeting.wav').routes })
        await page.clock.install()
        await closeServer(page)
        await page.goto(path)
        await expect(page.getByText('讀不到清單')).toBeVisible()
        for (const text of [empty, 'No data']) await expect(page.getByText(text)).toHaveCount(0)

        await openServer(page)
        await page.clock.fastForward(5000)

        await expect(page.getByText('meeting.wav')).toBeVisible()
        await expect(page.getByText('讀不到清單')).toHaveCount(0)
    })

    test(`「${name}」只有清單讀不到時也一樣，過一會兒自己再讀`, async ({ page, mockBackend }) => {
        const { routes } = oneFile('meeting.wav')
        let broken = true
        const sometimes = (handler) => () => (broken ? reply(500, { detail: 'Internal Server Error' }) : handler())
        await mockBackend({ routes: Object.fromEntries(Object.entries(routes).map(([key, handler]) => [key, sometimes(handler)])) })
        await page.clock.install()
        await page.goto(path)
        await expect(page.getByText('讀不到清單')).toBeVisible()

        broken = false
        await page.clock.fastForward(5000)

        await expect(page.getByText('meeting.wav')).toBeVisible()
        await expect(page.getByText('讀不到清單')).toHaveCount(0)
    })

    test(`「${name}」連不上時原本的清單留著，連上之後自己重讀`, async ({ page, mockBackend }) => {
        const server = oneFile('before.wav')
        await mockBackend({ routes: server.routes })
        await page.clock.install()
        await page.goto(path)
        await expect(page.getByText('before.wav')).toBeVisible()
        const notice = page.getByText('連不上 Mimiji，請重新開啟它；開了會自動接上')

        await closeServer(page)
        for (let i = 0; i < 2; i += 1) {
            const refused = page.waitForEvent('requestfailed', (request) => request.url().endsWith('/api/v1/tasks'))
            await page.clock.fastForward(5000)
            await refused
            await expect(notice).toBeVisible()
            await expect(page.getByText('before.wav')).toBeVisible()
            await expect(page.getByText('讀不到清單')).toHaveCount(0)
        }

        server.filename = 'after.wav'
        await openServer(page)
        await page.clock.fastForward(5000)

        await expect(page.getByText('after.wav')).toBeVisible()
        await expect(notice).toHaveCount(0)
    })
}

test('「已完成」讀到一半斷線、那一次一直沒有回應，連上之後照樣重讀', async ({ page, mockBackend }) => {
    const { routes } = oneFile('meeting.wav')
    let hung = true
    const backend = await mockBackend({
        routes: { ...routes, 'GET /history': () => (hung ? new Promise(() => {}) : routes['GET /history']()) },
    })
    await page.clock.install()
    const answered = page.waitForResponse('**/api/v1/tasks')
    await page.goto('/history')
    await answered
    await expect.poll(() => backend.requests.some((r) => r.path === '/history')).toBe(true)
    await closeServer(page)
    await page.clock.fastForward(5000)
    await expect(page.getByText('連不上 Mimiji，請重新開啟它；開了會自動接上')).toBeVisible()

    hung = false
    await openServer(page)
    await page.clock.fastForward(5000)

    await expect(page.getByText('meeting.wav')).toBeVisible()
})

test('「已完成」換了條件卻讀不到時寫出來，不會把原本的清單當成新的結果', async ({ page, mockBackend }) => {
    const { routes } = oneFile('meeting.wav')
    await mockBackend({
        routes: { ...routes, 'GET /history': ({ query }) => (query.keyword ? reply(500, { detail: 'Internal Server Error' }) : routes['GET /history']()) },
    })
    await page.goto('/history')
    await expect(page.getByText('meeting.wav')).toBeVisible()

    await page.getByPlaceholder('搜尋檔案名稱...').fill('訪談')
    await page.getByRole('button', { name: '搜尋' }).click()

    await expect(page.getByText('讀不到清單')).toBeVisible()
    await expect(page.getByText('meeting.wav')).toBeVisible()
})

test('「已完成」搜尋或篩選之後沒有結果，不是空的', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/history')
    await expect(page.getByText('還沒有轉好的檔案')).toBeVisible()

    await page.getByPlaceholder('搜尋檔案名稱...').fill('訪談')
    await page.getByRole('button', { name: '搜尋' }).click()

    await expect(page.locator('.ant-empty-description')).toHaveText('No data')
    await expect(page.getByText('還沒有轉好的檔案')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '加入檔案' })).toHaveCount(0)
})
