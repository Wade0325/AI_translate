import { test, expect, download } from './support/test.js'
import { TRANSCRIPTS, currentTasks, reply, unseenOnServer } from './support/backend.js'
import { openPage, showTab, tab } from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

const CORRECTED_SRT = TRANSCRIPTS.srt.replace('測試的第一句', '校正過的第一句')

const RECORDS = [
    {
        task_uuid: 'task-1', request_timestamp: '2026-10-20T10:00:00', completed_at: '2026-10-20T10:03:00',
        status: 'COMPLETED', original_filename: 'meeting.wav', audio_duration_seconds: 300.0,
        model_used: 'moss-align', source_language: 'zh-TW', total_tokens: 0, cost: 0.0,
        error_code: null, error_message: null, is_batch: false, session_id: 'session-1', file_uid: 'file-1',
        service_tier_used: 'standard', tail_loss_from_seconds: null, correctable: true, has_corrections: false,
    },
    {
        task_uuid: 'task-2', request_timestamp: '2026-10-21T09:00:00', completed_at: null,
        status: 'FAILED', original_filename: 'interview.mp3', audio_duration_seconds: null,
        model_used: 'gemini-3.5-flash', source_language: 'ja-JP', total_tokens: 1200, cost: 0.0042,
        error_code: 'GEMINI_UNAVAILABLE', error_message: '503 UNAVAILABLE: The model is overloaded.',
        is_batch: false, session_id: 'session-2', file_uid: 'file-2',
        service_tier_used: 'standard', tail_loss_from_seconds: null, correctable: false, has_corrections: false,
    },
]

const HISTORY_ROUTES = {
    'GET /history': { items: RECORDS, total: 2, page: 1, page_size: 10, total_pages: 1 },
    'GET /history/stats': {
        total_tasks: 2, completed_tasks: 1, failed_tasks: 1, success_rate: 50.0, total_cost: 0.0042,
        total_tokens: 1200, total_audio_duration_seconds: 300.0, avg_processing_time_seconds: 180.0,
    },
}

const recordRow = (page, filename) => page.getByRole('row', { name: filename })

const pageOf = (items, fields) => ({ items, total: items.length, page: 1, page_size: 10, total_pages: 1, ...fields })
const listRequests = (backend) => backend.requests.filter((r) => r.method === 'GET' && r.path === '/history')

async function openDownloadMenu(page, filename) {
    await recordRow(page, filename).getByRole('button', { name: 'download' }).hover()
}

const downloadMenu = (page) => page.locator('.ant-dropdown-menu').filter({ visible: true })

test('列出任務紀錄，從已完成的那一列下載 SRT', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { ...HISTORY_ROUTES, 'GET /history/task-1/download/srt': TRANSCRIPTS.srt },
    })
    await openPage(page, PAGES.history)

    await expect(recordRow(page, 'meeting.wav')).toContainText('完成')
    await expect(recordRow(page, 'interview.mp3')).toContainText('失敗')
    await expect(page.getByText('50.0%')).toBeVisible()
    expect(backend.requests.find((r) => r.path === '/history').query).toEqual({ page: '1', page_size: '10' })
    await expect(recordRow(page, 'interview.mp3').getByRole('button', { name: 'download' })).toHaveCount(0)

    await openDownloadMenu(page, 'meeting.wav')
    expect(await download(page, () => page.getByRole('menuitem', { name: 'SRT' }).click()))
        .toEqual({ filename: 'meeting.srt', text: TRANSCRIPTS.srt })
})

test('打開清單時先記成看過，記完才讀清單：反過來的話，中間轉好的會算看過，清單上卻沒有', async ({ page, mockBackend }) => {
    let readBeforeSeen = null
    const backend = await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'POST /tasks/seen': async () => {
                await new Promise((resolve) => setTimeout(resolve, 300))
                readBeforeSeen ??= listRequests(backend).length
                return { seen: 1 }
            },
        },
    })
    await openPage(page, PAGES.history)

    await expect(recordRow(page, 'meeting.wav')).toBeVisible()
    expect(readBeforeSeen).toBe(0)
})

