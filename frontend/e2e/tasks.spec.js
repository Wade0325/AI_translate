import { test, expect } from './support/test.js'
import { currentTasks, gate, reply, transcriptionMessages } from './support/backend.js'
import { addAudio, openPage, startTranscription, switchPage, tab } from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

const singleTask = (fields) => ({
    task_uuid: 'task-1', request_timestamp: '2026-10-31T10:00:00', completed_at: '2026-10-31T10:01:00',
    status: 'FAILED', original_filename: 'meeting.wav', audio_duration_seconds: null,
    model_used: 'gemini-3.5-flash', source_language: 'zh-TW', total_tokens: 0, cost: 0.0,
    error_code: null, error_message: null, is_batch: false, session_id: 'session-1', file_uid: 'file-1',
    service_tier_used: 'standard', tail_loss_from_seconds: null,
    ...fields,
})

test('失敗的單檔任務在任務頁寫出原因，滑過去看下一步與錯誤碼（#24 門檻 4）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /history/active': [singleTask({
                error_code: 'GEMINI_QUOTA', error_message: '429 RESOURCE_EXHAUSTED: Resource has been exhausted.',
            })],
        },
    })
    await openPage(page, PAGES.tasks)

    const reason = page.getByText('Gemini 的用量達到上限')
    await expect(reason).toBeVisible()

    await reason.hover()
    const tooltip = page.getByRole('tooltip')
    await expect(tooltip).toContainText('等幾分鐘再重新轉錄')
    await expect(tooltip).toContainText('錯誤碼 GEMINI_QUOTA · 429 RESOURCE_EXHAUSTED: Resource has been exhausted.')
})

test('這個版本之前失敗、沒有錯誤碼的任務，照紀錄的原因顯示', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'GET /history/active': [singleTask({ error_message: '轉錄失敗: [[分段 1 失敗]]' })] },
    })
    await openPage(page, PAGES.tasks)

    await expect(page.getByText('轉錄失敗: [[分段 1 失敗]]')).toBeVisible()
})

test('還在排隊的單檔任務在任務頁寫「排隊中」，輪到它時自動換成「處理中」（#426）', async ({ page, mockBackend }) => {
    const first = singleTask({ status: 'PROCESSING', completed_at: null })
    let second = singleTask({
        task_uuid: 'task-2', file_uid: 'file-2', original_filename: 'interview.mp3', status: 'QUEUED', completed_at: null,
    })
    await mockBackend({ routes: { 'GET /history/active': () => [first, second] } })
    await page.clock.install()
    await openPage(page, PAGES.tasks)

    await expect(page.getByText('處理中', { exact: true })).toHaveCount(1)
    await expect(page.getByText('排隊中', { exact: true })).toHaveCount(1)

    second = { ...second, status: 'PROCESSING' }
    await page.clock.runFor(5_000)
    await expect(page.getByText('處理中', { exact: true })).toHaveCount(2)
    await expect(page.getByText('排隊中', { exact: true })).toHaveCount(0)
})

test('只剩排隊中的任務時，任務頁也會自動更新（#426）', async ({ page, mockBackend }) => {
    let task = singleTask({ status: 'QUEUED', completed_at: null })
    await mockBackend({ routes: { 'GET /history/active': () => [task] } })
    await page.clock.install()
    await openPage(page, PAGES.tasks)
    await expect(page.getByText('排隊中', { exact: true })).toBeVisible()
    await expect(page.getByText('有任務處理中，將自動更新')).toBeVisible()

    task = { ...task, status: 'COMPLETED', completed_at: '2026-10-31T10:05:00' }
    await page.clock.runFor(5_000)
    await expect(page.locator('.ant-tag', { hasText: /^已完成$/ })).toBeVisible()
    await expect(page.getByText('有任務處理中，將自動更新')).toHaveCount(0)
})

test('標籤上的數字變了，清單就重讀一次：不會標籤寫「轉錄中 1」，裡面卻是空的', async ({ page, mockBackend }) => {
    let processing = []
    await mockBackend({
        routes: { 'GET /tasks': () => currentTasks({ processing }), 'GET /history/active': () => processing },
    })
    await page.clock.install()
    await openPage(page, PAGES.tasks)
    await expect(page.getByText('現在沒有在轉錄的檔案')).toBeVisible()

    processing = [singleTask({ status: 'PROCESSING', completed_at: null })]
    await page.clock.fastForward(5_000)

    await expect(tab(page, '轉錄中')).toHaveText('轉錄中 1')
    await expect(page.getByText('meeting.wav')).toBeVisible()
    await expect(page.getByText('現在沒有在轉錄的檔案')).toHaveCount(0)
})

const EMPTY = '現在沒有在轉錄的檔案'

async function openTasksWhileUploading(page) {
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await switchPage(page, PAGES.tasks)
    await expect(page.getByRole('main')).toHaveText('重新整理上傳中')
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中・排隊中 1')
}