test('停在清單上又有轉好的：用上一次查詢的條件重讀，不跳回第一頁；打了還沒按搜尋的字不算', async ({ page, mockBackend }) => {
    const server = unseenOnServer(0)
    let items = RECORDS
    const backend = await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            ...server.routes,
            'GET /history': ({ query }) => pageOf(items, { total: 25, page: Number(query.page), total_pages: 3 }),
            'GET /history/stats': () => ({ ...HISTORY_ROUTES['GET /history/stats'], completed_tasks: items.length - 1 }),
        },
    })
    await page.clock.install()
    await openPage(page, PAGES.history)
    const keyword = page.getByPlaceholder('搜尋檔案名稱...')
    await keyword.fill('會議')
    await page.getByRole('button', { name: '搜尋' }).click()
    await page.getByRole('listitem', { name: '2', exact: true }).click()
    await expect.poll(() => listRequests(backend).at(-1).query).toEqual({ page: '2', page_size: '10', keyword: '會議' })
    await keyword.fill('會議 還沒按搜尋')

    items = [{ ...RECORDS[0], task_uuid: 'task-9', original_filename: 'just_finished.wav' }, ...RECORDS]
    server.unseen = 1
    await page.clock.fastForward(5000)

    await expect(recordRow(page, 'just_finished.wav')).toBeVisible()
    await expect(page.getByText('2 完成 / 1 失敗')).toBeVisible()
    expect(listRequests(backend).at(-1).query).toEqual({ page: '2', page_size: '10', keyword: '會議' })
    await expect(page.locator('.ant-pagination-item-active')).toHaveText('2')
    await expect(keyword).toHaveValue('會議 還沒按搜尋')
})

function serverWith(records) {
    const server = { records }
    return Object.assign(server, {
        routes: {
            ...HISTORY_ROUTES,
            'GET /tasks': () => {
                const files = server.records.map((record) => ({ ...record, status_code: record.status }))
                const single = (status) => files.filter((file) => !file.is_batch && file.status === status)
                const inBatch = files.filter((file) => file.is_batch)
                return currentTasks({
                    processing: single('PROCESSING'), failed: single('FAILED'),
                    batches: inBatch.length ? [{ batch_id: 'batch-1', is_alive: true, files: inBatch }] : [],
                })
            },
            'GET /history': () => pageOf(server.records),
        },
    })
}

const TRANSCRIBING = { ...RECORDS[0], status: 'PROCESSING', completed_at: null, correctable: false }

for (const { what, is_batch = false, status, shown } of [
    { what: '檔案轉好了、別的瀏覽器先看過', status: 'COMPLETED', shown: '完成' },
    { what: '檔案失敗了', status: 'FAILED', shown: '失敗' },
    { what: '批次裡的檔案轉好了、別的瀏覽器先看過', is_batch: true, status: 'COMPLETED', shown: '完成' },
]) {
    test(`停在清單上時${what}，那一列跟著變`, async ({ page, mockBackend }) => {
        const server = serverWith([{ ...TRANSCRIBING, is_batch }])
        await mockBackend({ routes: server.routes })
        await page.clock.install()
        await openPage(page, PAGES.history)
        await expect(recordRow(page, 'meeting.wav')).toContainText('處理中')

        server.records = [{ ...RECORDS[0], is_batch, status }]
        await page.clock.fastForward(1000)

        await expect(recordRow(page, 'meeting.wav')).toContainText(shown)
    })
}

test('停在清單上時一個結束、同時另一個開始：標籤上的數字沒有變，清單照樣重讀', async ({ page, mockBackend }) => {
    const server = serverWith([TRANSCRIBING])
    await mockBackend({ routes: server.routes })
    await page.clock.install()
    await openPage(page, PAGES.history)
    await expect(recordRow(page, 'meeting.wav')).toContainText('處理中')

    server.records = [{ ...TRANSCRIBING, task_uuid: 'task-9', original_filename: 'next.wav' }, RECORDS[0]]
    await page.clock.fastForward(1000)

    await expect(recordRow(page, 'next.wav')).toContainText('處理中')
    await expect(recordRow(page, 'meeting.wav')).toContainText('完成')
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中 1')
})

test('切到別的網頁的時候，別的瀏覽器轉好又看過一個；切回來清單上有它', async ({ page, mockBackend }) => {
    const server = serverWith([RECORDS[0]])
    await mockBackend({ routes: server.routes })
    await openPage(page, PAGES.history)
    await expect(recordRow(page, 'meeting.wav')).toBeVisible()
    await showTab(page, false)

    server.records = [{ ...RECORDS[0], task_uuid: 'task-9', original_filename: 'while_away.wav' }, RECORDS[0]]
    await showTab(page, true)

    await expect(recordRow(page, 'while_away.wav')).toBeVisible()
})

test('晚到的舊清單不會蓋掉新的', async ({ page, mockBackend }) => {
    let answerFirst
    const firstAnswered = new Promise((resolve) => { answerFirst = resolve })
    await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': async ({ query }) => {
                if (query.keyword) return pageOf([RECORDS[1]])
                await firstAnswered
                return pageOf([RECORDS[0]])
            },
        },
    })
    await openPage(page, PAGES.history)
    await page.getByPlaceholder('搜尋檔案名稱...').fill('interview')
    await page.getByRole('button', { name: '搜尋' }).click()
    await expect(recordRow(page, 'interview.mp3')).toBeVisible()

    const late = page.waitForResponse((response) => response.url().includes('/api/v1/history?') && !response.url().includes('keyword'))
    answerFirst()
    await late
    await page.waitForTimeout(200)

    await expect(recordRow(page, 'interview.mp3')).toBeVisible()
    await expect(recordRow(page, 'meeting.wav')).toHaveCount(0)
})

test('記成看過失敗時照樣讀得到清單', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { ...HISTORY_ROUTES, 'POST /tasks/seen': reply(500, { detail: 'Internal Server Error' }) },
    })
    await openPage(page, PAGES.history)

    await expect(recordRow(page, 'meeting.wav')).toBeVisible()
})

test('有校正的任務：下載選單分成校正後版本與原始轉錄，原始轉錄的檔名多一段 .original（#346）', async ({ page, mockBackend }) => {
    const corrected = { ...RECORDS[0], has_corrections: true }
    const backend = await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': { items: [corrected, RECORDS[1]], total: 2, page: 1, page_size: 10, total_pages: 1 },
            'GET /history/task-1/download/srt': ({ query }) => (
                query.version === 'original' ? TRANSCRIPTS.srt : CORRECTED_SRT),
        },
    })
    await openPage(page, PAGES.history)

    await openDownloadMenu(page, 'meeting.wav')
    const menu = downloadMenu(page)
    await expect(menu.getByText('校正後版本')).toBeVisible()
    await expect(menu.getByText('原始轉錄')).toBeVisible()
    await expect(menu.getByRole('menuitem')).toHaveText(['LRC', 'SRT', 'VTT', 'TXT', 'LRC', 'SRT', 'VTT', 'TXT'])

    expect(await download(page, () => menu.getByRole('menuitem', { name: 'SRT' }).first().click()))
        .toEqual({ filename: 'meeting.srt', text: CORRECTED_SRT })
    await expect(page.getByText('已下載 SRT 檔')).toBeVisible()

    await openDownloadMenu(page, 'meeting.wav')
    expect(await download(page, () => menu.getByRole('menuitem', { name: 'SRT' }).last().click()))
        .toEqual({ filename: 'meeting.original.srt', text: TRANSCRIPTS.srt })
    await expect(page.getByText('已下載原始轉錄的 SRT 檔')).toBeVisible()

    expect(backend.requests.filter((r) => r.path === '/history/task-1/download/srt').map((r) => r.query))
        .toEqual([{ version: 'corrected' }, { version: 'original' }])
})

test('有校正的任務在清單上標出來；刪除它時，確認的文字多一句校正會一起刪掉（#348）', async ({ page, mockBackend }) => {
    const corrected = { ...RECORDS[0], has_corrections: true }
    const backend = await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': { items: [corrected, RECORDS[1]], total: 2, page: 1, page_size: 10, total_pages: 1 },
            'DELETE /history/task-1': { success: true, message: '已刪除此紀錄' },
        },
    })
    await openPage(page, PAGES.history)

    await expect(recordRow(page, 'meeting.wav').getByText('有校正')).toBeVisible()
    await expect(recordRow(page, 'interview.mp3').getByText('有校正')).toHaveCount(0)

    await recordRow(page, 'interview.mp3').getByRole('button', { name: 'delete' }).click()
    const confirm = page.locator('.ant-popconfirm').filter({ visible: true })
    await expect(confirm).toContainText('確定刪除此紀錄？')
    await expect(confirm).not.toContainText('校正')
    await confirm.getByRole('button', { name: /^取\s?消$/ }).click()
    await expect(confirm).toHaveCount(0)

    await recordRow(page, 'meeting.wav').getByRole('button', { name: 'delete' }).click()
    await expect(confirm).toContainText('確定刪除此紀錄？')
    await expect(confirm).toContainText('這個任務的校正會一起刪掉')
    await confirm.getByRole('button', { name: /^確\s?定$/ }).click()
    await expect(page.getByText('紀錄已刪除')).toBeVisible()
    expect(backend.requests.filter((r) => r.method === 'DELETE').map((r) => r.path)).toEqual(['/history/task-1'])
})

const QUEUED_RECORD = {
    ...RECORDS[0], task_uuid: 'task-3', original_filename: 'lecture.wav', file_uid: 'file-3', status: 'QUEUED',
    completed_at: null, audio_duration_seconds: null, correctable: false,
}