test('第一個檔案還在上傳時寫「上傳中」，伺服器收下之後換成清單，從頭到尾不說沒有檔案', async ({ page, mockBackend }) => {
    const uploaded = gate()
    let processing = []
    await mockBackend({
        routes: {
            'GET /tasks': () => currentTasks({ processing }),
            'GET /history/active': () => processing,
            'POST /upload': async () => {
                await uploaded.opened
                return { filename: 'meeting_1.wav' }
            },
        },
        transcribe: async (request, send) => {
            const message = transcriptionMessages(request).processing
            processing = [singleTask({ task_uuid: message.task_uuid, status: 'PROCESSING', completed_at: null })]
            send(message)
        },
    })
    await openTasksWhileUploading(page)
    await page.getByRole('main').evaluate((main) => {
        window.said = [main.textContent]
        new MutationObserver(() => window.said.push(main.textContent)).observe(main, { childList: true, subtree: true, characterData: true })
    })

    uploaded.open()
    await expect(page.getByText('meeting.wav')).toBeVisible()

    await expect(page.getByText('上傳中')).toHaveCount(0)
    expect(await page.evaluate(() => window.said)).not.toContainEqual(expect.stringContaining(EMPTY))
})

test('上傳被拒絕、真的沒有檔案了，照樣寫「現在沒有在轉錄的檔案」', async ({ page, mockBackend }) => {
    const uploaded = gate()
    await mockBackend({
        routes: {
            'POST /upload': async () => {
                await uploaded.opened
                return reply(400, { detail: '檔案是空的' })
            },
        },
    })
    await openTasksWhileUploading(page)

    uploaded.open()

    await expect(page.getByText(EMPTY)).toBeVisible()
    await expect(page.getByText('上傳中')).toHaveCount(0)
})

const batch = (batch_id, is_alive = true) => ({
    batch_id, status: 'POLLING', status_code: 'BATCH_SUBMITTED', status_text: '等待批次結果', file_count: 1, is_alive,
    created_at: '2026-10-31T10:00:00', elapsed_seconds: 600, session_id: null, recoverable: !is_alive,
    files: [{ task_uuid: `task-of-${batch_id}`, file_uid: `file-of-${batch_id}`, original_filename: 'meeting.wav', status_code: 'PROCESSING' }],
})

for (const { what, next, shown, label } of [
    { what: '一批結束、同時另一批開始，標籤上的數字沒有變', next: batch('batch-2'), shown: 'ID: batch-2...', label: '轉錄中 1' },
    { what: '批次停住了', next: batch('batch-1', false), shown: '已中斷', label: '轉錄中 失敗 1' },
]) {
    test(`停在任務頁時${what}：清單馬上重讀`, async ({ page, mockBackend }) => {
        let batches = [batch('batch-1')]
        await mockBackend({
            routes: { 'GET /tasks': () => currentTasks({ batches }), 'GET /batch/tasks': () => batches },
        })
        await page.clock.install()
        await openPage(page, PAGES.tasks)
        await expect(page.getByText('ID: batch-1...')).toBeVisible()

        batches = [next]
        await page.clock.fastForward(1_000)

        await expect(page.getByText(shown, { exact: true })).toBeVisible()
        await expect(tab(page, '轉錄中')).toHaveText(label)
    })
}

test('完成的單檔任務可能掉尾時，任務頁寫出從哪裡起可能沒有轉錄到（#257）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /history/active': [
                singleTask({ status: 'COMPLETED', total_tokens: 1200, cost: 0.01, tail_loss_from_seconds: 3000.4 }),
                singleTask({
                    task_uuid: 'task-2', file_uid: 'file-2', original_filename: 'whole.wav',
                    status: 'COMPLETED', total_tokens: 900, cost: 0.01, tail_loss_from_seconds: null,
                }),
            ],
        },
    })
    await openPage(page, PAGES.tasks)

    const hint = page.getByText('從 50:00 起可能沒有轉錄到')
    await expect(hint).toHaveCount(1)
    await hint.hover()
    await expect(page.getByRole('tooltip')).toContainText('請聽一下原音檔的這一段')
})

test('取回的批次結果可能掉尾時，檔案下面寫出從哪裡起可能沒有轉錄到（#257）', async ({ page, mockBackend }) => {
    const completed = (seconds) => ({ transcripts: { srt: '1\n', vtt: '', lrc: '', txt: '' }, tail_loss_from_seconds: seconds })
    await mockBackend({
        routes: {
            'GET /batch/tasks': [{
                batch_id: 'batch-1', status: 'COMPLETED', file_count: 2, is_alive: false,
                created_at: '2026-10-31T10:00:00', elapsed_seconds: 600, session_id: 'session-1', recoverable: false,
                files: [
                    { file_uid: 'a', original_filename: 'stopped.wav' },
                    { file_uid: 'b', original_filename: 'whole.wav' },
                ],
            }],
            'POST /batch/batch-1/recover': {
                batch_id: 'batch-1',
                files: [
                    { file_uid: 'a', original_filename: 'stopped.wav', status: 'COMPLETED', result: completed(3000.4) },
                    { file_uid: 'b', original_filename: 'whole.wav', status: 'COMPLETED', result: completed(null) },
                ],
            },
        },
    })
    await openPage(page, PAGES.tasks)
    await page.getByRole('button', { name: '取回結果' }).click()

    await expect(page.getByText('stopped.wav')).toBeVisible()
    await expect(page.getByText('whole.wav')).toBeVisible()
    const hint = page.getByText('從 50:00 起可能沒有轉錄到')
    await expect(hint).toHaveCount(1)
    await hint.hover()
    await expect(page.getByRole('tooltip')).toContainText('請聽一下原音檔的這一段')
})