test('還在排隊的任務在清單上標「排隊中」，也能照這個狀態篩選（#426）', async ({ page, mockBackend }) => {
    const items = [QUEUED_RECORD, ...RECORDS]
    const backend = await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': ({ query }) => {
                const found = items.filter((item) => !query.status || item.status === query.status)
                return { items: found, total: found.length, page: 1, page_size: 10, total_pages: 1 }
            },
        },
    })
    await openPage(page, PAGES.history)
    await expect(recordRow(page, 'lecture.wav')).toContainText('排隊中')
    await expect(recordRow(page, 'meeting.wav')).not.toContainText('排隊中')

    await page.getByRole('combobox').first().click()
    await page.locator('.ant-select-dropdown:visible').getByText('排隊中').click()
    await expect(recordRow(page, 'meeting.wav')).toHaveCount(0)
    await expect(recordRow(page, 'lecture.wav')).toContainText('排隊中')
    expect(backend.requests.filter((r) => r.path === '/history').at(-1).query.status).toBe('QUEUED')
})

test('任務還沒結束而不能刪除時，寫出後端的原因，紀錄還在（#426）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': { items: [QUEUED_RECORD], total: 1, page: 1, page_size: 10, total_pages: 1 },
            'DELETE /history/task-3': reply(409, { detail: '任務還沒結束，結束或取消之後才能刪除' }),
        },
    })
    await openPage(page, PAGES.history)

    await recordRow(page, 'lecture.wav').getByRole('button', { name: 'delete' }).click()
    await page.locator('.ant-popconfirm').filter({ visible: true }).getByRole('button', { name: /^確\s?定$/ }).click()

    await expect(page.getByText('任務還沒結束，結束或取消之後才能刪除')).toBeVisible()
    await expect(recordRow(page, 'lecture.wav')).toBeVisible()
})

test('沒有校正的任務：下載選單和以前一樣只有四種輸出格式，沒有原始轉錄那一組（#346）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: HISTORY_ROUTES })
    await openPage(page, PAGES.history)

    await openDownloadMenu(page, 'meeting.wav')
    const menu = downloadMenu(page)
    await expect(menu.getByRole('menuitem')).toHaveText(['LRC', 'SRT', 'VTT', 'TXT'])
    await expect(menu.getByText('原始轉錄')).toHaveCount(0)
    await expect(menu.getByText('校正後版本')).toHaveCount(0)
})

test('失敗的那一列在檔名下面寫出原因，滑過去看下一步與錯誤碼（#24 門檻 4）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: HISTORY_ROUTES })
    await openPage(page, PAGES.history)

    const reason = recordRow(page, 'interview.mp3').getByText('Gemini 暫時無法服務')
    await expect(reason).toBeVisible()
    await expect(recordRow(page, 'meeting.wav').getByText('Gemini 暫時無法服務')).toHaveCount(0)

    await reason.hover()
    const tooltip = page.getByRole('tooltip')
    await expect(tooltip).toContainText('已經自動重試過幾次')
    await expect(tooltip).toContainText('錯誤碼 GEMINI_UNAVAILABLE · 503 UNAVAILABLE: The model is overloaded.')
})

test('可能掉尾的完成任務在檔名下面寫出從哪裡起可能沒有轉錄到，滑過去看下一步（#257）', async ({ page, mockBackend }) => {
    const stopped = { ...RECORDS[0], tail_loss_from_seconds: 3000.4, is_batch: true }
    await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history': { items: [stopped, RECORDS[1]], total: 2, page: 1, page_size: 10, total_pages: 1 },
        },
    })
    await openPage(page, PAGES.history)

    const hint = recordRow(page, 'meeting.wav').getByText('從 50:00 起可能沒有轉錄到')
    await expect(hint).toBeVisible()
    await expect(recordRow(page, 'interview.mp3').getByText(/可能沒有轉錄到/)).toHaveCount(0)

    await hint.hover()
    await expect(page.getByRole('tooltip')).toContainText('只是音樂或環境音就不必理會')
})

test('完成的任務沒有掉尾時，不寫可能沒有轉錄到（#257）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: HISTORY_ROUTES })
    await openPage(page, PAGES.history)

    await expect(recordRow(page, 'meeting.wav')).toContainText('完成')
    await expect(page.getByText(/可能沒有轉錄到/)).toHaveCount(0)
})

test('成功率照後端算的數字顯示：處理中與已取消的任務不算進分母', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history/stats': { ...HISTORY_ROUTES['GET /history/stats'], total_tasks: 4, success_rate: 50.0 },
        },
    })
    await openPage(page, PAGES.history)

    await expect(page.getByText('50.0%')).toBeVisible()
    await expect(page.getByText('1 完成 / 1 失敗')).toBeVisible()
})

test('下載失敗時顯示後端的原因', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            ...HISTORY_ROUTES,
            'GET /history/task-1/download/srt': reply(404, { detail: '找不到這個任務的轉錄結果' }),
        },
    })
    await openPage(page, PAGES.history)

    await openDownloadMenu(page, 'meeting.wav')
    await page.getByRole('menuitem', { name: 'SRT' }).click()

    await expect(page.getByText('找不到這個任務的轉錄結果')).toBeVisible()
})
