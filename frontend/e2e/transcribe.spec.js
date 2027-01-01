import { utimes, writeFile } from 'node:fs/promises'
import { test, expect, download } from './support/test.js'
import {
    CPU_DEVICE, GEMINI_UPLOAD_NOTICE, GPU_DEVICE, QUEUED_TEXT, SUBMISSION_FAILED_TEXT, TRANSCRIPTS, UPLOAD_LIMITS,
    readiness, reply, transcriptionMessages,
} from './support/backend.js'
import {
    AUDIO, addAudio, addFiles, audioFile, fileInput, openPage, openResults, showTab, startButton, startTranscription,
    switchPage, tab, waitUntilDone,
} from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

test('處理模式預設是標準；選 Gemini 時仍可選 Flex 與批次（#18）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('處理模式')).toHaveValue('standard')
    await page.getByLabel('供應商').selectOption('google')
    await expect(page.getByLabel('處理模式')).toHaveValue('standard')
    await expect(page.getByRole('option', { name: /^Flex/ })).toBeEnabled()
    await expect(page.getByRole('option', { name: /^批次/ })).toBeEnabled()
})

test('選 Gemini 時說明音檔會上傳到 Google 並連到條款原文；選本機時不顯示（#231 Q6）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('供應商')).toHaveValue('local')
    await expect(page.getByText(/會上傳到 Google/)).toHaveCount(0)
    await expect(page.getByRole('link', { name: '條款原文' })).toHaveCount(0)

    await page.getByLabel('供應商').selectOption('google')

    await expect(page.getByText(/音檔、提示詞與使用者文稿會上傳到 Google/)).toBeVisible()
    await expect(page.getByRole('link', { name: '條款原文' })).toHaveAttribute('href', GEMINI_UPLOAD_NOTICE.terms_url)
})

test('費用估算只給按 token 計費的模型：選本機時只顯示檔案數與大小（#18）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await page.getByLabel('供應商').selectOption('google')
    await expect(page.getByText('est.')).toBeVisible()

    await page.getByLabel('供應商').selectOption('local')

    await expect(page.getByText('est.')).toHaveCount(0)
    await expect(page.getByText(/~\d+ min/)).toHaveCount(0)
    await expect(page.getByText(/^1 files$/)).toBeVisible()
    await expect(startButton(page)).toBeEnabled()
})

test('語言選單分官方支援與未驗證，沒有簡體中文；選了未驗證的語言，選單與檔案卡都標未驗證（ADR-0002、#14 Q2）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await page.getByRole('combobox', { name: 'Language', exact: true }).click()
    const menu = page.locator('.ant-select-dropdown:visible')
    await expect(menu.locator('.ant-select-item').first()).toHaveText('Auto Detect')
    await expect(menu.locator('.ant-select-item-group')).toHaveText(['官方支援', '未驗證'])
    await expect(menu.locator('.ant-select-item').nth(1)).toHaveText('官方支援')
    await expect(menu.locator('.ant-select-item').nth(2)).toHaveText('Japanese')
    await expect(menu.locator('.ant-select-item').nth(3)).toHaveText('Chinese (Traditional)')
    await expect(menu.locator('.ant-select-item').nth(4)).toHaveText('未驗證')
    await expect(menu.getByText('Chinese (Simplified)')).toHaveCount(0)

    // antd 另有一個看不到的無障礙區塊也寫選到的值，只數看得到的
    const shown = (text) => page.getByText(text, { exact: true }).filter({ visible: true })
    await menu.locator('.ant-select-item-option[title="French"]').click()
    await expect(shown('French（未驗證）')).toHaveCount(2)
    await page.getByRole('button', { name: '每檔設定' }).click()
    await expect(shown('French（未驗證）')).toHaveCount(3)

    // 再打開時清單捲在選到的 French，先捲回頂端才畫得出 Japanese
    await page.getByRole('combobox', { name: 'Language', exact: true }).click()
    await menu.locator('.rc-virtual-list-holder').evaluate((el) => { el.scrollTop = 0 })
    await menu.locator('.ant-select-item-option[title="Japanese"]').click()
    await page.getByRole('button', { name: /Apply to All/ }).click()
    await expect(page.getByText(/未驗證/).filter({ visible: true })).toHaveCount(0)
    await expect(shown('Japanese')).toHaveCount(3)
})

test('Speakers 是 Auto 與 1 到 8 的選單；沒有 Multi-Speaker 開關、人數滑桿與 Timestamps 開關（#351、#13 Q2）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    const menu = page.locator('.ant-select-dropdown:visible')

    await expect(page.getByText('Speakers: Auto', { exact: true })).toBeVisible()
    await expect(page.getByRole('switch', { name: /Multi-Speaker/ })).toHaveCount(0)

    await page.getByRole('combobox', { name: 'Speakers', exact: true }).click()
    await expect(menu.locator('.ant-select-item-option')).toHaveText(['Auto', '1', '2', '3', '4', '5', '6', '7', '8'])
    await menu.locator('.ant-select-item-option[title="3"]').click()
    await expect(page.getByText('Speakers: 3', { exact: true })).toBeVisible()

    await page.getByRole('button', { name: '每檔設定' }).click()
    await expect(page.getByRole('combobox', { name: '這個檔案的 Speakers' })).toBeVisible()
    await expect(page.getByRole('slider')).toHaveCount(0)
    await expect(page.getByText(/^(No )?timestamps$/i)).toHaveCount(0)
})

test('Speakers 預設 Auto、記住上次：重新開頁還是上次選的人數，送出的檔案照它；舊的 Multi-Speaker 開關不沿用（#351）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.wav' } } })
    // eslint-disable-next-line no-restricted-syntax -- 測試先放舊版 Multi-Speaker 開關存的 true，不是金鑰
    await page.addInitScript(() => localStorage.setItem('ai_translate_last_multi_speaker', 'true'))
    await openPage(page, PAGES.transcribe)
    const speakers = page.getByRole('combobox', { name: 'Speakers', exact: true })
    const menu = page.locator('.ant-select-dropdown:visible')
    const shown = (text) => page.getByText(text, { exact: true }).filter({ visible: true })

    await expect(shown('Auto')).toHaveCount(1)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_speaker_count'))).toBeNull()

    await speakers.click()
    await menu.locator('.ant-select-item-option[title="2"]').click()
    await page.reload()

    await expect(shown('2')).toHaveCount(1)
    await addAudio(page)
    await expect(page.getByText('Speakers: 2', { exact: true })).toBeVisible()
    await startTranscription(page)
    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ speaker_count: 2 })])
    expect(backend.transcriptionRequests[0]).not.toHaveProperty('multi_speaker')

    await speakers.click()
    await menu.locator('.ant-select-item-option[title="Auto"]').click()
    await page.reload()
    await expect(shown('Auto')).toHaveCount(1)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_speaker_count'))).toBe('"auto"')
})

test('每檔設定的 Speakers 優先於全域：選 1 人的檔案送出 1（#352）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.wav' } } })
    await openPage(page, PAGES.transcribe)
    const menu = page.locator('.ant-select-dropdown:visible')
    await addAudio(page)

    await page.getByRole('combobox', { name: 'Speakers', exact: true }).click()
    await menu.locator('.ant-select-item-option[title="3"]').click()
    await expect(menu).toHaveCount(0)
    await page.getByRole('button', { name: '每檔設定' }).click()
    await page.getByRole('combobox', { name: '這個檔案的 Speakers' }).click()
    await menu.locator('.ant-select-item-option[title="1"]').click()

    await expect(page.getByText('Speakers: 1', { exact: true })).toBeVisible()
    await startTranscription(page)
    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ speaker_count: 1 })])
})

test('選的人數和結果不同時，結果頁的檔案卡多一行提醒（#351 第 4 點）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            send(processing)
            send({ ...completed, result: { ...completed.result, speaker_count: 3 } })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await page.getByRole('combobox', { name: 'Speakers', exact: true }).click()
    await page.locator('.ant-select-dropdown:visible .ant-select-item-option[title="2"]').click()
    await startTranscription(page)
    await waitUntilDone(page)

    await openResults(page)
    await expect(page.getByText('3 speaker(s)')).toBeVisible()
    await expect(page.getByTestId('speaker-count-notice')).toHaveText('選了 2 人，結果有 3 位說話者')
})

test('語言預設 Auto Detect、記住上次：重新開頁還是上次選的語言，送出的檔案照它（#261）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.wav' } } })
    await openPage(page, PAGES.transcribe)
    const language = page.getByRole('combobox', { name: 'Language', exact: true })
    const menu = page.locator('.ant-select-dropdown:visible')
    const shown = (text) => page.getByText(text, { exact: true }).filter({ visible: true })

    await expect(shown('Auto Detect')).toHaveCount(1)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_language'))).toBeNull()

    await language.click()
    await menu.locator('.ant-select-item-option[title="Japanese"]').click()
    await page.reload()

    await expect(shown('Japanese')).toHaveCount(1)
    await addAudio(page)
    await expect(shown('Japanese')).toHaveCount(2)
    await startTranscription(page)
    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ source_lang: 'ja' })])

    await page.reload()
    await language.click()
    await menu.locator('.ant-select-item-option[title="Auto Detect"]').click()
    await page.reload()
    await expect(shown('Auto Detect')).toHaveCount(1)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_language'))).toBe('"auto"')
})

test('選本機送出一個檔案，顯示處理中，完成後到結果頁下載 SRT', async ({ page, mockBackend }) => {
    let finish
    const finished = new Promise((resolve) => { finish = resolve })
    const backend = await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            send(processing)
            await finished
            send(completed)
        },
    })
    await openPage(page, PAGES.transcribe)

    await page.getByLabel('供應商').selectOption('local')
    await page.getByLabel('模型').selectOption('moss-align')
    await addAudio(page)
    await startTranscription(page)

    await expect(page.locator('.ant-tag', { hasText: /^轉錄中$/ })).toBeVisible()
    finish()
    await waitUntilDone(page)
    await expect(page.getByTestId('tail-loss-notice')).toHaveCount(0)
    expect(backend.requests.filter((r) => r.path === '/upload')).toHaveLength(1)
    expect(backend.transcriptionRequests).toEqual([
        expect.objectContaining({
            filename: 'meeting_1.wav',
            original_filename: AUDIO.name,
            provider: 'local',
            model: 'moss-align',
            prompt: null,
            user_supplied_text: null,
        }),
    ])

    await openResults(page)
    await expect(page.getByText(AUDIO.name)).toBeVisible()
    await expect(page.getByText('2 speaker(s)')).toBeVisible()
    await expect(page.getByTestId('speaker-count-notice')).toHaveCount(0)
    await expect(page.getByTestId('tail-loss-notice')).toHaveCount(0)

    await page.getByRole('button', { name: 'Download', exact: true }).hover()
    expect(await download(page, () => page.getByText('SRT (Subtitles)').click()))
        .toEqual({ filename: 'meeting.srt', text: TRANSCRIPTS.srt })
})

test('轉錄結果可能掉尾：檔案卡與結果頁都寫出從哪裡起可能沒有轉錄到，照樣可以下載（#257）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            send(processing)
            send({ ...completed, result: { ...completed.result, tail_loss_from_seconds: 3000.4 } })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)

    const card = page.getByTestId('tail-loss-notice')
    await expect(card).toContainText('從 50:00 起可能沒有轉錄到')
    await expect(card).toContainText('只是音樂或環境音就不必理會')
    await waitUntilDone(page)
    await expect(page.getByTestId('failure-notice')).toHaveCount(0)

    await openResults(page)
    await expect(page.getByTestId('tail-loss-notice')).toContainText('從 50:00 起可能沒有轉錄到')
    await page.getByRole('button', { name: 'Download', exact: true }).hover()
    expect(await download(page, () => page.getByText('SRT (Subtitles)').click()))
        .toEqual({ filename: 'meeting.srt', text: TRANSCRIPTS.srt })
})

async function pickCardFormat(page, name) {
    await page.locator('button:has(.lucide-download)').first().hover()
    const menu = page.locator('.ant-dropdown-menu').filter({ visible: true })
    await menu.getByRole('menuitem', { name }).click()
    await page.mouse.move(0, 0)
    await expect(menu).toHaveCount(0)
}

test('檔案卡的下載：每一種輸出格式都拿得到檔案，內容是校正後版本（#423）', async ({ page, mockBackend }) => {
    const corrected = Object.fromEntries(Object.entries(TRANSCRIPTS)
        .map(([format, text]) => [format, text.replace('測試的第一句', '校正過的第一句')]))
    let completed
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'meeting_1.wav' },
            'GET /history/:task_uuid/download/:fmt': ({ params, query }) => {
                if (params.task_uuid !== completed.task_uuid) return reply(404, { detail: '找不到此任務紀錄' })
                return (query.version === 'original' ? TRANSCRIPTS : corrected)[params.fmt]
            },
        },
        transcribe: async (request, send) => {
            completed = transcriptionMessages(request).completed
            send(completed)
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await waitUntilDone(page)

    for (const [format, text] of Object.entries(corrected)) {
        expect(await download(page, () => pickCardFormat(page, format.toUpperCase())))
            .toEqual({ filename: `meeting.${format}`, text })
    }
})

test('檔案卡的下載：批次模式完成、沒有任務 id 的檔案，寫明到「已完成」下載（#423）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'POST /upload': { filename: 'upload.wav' } },
        batch: async (request, send, close) => close(),
        batchReattach: async (batchId, send) => send({
            client_id: batchId, status_code: 'BATCH_SUBMITTED', status_text: '等待批次結果',
        }),
    })
    const downloads = []
    page.on('download', (d) => downloads.push(d.suggestedFilename()))
    await startBatchOfTwo(page)
    await expect(page.getByText(`完成，到「${PAGES.history.name}」下載`, { exact: true })).toHaveCount(2)

    await pickCardFormat(page, 'SRT')

    await expect(page.getByText(`meeting.wav 的轉錄結果請到「${PAGES.history.name}」下載`)).toBeVisible()
    expect(downloads).toEqual([])
})

test('檔案卡的下載：批次裡轉錄失敗的檔案，取回之後請使用者到「已完成」看原因，不叫人稍後再試（#423）', async ({ page, mockBackend }) => {
    let submitted
    let status = 'POLLING'
    const failed = () => submitted.files[0]
    const succeeded = () => submitted.files[1]
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'upload.wav' },
            'GET /batch/tasks': () => (submitted && status !== 'RETRIEVED' ? [{
                batch_id: submitted.batch_id, status, file_count: 2, is_alive: status === 'POLLING',
                created_at: null, elapsed_seconds: 0, session_id: submitted.session_id, recoverable: false,
                files: submitted.files.map(({ file_uid, original_filename }) => ({ file_uid, original_filename })),
            }] : []),
            'POST /batch/:batch_id/recover': ({ params }) => {
                status = 'RETRIEVED'
                return {
                    batch_id: params.batch_id,
                    files: [{ ...succeeded(), status: 'COMPLETED', result: { transcripts: TRANSCRIPTS } }],
                }
            },
            'GET /history/:task_uuid/download/:fmt': ({ params }) => (params.task_uuid === `task-${failed().file_uid}`
                ? reply(400, { detail: '任務尚未完成，無法下載轉錄結果' })
                : TRANSCRIPTS[params.fmt]),
        },
        batch: async (request, send) => {
            submitted = request
            uploadProgress(request).forEach(send)
            send(batchSubmitted(request.batch_id))
        },
    })
    const downloads = []
    page.on('download', (d) => downloads.push(d.suggestedFilename()))
    await page.clock.install()
    await startBatchOfTwo(page)
    await expect(page.getByText('等待批次結果', { exact: true })).toHaveCount(2)

    status = 'COMPLETED'
    await page.clock.runFor(30_000)
    await expect(page.getByText(`完成，到「${PAGES.tasks.name}」取回`, { exact: true })).toHaveCount(2)
    await switchPage(page, PAGES.tasks)
    await page.getByRole('button', { name: '取回結果' }).click()
    await expect(page.getByText(/^已取回 1 /)).toBeVisible()
    await switchPage(page, PAGES.transcribe)
    await page.clock.runFor(30_000)
    await expect(page.getByText(`完成，到「${PAGES.history.name}」下載`, { exact: true })).toHaveCount(2)

    await pickCardFormat(page, 'SRT')

    await expect(page.getByText(`meeting.wav 沒有轉錄完成，原因請到「${PAGES.history.name}」看`)).toBeVisible()
    expect(downloads).toEqual([])
})

async function resendAsBatchAfterFailure(page, mockBackend, batch) {
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'upload.wav' },
            'GET /history/:task_uuid/download/:fmt': ({ params }) => (params.task_uuid === 'task-1'
                ? reply(400, { detail: '任務尚未完成，無法下載轉錄結果' })
                : TRANSCRIPTS[params.fmt]),
        },
        transcribe: async (request, send) => send({
            task_uuid: 'task-1', status_code: 'FAILED', status_text: '任務失敗: 429 RESOURCE_EXHAUSTED',
            file_uid: request.file_uid, error_code: 'GEMINI_QUOTA', error_message: '429 RESOURCE_EXHAUSTED',
        }),
        batch,
        batchReattach: async (batchId, send) => send(batchSubmitted(batchId)),
    })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')
    await addAudio(page)
    await startTranscription(page)
    await expect(page.getByText('1 個任務失敗')).toBeVisible()

    await page.getByLabel('處理模式').selectOption('batch')
    await startTranscription(page)
    await expect(page.getByText(`完成，到「${PAGES.history.name}」下載`, { exact: true })).toBeVisible()
}

const batchSubmitted = (batchId) => ({
    client_id: batchId, status_code: 'BATCH_SUBMITTED', status_text: '等待批次結果',
})

test('檔案卡的下載：失敗過的檔案改用批次再送，還沒收到新的任務 id 連線就斷了，請使用者到「已完成」下載（#423）', async ({ page, mockBackend }) => {
    await resendAsBatchAfterFailure(page, mockBackend, async (request, send, close) => close())

    await pickCardFormat(page, 'SRT')

    await expect(page.getByText(`meeting.wav 的轉錄結果請到「${PAGES.history.name}」下載`)).toBeVisible()
    await openResults(page)
    await expect(page.getByText('meeting.wav', { exact: true })).toBeVisible()
    await expect(page.getByRole('link', { name: '校正' })).toHaveCount(0)
})

test('檔案卡的下載：失敗過的檔案改用批次再送，沒斷線時下載的是這一次的結果（#423）', async ({ page, mockBackend }) => {
    await resendAsBatchAfterFailure(page, mockBackend, async (request, send) => {
        uploadProgress(request).forEach(send)
        send(batchSubmitted(request.batch_id))
    })

    expect(await download(page, () => pickCardFormat(page, 'SRT')))
        .toEqual({ filename: 'meeting.srt', text: TRANSCRIPTS.srt })
})

test('任務失敗時，檔案卡寫出原因、下一步與錯誤碼，可以前往設定頁處理（#24 門檻 4）', async ({ page, mockBackend }) => {
    const detail = '403 PERMISSION_DENIED: Your API key was reported as leaked.'
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send({
                task_uuid: 'task-1', status_code: 'FAILED', status_text: `任務失敗: ${detail}`,
                file_uid: request.file_uid, error_code: 'GEMINI_KEY_REJECTED', error_message: detail,
            })
        },
    })
    await openPage(page, PAGES.transcribe)

    await page.getByLabel('供應商').selectOption('google')
    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('Gemini 不接受這把 API 金鑰')).toBeVisible()
    await expect(notice.getByText(`到${PAGES.settings.name}頁的 Gemini 換一把可用的 API Key`)).toBeVisible()
    await expect(notice.getByText(`錯誤碼 GEMINI_KEY_REJECTED · ${detail}`)).toBeVisible()
    await expect(page.getByText('1 個任務失敗')).toBeVisible()
    await expect(startButton(page)).toBeEnabled()

    await notice.getByRole('link', { name: `前往${PAGES.settings.name}頁` }).click()
    await expect(page).toHaveURL(PAGES.settings.path)
})

test('失敗訊息沒帶錯誤碼時，檔案卡照狀態文字寫出原因', async ({ page, mockBackend }) => {
    const reason = '找不到 NVIDIA 顯示卡，本機轉錄無法執行'
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send({ task_uuid: 'task-1', status_code: 'FAILED', status_text: reason, file_uid: request.file_uid })
        },
    })
    await openPage(page, PAGES.transcribe)

    await page.getByLabel('供應商').selectOption('local')
    await addAudio(page)
    await startTranscription(page)

    await expect(page.getByTestId('failure-notice').getByText(reason)).toBeVisible()
    await expect(page.getByText('1 個任務失敗')).toBeVisible()
})

test('上傳被拒絕時，檔案卡寫出伺服器說的原因（#24 門檻 4）', async ({ page, mockBackend }) => {
    const detail = '檔案是空的（0 位元組），請確認檔案沒有損壞'
    await mockBackend({ routes: { 'POST /upload': reply(400, { detail }) } })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('檔案沒有上傳成功')).toBeVisible()
    await expect(notice.getByText(`錯誤碼 UPLOAD_FAILED · ${detail}`)).toBeVisible()
})

const AUDIO_FORMATS = 'MP3、WAV、M4A、FLAC、AAC、AMR、3GA、OGG、OPUS、QTA'
const VIDEO_FORMATS = 'MP4、MOV、MKV、WebM、AVI、WMV、M4V、3GP、MPG、MPEG'
const SUPPORTED = `（音檔可以用 ${AUDIO_FORMATS}；影片可以用 ${VIDEO_FORMATS}）`

async function dropFiles(page, files) {
    const dropped = await page.evaluateHandle((items) => {
        const transfer = new DataTransfer()
        for (const { name, type } of items) transfer.items.add(new File(['錄音'], name, { type }))
        return transfer
    }, files)
    await page.locator('.ant-upload-drag .ant-upload-btn').dispatchEvent('drop', { dataTransfer: dropped })
}

test('上傳區照伺服器的清單列出音檔與影片格式、上限，說明影片只轉錄聲音（#258）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await expect(page.getByText(`音檔 ${AUDIO_FORMATS}，影片 ${VIDEO_FORMATS}（上限 2 GB）`)).toBeVisible()
    await expect(page.getByText('影片會先在這台電腦抽出聲音，只轉錄聲音，畫面不會送出')).toBeVisible()
    await expect(fileInput(page)).toHaveAttribute(
        'accept', '.mp3,.wav,.m4a,.flac,.aac,.amr,.awb,.3ga,.ogg,.oga,.opus,.qta,.mp4,.mov,.mkv,.webm,.avi,.wmv,.m4v,.3gp,.3gpp,.mpg,.mpeg')
})

test('影片可以直接加入並轉錄；瀏覽器沒給 MIME 類型也照副檔名收（#258）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.flac' } } })
    await openPage(page, PAGES.transcribe)

    await addFiles(page, [
        { name: 'meeting.mp4', mimeType: 'video/mp4', buffer: Buffer.from('ftypisom') },
        { name: 'interview.M4A', mimeType: '', buffer: Buffer.from('ftypM4A ') },
    ])
    await expect(page.getByText('meeting.mp4')).toBeVisible()
    await expect(page.getByText('interview.M4A')).toBeVisible()
    await startTranscription(page)

    await waitUntilDone(page, 2)
    expect(backend.requests.filter((r) => r.path === '/upload')).toHaveLength(2)
})

test('手機錄音用拖的、用選的都能加入並轉錄，副檔名大寫也收（#416）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'POST /upload': { filename: 'recording_1.flac' } } })
    await openPage(page, PAGES.transcribe)

    await dropFiles(page, [{ name: 'call.AMR' }, { name: 'memo.qta' }])
    await expect(page.getByText('memo.qta')).toBeVisible()
    await page.locator('input[type=file][multiple]').setInputFiles({ name: 'voice.opus', mimeType: '', buffer: Buffer.from('OggS') })
    await expect(page.getByText('voice.opus')).toBeVisible()
    await startTranscription(page)

    await waitUntilDone(page, 3)
    await expect(page.getByText('call.AMR')).toBeVisible()
})

test('一次加入的檔案有一個讀不了時，它的檔案卡寫出原因，其他檔案照樣轉錄（#416）', async ({ page, mockBackend }) => {
    const detail = '讀不出這個檔案的聲音：檔案可能損壞，或用了不支援的編碼。請確認檔案能正常播放；一直失敗的話請回報問題'
    await mockBackend({
        routes: {
            'POST /upload': ({ body }) => (body.includes('filename="wechat.amr"')
                ? reply(400, { detail }) : { filename: 'recording_1.flac' }),
        },
    })
    await openPage(page, PAGES.transcribe)

    await addFiles(page, ['call.amr', 'wechat.amr', 'memo.aac'].map(
        (name) => ({ name, mimeType: '', buffer: Buffer.from('#!AMR') })))
    await startTranscription(page)

    await waitUntilDone(page, 2)
    await expect(page.getByTestId('failure-notice')).toHaveCount(1)
    await expect(page.getByTestId('failure-notice').getByText(`錯誤碼 UPLOAD_FAILED · ${detail}`)).toBeVisible()
})

test('加入伺服器不收的格式時，當場說明不支援並列出可以用的格式', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await addFiles(page, {
        name: 'voice.wma', mimeType: 'audio/x-ms-wma', buffer: Buffer.from('ASF'),
    })

    await expect(page.getByText(`不支援這種格式：voice.wma${SUPPORTED}`)).toBeVisible()
    await expect(page.getByText('voice.wma', { exact: true })).toHaveCount(0)
})

test('拖進不收的格式時也說明原因，不會默默沒反應（#258）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await dropFiles(page, [{ name: 'slides.pdf', type: 'application/pdf' }])

    await expect(page.getByText(`不支援這種格式：slides.pdf${SUPPORTED}`)).toBeVisible()
})

test('超過伺服器的大小上限時，當場說明檔案太大（#258）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /upload/limits': { ...UPLOAD_LIMITS, max_bytes: 1024 ** 2 } } })
    await openPage(page, PAGES.transcribe)

    await addFiles(page, {
        name: 'long.wav', mimeType: 'audio/wav', buffer: Buffer.alloc(1.5 * 1024 ** 2),
    })

    await expect(page.getByText('檔案太大：long.wav（1.5 MB，上限 1 MB）')).toBeVisible()
    await expect(page.getByText('long.wav', { exact: true })).toHaveCount(0)
})

test('讀不到格式清單時照樣可以加入檔案，交給伺服器上傳時檢查（#258）', async ({ page, mockBackend }) => {
    const detail = `不支援這種檔案格式（.wma）。可以上傳的音檔：${AUDIO_FORMATS}；影片：${VIDEO_FORMATS}`
    await mockBackend({
        routes: { 'GET /upload/limits': reply(500, { detail: 'Internal Server Error' }), 'POST /upload': reply(400, { detail }) },
    })
    await openPage(page, PAGES.transcribe)

    await addFiles(page, {
        name: 'voice.wma', mimeType: 'audio/x-ms-wma', buffer: Buffer.from('ASF'),
    })
    await expect(page.getByText('voice.wma')).toBeVisible()
    await startTranscription(page)

    await expect(page.getByTestId('failure-notice').getByText(`錯誤碼 UPLOAD_FAILED · ${detail}`)).toBeVisible()
})

test('排在別的任務後面時，檔案卡顯示排隊中，輪到時接著顯示進度（#24 門檻 4）', async ({ page, mockBackend }) => {
    let start
    const started = new Promise((resolve) => { start = resolve })
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            const { queued, processing, completed } = transcriptionMessages(request)
            send(queued)
            await started
            send(processing)
            send(completed)
        },
    })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    await expect(page.getByRole('main').getByText(QUEUED_TEXT)).toBeVisible()
    start()
    await waitUntilDone(page)
})

test('送出一個檔案時的狀態：檔案卡寫上傳中，送出後還沒收到回應時是提交中，接著照後端的；按鈕寫處理中（#420）', async ({ page, mockBackend }) => {
    const uploaded = gate()
    const answered = gate()
    await mockBackend({
        routes: {
            'POST /upload': async () => {
                await uploaded.opened
                return { filename: 'meeting_1.wav' }
            },
        },
        transcribe: async (request, send) => {
            await answered.opened
            send(transcriptionMessages(request).queued)
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)

    await expect(page.getByText('上傳中', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '處理中' })).toBeDisabled()
    uploaded.open()
    await expect(page.getByText('提交中', { exact: true })).toBeVisible()
    answered.open()
    await expect(page.getByRole('main').getByText(QUEUED_TEXT, { exact: true })).toBeVisible()
})

test('伺服器還沒回應就關掉連線時，檔案卡顯示提交失敗，可以重新轉錄（#24 門檻 4）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send, close) => close(),
    })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('任務沒有送出')).toBeVisible()
    await expect(notice.getByText('錯誤碼 SUBMIT_FAILED · 伺服器還沒回應，連線就中斷了')).toBeVisible()
    await expect(page.getByText('1 個任務失敗')).toBeVisible()
    await expect(startButton(page)).toBeEnabled()
})

function gate() {
    let open
    const opened = new Promise((resolve) => { open = resolve })
    return { opened, open }
}

test('排隊中之後連線斷了：檔案卡寫出連線中斷，不再停在排隊中；接回之後接著顯示進度與結果（#280）', async ({ page, mockBackend }) => {
    let messages
    const reconnected = gate()
    const backend = await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send, close) => {
            messages = transcriptionMessages(request)
            send(messages.queued)
            close()
        },
        reattach: async (task, send) => {
            await reconnected.opened
            send(messages.queued)
            send(messages.processing)
            send(messages.completed)
        },
    })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('connection-notice')
    await expect(notice.getByText('和伺服器的連線中斷了')).toBeVisible()
    await expect(notice.getByText(/連線中斷不會停止任務，不必重新轉錄/)).toBeVisible()
    await expect(page.getByText('重新連線中', { exact: true })).toBeVisible()
    await expect(page.getByRole('main').getByText(QUEUED_TEXT)).toHaveCount(0)
    expect(backend.reattachments).toEqual([{ file_uid: messages.queued.file_uid, task_uuid: messages.queued.task_uuid }])

    reconnected.open()
    await waitUntilDone(page)
    await expect(notice).toHaveCount(0)
    await expect(page.getByText('1 個任務已完成')).toBeVisible()
})

test('斷線期間任務完成了：接回之後顯示結果，Result 頁看得到也下載得到（#280）', async ({ page, mockBackend }) => {
    let messages
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send, close) => {
            messages = transcriptionMessages(request)
            send(messages.queued)
            send(messages.processing)
            close()
        },
        reattach: async (task, send) => send(messages.completed),
    })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    await waitUntilDone(page)
    await expect(page.getByTestId('connection-notice')).toHaveCount(0)
    await expect(page.getByText('1 個任務已完成')).toBeVisible()

    await openResults(page)
    await expect(page.getByText('2 speaker(s)')).toBeVisible()
    await page.getByRole('button', { name: 'Download', exact: true }).hover()
    expect(await download(page, () => page.getByText('SRT (Subtitles)').click()))
        .toEqual({ filename: 'meeting.srt', text: TRANSCRIPTS.srt })
})

test('連不上伺服器時說明要重新開啟 Mimiji；重新開啟之後自動接回，任務沒做完就顯示要重新轉錄（#280）', async ({ page, mockBackend }) => {
    let messages
    const restarted = gate()
    let attempts = 0
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send, close) => {
            messages = transcriptionMessages(request)
            send(messages.queued)
            send(messages.processing)
            close()
        },
        reattach: async (task, send, close) => {
            attempts += 1
            if (attempts === 1) return close()
            await restarted.opened
            send({
                ...messages.processing,
                status_code: 'FAILED',
                status_text: '任務失敗: 應用程式在轉錄途中關閉或重新啟動了，任務沒有做完',
                error_code: 'INTERRUPTED',
                error_message: '應用程式在轉錄途中關閉或重新啟動了，任務沒有做完',
            })
        },
    })
    await openPage(page, PAGES.transcribe)

    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('connection-notice')
    await expect(notice.getByText('連不上伺服器，Mimiji 可能已經關閉')).toBeVisible()
    await expect(notice.getByText(/請重新開啟 Mimiji（免安裝版是 Mimiji.exe/)).toBeVisible()
    await expect(notice.getByRole('link', { name: PAGES.tasks.name })).toHaveAttribute('href', PAGES.tasks.path)
    await expect(notice.getByRole('link', { name: PAGES.history.name })).toHaveAttribute('href', PAGES.history.path)
    await expect(page.getByText('連不上伺服器', { exact: true })).toBeVisible()
    await expect(page.locator('.ant-tag', { hasText: '轉錄中' })).toHaveCount(0)

    restarted.open()
    const failure = page.getByTestId('failure-notice')
    await expect(failure.getByText('應用程式在處理途中關閉了')).toBeVisible()
    await expect(failure.getByText('任務沒有做完，重新轉錄一次即可。')).toBeVisible()
    await expect(notice).toHaveCount(0)
    await expect(page.getByText('1 個任務失敗')).toBeVisible()
})

test('整批沒有送出時，這批的檔案都標成失敗（#24 門檻 4）', async ({ page, mockBackend }) => {
    const uploads = []
    await mockBackend({
        routes: { 'POST /upload': () => ({ filename: `upload_${uploads.push(1)}.wav` }) },
        batch: async (request, send, close) => {
            send({
                client_id: request.batch_id, status_code: 'FAILED', status_text: SUBMISSION_FAILED_TEXT,
                error_code: 'SUBMIT_FAILED', error_message: null,
            })
            close()
        },
    })
    await startBatchOfTwo(page)

    await expect(page.getByTestId('failure-notice').getByText('任務沒有送出')).toHaveCount(2)
    await expect(page.getByText('錯誤碼 SUBMIT_FAILED', { exact: true })).toHaveCount(2)
    await expect(page.getByText('2 個任務失敗')).toBeVisible()
})

async function startBatchOfTwo(page) {
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')
    await page.getByLabel('處理模式').selectOption('batch')
    await addFiles(page, [AUDIO, audioFile('interview.wav')])
    await expect(page.getByText('interview.wav')).toBeVisible()
    await startTranscription(page)
}

test('送出批次時檔案卡的狀態：傳好的檔案寫已上傳，整批送出後還沒收到回應時是提交中（#420）', async ({ page, mockBackend }) => {
    const secondUploaded = gate()
    let uploads = 0
    await mockBackend({
        routes: {
            'POST /upload': async () => {
                uploads += 1
                if (uploads === 2) await secondUploaded.opened
                return { filename: `upload_${uploads}.wav` }
            },
        },
        batch: async () => {},
    })
    await startBatchOfTwo(page)

    await expect(page.getByText('已上傳', { exact: true })).toHaveCount(1)
    await expect(page.getByText('上傳中', { exact: true })).toHaveCount(1)
    secondUploaded.open()
    await expect(page.getByText('提交中', { exact: true })).toHaveCount(2)
})

const uploadProgress = (request) => request.files.map((file, index) => ({
    client_id: request.batch_id, batch_id: request.batch_id, task_uuid: `task-${file.file_uid}`,
    status_code: 'PROCESSING',
    status_text: `上傳到 Gemini 中 ${index + 1}/${request.files.length}`,
    file_uid: file.file_uid,
}))

test('批次送出後連線斷了：檔案卡寫出連線中斷，不再停在原本的進度；接回之後改成批次等待（#286）', async ({ page, mockBackend }) => {
    let submitted
    const reconnected = gate()
    const backend = await mockBackend({
        routes: {
            'POST /upload': { filename: 'upload.wav' },
            'GET /batch/tasks': () => (submitted ? [{
                batch_id: submitted.batch_id, status: 'POLLING', file_count: 2, is_alive: true,
                created_at: null, elapsed_seconds: 0, files: [], session_id: submitted.session_id, recoverable: false,
            }] : []),
        },
        batch: async (request, send, close) => {
            submitted = request
            uploadProgress(request).forEach(send)
            close()
        },
        batchReattach: async (batchId, send) => {
            await reconnected.opened
            send({ client_id: batchId, status_code: 'PROCESSING', status_text: '處理中' })
            send({
                client_id: batchId, batch_id: batchId, task_uuid: 'run-1', status_code: 'BATCH_SUBMITTED',
                status_text: '等待批次結果',
            })
        },
    })
    await startBatchOfTwo(page)

    const notices = page.getByTestId('connection-notice')
    await expect(notices.getByText('和伺服器的連線中斷了')).toHaveCount(2)
    await expect(notices.getByText(/連線中斷不會停止任務，不必重新轉錄/)).toHaveCount(2)
    await expect(page.getByText('重新連線中', { exact: true })).toHaveCount(2)
    await expect(page.getByText(/上傳到 Gemini 中/)).toHaveCount(0)
    expect(backend.batchReattachments).toEqual([submitted.batch_id])

    reconnected.open()
    await expect(page.getByText('等待批次結果', { exact: true })).toHaveCount(2)
    await expect(notices).toHaveCount(0)
    await expect(page.getByText(/批次已送出，可繼續其他操作/)).toBeVisible()
})

test('還沒派送就斷線的批次，不會被當成已經送出或已經完成（#286）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'POST /upload': { filename: 'upload.wav' } },
        batch: async (request, send, close) => close(),
        batchReattach: async (batchId, send) => send({
            client_id: batchId, status_code: 'FAILED',
            status_text: '批次沒有送出: 伺服器上沒有這個批次，批次沒有送出：可能是送出時連線就中斷了，或應用程式關閉了',
            error_code: 'SUBMIT_FAILED',
            error_message: '伺服器上沒有這個批次，批次沒有送出：可能是送出時連線就中斷了，或應用程式關閉了',
        }),
    })
    await startBatchOfTwo(page)

    await expect(page.getByTestId('failure-notice').getByText('任務沒有送出')).toHaveCount(2)
    await expect(page.getByText(/^錯誤碼 SUBMIT_FAILED · 伺服器上沒有這個批次/)).toHaveCount(2)
    await expect(page.getByText('2 個任務失敗')).toBeVisible()
    await expect(page.getByText(/批次已送出|等待批次結果|^完成/)).toHaveCount(0)
    expect(backend.batchReattachments).toHaveLength(1)
})

test('批次上傳時連不上伺服器：說明要重新開啟 Mimiji；重新開啟之後自動接回，沒送出的檔案標成失敗（#286）', async ({ page, mockBackend }) => {
    const restarted = gate()
    let submitted
    let attempts = 0
    await mockBackend({
        routes: { 'POST /upload': { filename: 'upload.wav' } },
        batch: async (request, send, close) => {
            submitted = request
            uploadProgress(request).forEach(send)
            close()
        },
        batchReattach: async (batchId, send, close) => {
            attempts += 1
            if (attempts === 1) return close()
            await restarted.opened
            for (const progress of uploadProgress(submitted)) {
                send({
                    ...progress, status_code: 'FAILED', status_text: '任務失敗: 上傳時服務停止了，批次沒有送出',
                    error_code: 'INTERRUPTED', error_message: '上傳時服務停止了，批次沒有送出',
                })
            }
        },
    })
    await startBatchOfTwo(page)

    const notices = page.getByTestId('connection-notice')
    await expect(notices.getByText('連不上伺服器，Mimiji 可能已經關閉')).toHaveCount(2)
    await expect(notices.getByText(/請重新開啟 Mimiji（免安裝版是 Mimiji.exe/)).toHaveCount(2)
    await expect(notices.first().getByRole('link', { name: PAGES.tasks.name })).toHaveAttribute('href', PAGES.tasks.path)
    await expect(page.getByText('連不上伺服器', { exact: true })).toHaveCount(2)

    restarted.open()
    const failures = page.getByTestId('failure-notice')
    await expect(failures.getByText('應用程式在處理途中關閉了')).toHaveCount(2)
    await expect(page.getByText(/上傳時服務停止了，批次沒有送出/)).toHaveCount(2)
    await expect(notices).toHaveCount(0)
    await expect(page.getByText('2 個任務失敗')).toBeVisible()
})

const NO_GPU = '這台電腦沒有可用的 NVIDIA 顯卡，記憶體也不夠用 CPU 轉錄（需要約 16 GB，Windows 看得到的只有 7.8 GB），本機轉錄不能用，可以改用 Gemini'
const CPU_WITHOUT_MEMORY = {
    ...CPU_DEVICE, label: 'CPU｜Intel Core i5-8250U', available: false,
    unavailable_reason: '記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB',
}

test('顯卡和 CPU 都用不了時仍預設本機：說明原因、停用 Start，按「改用 Gemini」才切換並記住（#11 Q1、#402 Q17）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({
                ready: false, reason: 'no_gpu', message: NO_GPU, devices: [CPU_WITHOUT_MEMORY], default_device: null,
            }),
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByLabel('供應商')).toHaveValue('local')
    await expect(page.getByText(NO_GPU)).toBeVisible()
    await expect(page.getByRole('option', { name: 'CPU｜Intel Core i5-8250U（記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB）' }))
        .toBeDisabled()
    await expect(startButton(page)).toBeDisabled()
    expect(backend.requests.find((r) => r.path === '/setting/local-models/readiness').query)
        .toEqual({ model: 'moss-align' })

    await page.getByRole('button', { name: '改用 Gemini' }).click()

    await expect(page.getByLabel('供應商')).toHaveValue('google')
    await expect(page.getByText(NO_GPU)).toHaveCount(0)
    await expect(page.getByText(/音檔、提示詞與使用者文稿會上傳到 Google/)).toBeVisible()
    await expect(startButton(page)).toBeEnabled()

    await page.reload()
    await expect(page.getByLabel('供應商')).toHaveValue('google')
})

test('選的本機模型缺模型權重時，停用 Start 並指向設定頁', async ({ page, mockBackend }) => {
    const message = '本機模型權重尚未下載完成，請至設定頁下載（缺少: OpenMOSS-Team/MOSS-Transcribe-Diarize）'
    await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({ ready: false, reason: 'missing_weights', message }) },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByText(message)).toBeVisible()
    await expect(startButton(page)).toBeDisabled()
    await expect(page.getByRole('button', { name: '改用 Gemini' })).toHaveCount(0)

    await page.getByRole('link', { name: `到${PAGES.settings.name}頁下載` }).click()
    await expect(page).toHaveURL(PAGES.settings.path)
})

const weightsStatus = (downloaded) => ({
    standalone: true, devices: [GPU_DEVICE, CPU_DEVICE], default_device: GPU_DEVICE.id, local_problem: null,
    hf_home: 'data/models/hf_cache', default_model: 'moss-align', required_size_gb: 3.7, optional_size_gb: 20.8,
    models: [{
        repo_id: 'OpenMOSS-Team/MOSS-Transcribe-Diarize', downloaded, required: true, used_by: ['moss-align'],
        license: 'apache-2.0', model_card_url: 'https://huggingface.co/OpenMOSS-Team/MOSS-Transcribe-Diarize',
    }],
    all_downloaded: downloaded, optional_downloaded: true,
    download: {
        state: downloaded ? 'completed' : 'idle', target: null, repo_index: 0, repo_count: 1, current_repo: null,
        downloaded_bytes: null, total_bytes: null, error: null,
    },
})

const readinessRequests = (backend) => backend.requests.filter((r) => r.path === '/setting/local-models/readiness')

test('缺模型權重：到設定頁下載完，從分頁回到轉錄頁（不重新整理），訊息消失、可以按 Start', async ({ page, mockBackend }) => {
    const message = '本機模型權重尚未下載完成，請至設定頁下載（缺少: OpenMOSS-Team/MOSS-Transcribe-Diarize）'
    const machine = { downloaded: false }
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': () => (machine.downloaded
                ? readiness({}) : readiness({ ready: false, reason: 'missing_weights', message })),
            'GET /setting/local-models/status': () => weightsStatus(machine.downloaded),
            'POST /setting/local-models/download': () => {
                machine.downloaded = true
                return { started: true, repos: ['OpenMOSS-Team/MOSS-Transcribe-Diarize'] }
            },
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await expect(page.getByText(message)).toBeVisible()
    await expect(startButton(page)).toBeDisabled()

    await page.getByRole('link', { name: `到${PAGES.settings.name}頁下載` }).click()
    await page.getByRole('button', { name: /下載模型權重/ }).click()
    await expect(page.getByRole('button', { name: /下載模型權重/ })).toHaveCount(0)
    await switchPage(page, PAGES.transcribe)

    await expect(page.getByText(message)).toHaveCount(0)
    await expect(startButton(page)).toBeEnabled()
    expect(readinessRequests(backend)).toHaveLength(2)
})

test('回到轉錄頁重問時，回答之前照舊列出裝置，選好的裝置不變', async ({ page, mockBackend }) => {
    const later = gate()
    const intel = {
        id: 'display-1', kind: 'gpu', label: '顯卡｜Intel UHD Graphics 770', available: false,
        unavailable_reason: '不支援：本機只能用 NVIDIA 顯卡', vram_notice: null,
    }
    let asked = 0
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': async () => {
                asked += 1
                if (asked === 1) return readiness({})
                await later.opened
                return readiness({ devices: [GPU_DEVICE, CPU_DEVICE, intel] })
            },
        },
    })
    await openPage(page, PAGES.transcribe)
    const device = page.getByLabel('裝置')
    await device.selectOption('cpu')

    await switchPage(page, PAGES.settings)
    await expect(page).toHaveURL(PAGES.settings.path)
    await switchPage(page, PAGES.transcribe)

    await expect.poll(() => asked).toBe(2)
    await expect(device).toHaveValue('cpu')
    await expect(device.getByRole('option')).toHaveText([GPU_DEVICE.label, CPU_DEVICE.label])

    later.open()
    await expect(device.getByRole('option')).toHaveCount(3)
    await expect(device).toHaveValue('cpu')
    expect(readinessRequests(backend)).toHaveLength(2)
})

test('第一次問不到（伺服器還沒準備好）時，回到轉錄頁會再問', async ({ page, mockBackend }) => {
    let asked = 0
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': () => {
                asked += 1
                return asked === 1 ? reply(503, { detail: '伺服器還沒準備好' }) : readiness({})
            },
        },
    })
    await openPage(page, PAGES.transcribe)
    await expect.poll(() => asked).toBe(1)
    await expect(page.getByLabel('裝置')).toHaveCount(0)

    await switchPage(page, PAGES.settings)
    await expect(page).toHaveURL(PAGES.settings.path)
    await switchPage(page, PAGES.transcribe)

    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
})

test('顯卡記憶體低於最低需求只提示，照樣可以按 Start；改選 CPU 時不提示（#11 Q2、#406）', async ({ page, mockBackend }) => {
    const notice = '顯卡記憶體 8 GB 沒有測過（建議 16 GB、至少 12 GB）。長音檔會切成約 26 分鐘一段，各段的說話者編號比較容易對不上'
    const small = { ...GPU_DEVICE, label: '顯卡｜NVIDIA GeForce RTX 4060（8 GB）', vram_notice: notice }
    await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({ devices: [small, CPU_DEVICE], default_device: small.id }) },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByText(notice)).toBeVisible()
    await expect(startButton(page)).toBeEnabled()

    await page.getByLabel('裝置').selectOption('cpu')
    await expect(page.getByText(notice)).toHaveCount(0)
})

test('有顯卡的電腦：選本機時模型旁邊列出顯卡與 CPU，預選顯卡，送出的請求帶它（#406）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({}), 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: (request, send) => send(transcriptionMessages(request).completed),
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    const device = page.getByLabel('裝置')
    await expect(device).toHaveValue(GPU_DEVICE.id)
    await expect(device.getByRole('option')).toHaveText([GPU_DEVICE.label, CPU_DEVICE.label])
    await startTranscription(page)

    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ provider: 'local', device: GPU_DEVICE.id })])
})

test('沒有可用的顯卡：選單只有 CPU 並預選它，可以按 Start，送出的請求帶 CPU（#406）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({ devices: [CPU_DEVICE], default_device: 'cpu' }),
            'POST /upload': { filename: 'meeting_1.wav' },
        },
        transcribe: (request, send) => send(transcriptionMessages(request).completed),
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByLabel('裝置')).toHaveValue('cpu')
    await expect(page.getByLabel('裝置').getByRole('option')).toHaveText([CPU_DEVICE.label])
    await startTranscription(page)

    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ device: 'cpu' })])
})

test('好幾張顯卡的電腦：每張顯卡一列，CPU 之後列出停用的內顯並寫原因（#407）', async ({ page, mockBackend }) => {
    const big = { ...GPU_DEVICE, id: 'GPU-5e1c0e6c', label: '顯卡｜NVIDIA GeForce RTX 4090（24 GB）' }
    const intel = {
        id: 'display-1', kind: 'gpu', label: '顯卡｜Intel UHD Graphics 770', available: false,
        unavailable_reason: '不支援：本機只能用 NVIDIA 顯卡', vram_notice: null,
    }
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({
                devices: [big, GPU_DEVICE, CPU_DEVICE, intel], default_device: big.id,
            }),
        },
    })
    await openPage(page, PAGES.transcribe)

    const device = page.getByLabel('裝置')
    await expect(device).toHaveValue(big.id)
    await expect(device.getByRole('option')).toHaveText([
        big.label, GPU_DEVICE.label, CPU_DEVICE.label, '顯卡｜Intel UHD Graphics 770（不支援：本機只能用 NVIDIA 顯卡）'])
    await expect(device.getByRole('option', { name: /Intel UHD Graphics 770/ })).toBeDisabled()
    expect((await device.boundingBox()).width).toBeLessThanOrEqual(360)
})

const INTEL_GRAPHICS = {
    id: 'display-1', kind: 'gpu', label: '顯卡｜Intel Iris Xe Graphics', available: false,
    unavailable_reason: '不支援：本機只能用 NVIDIA 顯卡', vram_notice: null,
}

async function edges(locator) {
    const box = await locator.boundingBox()
    return { left: box.x, right: box.x + box.width, top: box.y, bottom: box.y + box.height }
}

test('視窗窄（640）時，裝置選單的右緣在卡片內：選著名稱很長的顯卡，還有停用的內顯（#402）', async ({ page, mockBackend }) => {
    await page.setViewportSize({ width: 640, height: 900 })
    const laptopGpu = { ...GPU_DEVICE, id: 'GPU-2000ada', label: '顯卡｜NVIDIA RTX 2000 Ada Generation Laptop GPU（8 GB）' }
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({
                devices: [laptopGpu, CPU_DEVICE, INTEL_GRAPHICS], default_device: laptopGpu.id,
            }),
        },
    })
    await openPage(page, PAGES.transcribe)

    const device = page.getByLabel('裝置')
    await expect(device).toHaveValue(laptopGpu.id)
    const card = page.locator('.ant-card').filter({ has: device })
    expect((await edges(device)).right).toBeLessThanOrEqual((await edges(card)).right)
})

function widthWithOnly(select, label) {
    return select.evaluate((element, text) => {
        const alone = element.cloneNode(false)
        alone.removeAttribute('aria-label')
        Object.assign(alone.style, { maxWidth: 'none', position: 'absolute', visibility: 'hidden' })
        alone.append(new Option(text))
        element.parentElement.append(alone)
        const width = alone.getBoundingClientRect().width
        alone.remove()
        return width
    }, label)
}

test('1280 寬、沒有顯卡的筆電：裝置選單只有選著的 CPU 那麼寬，「編輯參數」「測試 API」和其他選單在同一行（#402）', async ({ page, mockBackend }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    const laptopCpu = { ...CPU_DEVICE, label: 'CPU｜Intel Core i5-1135G7' }
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({
                devices: [laptopCpu, INTEL_GRAPHICS], default_device: 'cpu',
            }),
        },
    })
    await openPage(page, PAGES.transcribe)
    // Windows 上的選單本來就用 Arial；CI 在 Linux 上跑，系統的字型比較寬，
    // 所以固定成 Arial（Linux 上是同寬的 Liberation Sans）
    await page.addStyleTag({ content: "* { font-family: Arial, 'Liberation Sans', sans-serif !important; }" })

    const device = page.getByLabel('裝置')
    await expect(device).toHaveValue('cpu')
    expect((await edges(device)).right - (await edges(device)).left).toBeCloseTo(await widthWithOnly(device, laptopCpu.label), 0)
    const provider = await edges(page.getByLabel('供應商'))
    for (const name of ['編輯參數', '測試 API']) {
        const button = await edges(page.getByRole('button', { name }))
        expect(button.top).toBeLessThan(provider.bottom)
        expect(button.bottom).toBeGreaterThan(provider.top)
    }
})

test('1280 寬、有顯卡也有內顯的電腦：選著的顯卡名稱完整看得到，按鈕可以換到第二行（#402）', async ({ page, mockBackend }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({ devices: [GPU_DEVICE, CPU_DEVICE, INTEL_GRAPHICS] }),
        },
    })
    await openPage(page, PAGES.transcribe)

    const device = page.getByLabel('裝置')
    await expect(device).toHaveValue(GPU_DEVICE.id)
    expect((await edges(device)).right - (await edges(device)).left)
        .toBeGreaterThanOrEqual(await widthWithOnly(device, GPU_DEVICE.label) - 0.5)
})

test('就緒檢查還沒回來就按 Start：送出的請求帶記住的裝置，不照偵測的預設（#407）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': () => new Promise(() => {}),
            'POST /upload': { filename: 'meeting_1.wav' },
        },
        transcribe: (request, send) => send(transcriptionMessages(request).completed),
    })
    // eslint-disable-next-line no-restricted-syntax -- 測試先放使用者改選過的裝置識別 cpu，不是金鑰
    await page.addInitScript(() => localStorage.setItem('ai_translate_last_device', '"cpu"'))
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await startTranscription(page)

    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ provider: 'local', device: 'cpu' })])
})

test('改選的裝置會記住；記住的裝置跑不了時改回偵測的結果（#402 Q17）', async ({ page, mockBackend }) => {
    const answer = { current: readiness({}) }
    await mockBackend({ routes: { 'GET /setting/local-models/readiness': () => answer.current } })
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_device'))).toBeNull()

    await page.getByLabel('裝置').selectOption('cpu')
    await page.reload()
    await expect(page.getByLabel('裝置')).toHaveValue('cpu')

    answer.current = readiness({ devices: [GPU_DEVICE, CPU_WITHOUT_MEMORY] })
    await page.reload()
    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
    expect(await page.evaluate(() => localStorage.getItem('ai_translate_last_device'))).toBe('"cpu"')
})

test('Docker 模式不列裝置選單，送出的請求不帶裝置（#402 Q14）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: (request, send) => send(transcriptionMessages(request).completed),
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByLabel('供應商')).toHaveValue('local')
    await expect(page.getByLabel('裝置')).toHaveCount(0)
    await startTranscription(page)

    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([expect.objectContaining({ device: null })])
})

test('Docker 模式的任務因為顯卡不支援而失敗：下一步不提「裝置」選單，有別的能用的裝置才改選，沒有就改用 Gemini（#402 Q14）', async ({ page, mockBackend }) => {
    const detail = '目前的 PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980），本機轉錄不能用，可以改用 Gemini'
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send({
                task_uuid: 'task-1', status_code: 'FAILED', status_text: `任務失敗: ${detail}`,
                file_uid: request.file_uid, error_code: 'LOCAL_UNSUPPORTED_GPU', error_message: detail,
            })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await expect(page.getByLabel('裝置')).toHaveCount(0)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('目前的版本不支援這張顯卡')).toBeVisible()
    await expect(notice.getByText('有別的能用的裝置時可以改選（CPU 比較慢），沒有的話請改用 Gemini 轉錄。')).toBeVisible()
    await expect(notice.getByText(/選單/)).toHaveCount(0)
})

const CPU_IS_SLOWER = /^CPU 比顯卡慢很多。$/
const NO_GPU_USES_CPU = /^這台電腦沒有可用的 NVIDIA 顯卡，本機會用 CPU 轉錄，比顯卡慢很多。$/

test('有顯卡的電腦改選 CPU：寫出 CPU 比顯卡慢很多，不放「改用 Gemini」；選回顯卡就不顯示（#410、#402 Q11）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /setting/local-models/readiness': readiness({}) } })
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
    await expect(page.getByText(CPU_IS_SLOWER)).toHaveCount(0)

    await page.getByLabel('裝置').selectOption('cpu')
    await expect(page.getByText(CPU_IS_SLOWER)).toBeVisible()
    await expect(page.getByRole('button', { name: '改用 Gemini' })).toHaveCount(0)

    await page.getByLabel('裝置').selectOption(GPU_DEVICE.id)
    await expect(page.getByText(CPU_IS_SLOWER)).toHaveCount(0)
})

test('沒有可用顯卡的電腦：預選 CPU，寫出這台電腦沒有可用的 NVIDIA 顯卡、本機用 CPU 轉錄（#410、#402 Q11）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({ devices: [CPU_DEVICE], default_device: 'cpu' }) },
    })
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('裝置')).toHaveValue('cpu')
    await expect(page.getByText(NO_GPU_USES_CPU)).toBeVisible()
    await expect(page.getByRole('button', { name: '改用 Gemini' })).toHaveCount(0)
})

const ON_BATTERY = '正在用電池：CPU 轉錄很耗電，也會變慢，建議接上電源。'

test('正在用電池時建議接上電源；接上電源之後不必重新整理，提示自己消失（#410、#402 Q11）', async ({ page, mockBackend }) => {
    await page.clock.install()
    const power = { current: { on_battery: true } }
    await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({ devices: [CPU_DEVICE], default_device: 'cpu' }),
            'GET /setting/local-models/power': () => power.current,
        },
    })
    await openPage(page, PAGES.transcribe)

    await expect(page.getByText(NO_GPU_USES_CPU)).toBeVisible()
    await expect(page.getByText(ON_BATTERY)).toBeVisible()

    power.current = { on_battery: false }
    await page.clock.runFor(10_000)

    await expect(page.getByText(ON_BATTERY)).toHaveCount(0)
    await expect(page.getByText(NO_GPU_USES_CPU)).toBeVisible()
})

test('分頁看不到時不問電源狀態，切回分頁時馬上問（#410）', async ({ page, mockBackend }) => {
    const start = new Date('2026-12-22T09:00:00+08:00')
    await page.clock.install({ time: start })
    const power = { current: { on_battery: true } }
    const backend = await mockBackend({
        routes: {
            'GET /setting/local-models/readiness': readiness({ devices: [CPU_DEVICE], default_device: 'cpu' }),
            'GET /setting/local-models/power': () => power.current,
        },
    })
    const asked = () => backend.requests.filter((request) => request.path === '/setting/local-models/power').length
    await openPage(page, PAGES.transcribe)
    await expect(page.getByText(ON_BATTERY)).toBeVisible()

    await showTab(page, false)
    const asks = asked()
    power.current = { on_battery: false }
    await page.clock.runFor(60_000)
    expect(asked()).toBe(asks)

    await page.clock.pauseAt(new Date(start.getTime() + 24 * 3600_000))
    await showTab(page, true)

    await expect(page.getByText(ON_BATTERY)).toHaveCount(0)
    expect(asked()).toBe(asks + 1)
})

test('用顯卡轉到一半，顯卡記憶體被別的程式佔走：下一步建議關掉那些程式，或改用 CPU（比較慢）、Gemini（#402 Q13、Q18）', async ({ page, mockBackend }) => {
    const detail = 'CUDA out of memory. Tried to allocate 2.00 GiB. GPU 0 has a total capacity of 15.99 GiB of which 1.12 GiB is free.'
    await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({}), 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send({
                task_uuid: 'task-1', status_code: 'FAILED', status_text: `任務失敗: ${detail}`,
                file_uid: request.file_uid, error_code: 'LOCAL_OUT_OF_MEMORY', error_message: detail,
            })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('顯卡的記憶體不夠')).toBeVisible()
    await expect(notice.getByText('關掉其他正在用顯卡的程式再重新轉錄，或改用 CPU（比較慢）、Gemini。')).toBeVisible()
    await expect(page.getByText('1 個任務失敗')).toBeVisible()
})

test('用顯卡轉錄時配置不到這台電腦的記憶體：原因與下一步不說是用 CPU 的問題（#402 Q9）', async ({ page, mockBackend }) => {
    const detail = 'DefaultCPUAllocator: not enough memory: you tried to allocate 2147483648 bytes.'
    await mockBackend({
        routes: { 'GET /setting/local-models/readiness': readiness({}), 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send({
                task_uuid: 'task-1', status_code: 'FAILED', status_text: `任務失敗: ${detail}`,
                file_uid: request.file_uid, error_code: 'LOCAL_NOT_ENOUGH_MEMORY', error_message: detail,
            })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await expect(page.getByLabel('裝置')).toHaveValue(GPU_DEVICE.id)
    await startTranscription(page)

    const notice = page.getByTestId('failure-notice')
    await expect(notice.getByText('這台電腦的記憶體不夠')).toBeVisible()
    await expect(notice.getByText(
        '關掉其他程式再重新轉錄。選 CPU 時，這台電腦的記憶體總量不夠的話（細節寫在下面），請改用顯卡或 Gemini。')).toBeVisible()
    await expect(notice.getByText(/用 CPU 轉錄/)).toHaveCount(0)
})

const LOW_MEMORY = '其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點'
const CPU_ONLY = { 'GET /setting/local-models/readiness': readiness({ devices: [CPU_DEVICE], default_device: 'cpu' }) }

function cpuProgress(request, status_text, notice = null) {
    const { processing } = transcriptionMessages(request)
    return { ...processing, status_text, progress_notice: notice }
}

test('用 CPU 轉錄、可用的記憶體不夠時：檔案卡下方寫出提示，不被下一則進度蓋掉；下一段夠了就不再顯示（#409、#402 Q20）', async ({ page, mockBackend }) => {
    const step = [gate(), gate(), gate()]
    await mockBackend({
        routes: { ...CPU_ONLY, 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send(cpuProgress(request, '轉錄中', LOW_MEMORY))
            await step[0].opened
            send(cpuProgress(request, '轉錄中 2/5 分鐘', LOW_MEMORY))
            await step[1].opened
            send(cpuProgress(request, '準備音檔中'))
            await step[2].opened
            send(transcriptionMessages(request).completed)
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('progress-notice')
    await expect(notice).toHaveText(LOW_MEMORY)
    step[0].open()
    await expect(page.getByText('轉錄中 2/5 分鐘', { exact: true })).toBeVisible()
    await expect(notice).toHaveText(LOW_MEMORY)
    step[1].open()
    await expect(page.getByText('準備音檔中', { exact: true })).toBeVisible()
    await expect(notice).toHaveCount(0)
    step[2].open()
    await waitUntilDone(page)
})

test('長檔案分段轉錄時，檔案卡寫整個檔案的百分比，不寫這一段的分鐘數；別的階段照原本的字（#427）', async ({ page, mockBackend }) => {
    const step = [gate(), gate(), gate()]
    const at = (request, status_text, progress_seconds) => (
        { ...transcriptionMessages(request).processing, status_text, progress_seconds, progress_total_seconds: 3600 })
    await mockBackend({
        routes: { 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send(at(request, '轉錄中 14/15 分鐘', 870))
            await step[0].opened
            send(at(request, '強制對齊中 3/40', 870))
            await step[1].opened
            send(at(request, '轉錄中 0/15 分鐘', 936))
            await step[2].opened
            send(transcriptionMessages(request).completed)
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)

    await expect(page.getByText('轉錄中 24%', { exact: true })).toBeVisible()
    step[0].open()
    await expect(page.getByText('強制對齊中 3/40', { exact: true })).toBeVisible()
    step[1].open()
    await expect(page.getByText('轉錄中 26%', { exact: true })).toBeVisible()
    step[2].open()
    await waitUntilDone(page)
})

test('檔案卡比較窄時，記憶體的提示換行，不超出卡片（#409）', async ({ page, mockBackend }) => {
    await page.setViewportSize({ width: 640, height: 900 })
    await mockBackend({
        routes: { ...CPU_ONLY, 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: (request, send) => send(cpuProgress(request, '轉錄中 2/5 分鐘', LOW_MEMORY)),
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)

    const notice = page.getByTestId('progress-notice')
    await expect(notice).toHaveText(LOW_MEMORY)
    expect(await notice.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
})

test('帶著記憶體的提示時連線斷了：接回之後提示還在，不必等下一則進度（#409、#402 Q20）', async ({ page, mockBackend }) => {
    const disconnecting = gate()
    const reconnected = gate()
    await mockBackend({
        routes: { ...CPU_ONLY, 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send, close) => {
            send(cpuProgress(request, '轉錄中 1/5 分鐘', LOW_MEMORY))
            await disconnecting.opened
            close()
        },
        reattach: async (task, send) => {
            await reconnected.opened
            send({
                client_id: task.file_uid, file_uid: task.file_uid, task_uuid: task.task_uuid,
                status_code: 'PROCESSING', status_text: '處理中',
            })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.getByTestId('progress-notice')).toHaveText(LOW_MEMORY)

    disconnecting.open()
    await expect(page.getByTestId('connection-notice')).toBeVisible()
    reconnected.open()

    await expect(page.locator('.ant-tag', { hasText: /^處理中$/ })).toBeVisible()
    await expect(page.getByTestId('connection-notice')).toHaveCount(0)
    await expect(page.getByTestId('progress-notice')).toHaveText(LOW_MEMORY)
})

test('帶著記憶體的提示時任務失敗：提示消失，只留失敗的原因（#409）', async ({ page, mockBackend }) => {
    const detail = 'DefaultCPUAllocator: not enough memory: you tried to allocate 1073741824 bytes.'
    const failing = gate()
    await mockBackend({
        routes: { ...CPU_ONLY, 'POST /upload': { filename: 'meeting_1.wav' } },
        transcribe: async (request, send) => {
            send(cpuProgress(request, '轉錄中 1/5 分鐘', LOW_MEMORY))
            await failing.opened
            send({
                task_uuid: `task-${request.file_uid}`, status_code: 'FAILED', status_text: `任務失敗: ${detail}`,
                file_uid: request.file_uid, error_code: 'LOCAL_NOT_ENOUGH_MEMORY', error_message: detail,
            })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.getByTestId('progress-notice')).toHaveText(LOW_MEMORY)

    failing.open()
    await expect(page.getByTestId('failure-notice').getByText('這台電腦的記憶體不夠')).toBeVisible()
    await expect(page.getByTestId('progress-notice')).toHaveCount(0)
})

async function cancelOnCard(page) {
    await page.getByRole('button', { name: '取消任務' }).click()
    const confirm = page.locator('.ant-popconfirm').filter({ visible: true })
    await expect(confirm).toContainText('確定取消此任務？')
    await page.mouse.move(0, 0)
    await expect(page.getByRole('tooltip', { name: '取消任務' })).toHaveCount(0)
    // antd 在兩個中文字的按鈕中間補空格
    await confirm.getByRole('button', { name: /^確\s?定$/ }).click()
}

test('取消時檔案卡的狀態：等回應時是取消中，請求失敗就改回處理中，取消了是已取消（#420）', async ({ page, mockBackend }) => {
    const answers = [gate(), gate()]
    const cancelled = gate()
    let attempts = 0
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'meeting_1.wav' },
            'POST /transcription/:file_uid/cancel': async ({ params }) => {
                attempts += 1
                const attempt = attempts
                await answers[attempt - 1].opened
                if (attempt === 1) return reply(500, { detail: '伺服器出錯了' })
                cancelled.open()
                return { file_uid: params.file_uid, cancelled: true }
            },
        },
        transcribe: async (request, send) => {
            const { processing } = transcriptionMessages(request)
            send(processing)
            await cancelled.opened
            send({ ...processing, status_code: 'CANCELLED', status_text: '已取消' })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.locator('.ant-tag', { hasText: /^轉錄中$/ })).toBeVisible()

    await cancelOnCard(page)
    await expect(page.getByText('取消中', { exact: true })).toBeVisible()
    answers[0].open()
    await expect(page.getByText('取消失敗: 伺服器出錯了')).toBeVisible()
    await expect(page.locator('.ant-tag', { hasText: /^處理中$/ })).toBeVisible()

    await cancelOnCard(page)
    await expect(page.getByText('取消中', { exact: true })).toBeVisible()
    answers[1].open()
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()
})

test('帶著記憶體的提示時按取消：提示消失，不留在已取消的檔案卡上（#409）', async ({ page, mockBackend }) => {
    const cancelled = gate()
    await mockBackend({
        routes: {
            ...CPU_ONLY,
            'POST /upload': { filename: 'meeting_1.wav' },
            'POST /transcription/:file_uid/cancel': ({ params }) => {
                cancelled.open()
                return { file_uid: params.file_uid, cancelled: true }
            },
        },
        transcribe: async (request, send) => {
            send(cpuProgress(request, '轉錄中 1/5 分鐘', LOW_MEMORY))
            await cancelled.opened
            send({ task_uuid: `task-${request.file_uid}`, status_code: 'CANCELLED', status_text: '已取消', file_uid: request.file_uid })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.getByTestId('progress-notice')).toHaveText(LOW_MEMORY)

    await cancelOnCard(page)
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()
    await expect(page.getByTestId('progress-notice')).toHaveCount(0)
})

async function cancelBeforeTheTaskStops(page, mockBackend, { transcribe, ...options } = {}) {
    const uploaded = gate()
    let oldTask = null
    let uploads = 0
    let cancels = 0
    await mockBackend({
        ...options,
        routes: {
            'POST /upload': async () => {
                uploads += 1
                if (uploads > 1) await uploaded.opened
                return { filename: `upload_${uploads}.wav` }
            },
            'POST /transcription/:file_uid/cancel': ({ params }) => {
                cancels += 1
                if (cancels > 1) return { file_uid: params.file_uid, cancelled: false, reason: 'not-started' }
                oldTask('CANCELLED', '已取消')
                return { file_uid: params.file_uid, cancelled: true }
            },
        },
        transcribe: async (request, send) => {
            if (oldTask) return transcribe(request, send)
            oldTask = (status_code, status_text) => send({
                task_uuid: 'task-old', file_uid: request.file_uid, status_code, status_text,
            })
            oldTask('PROCESSING', '轉錄中')
        },
    })
    await openPage(page, PAGES.transcribe)
    if (options.batch) await page.getByLabel('供應商').selectOption('google')
    await addAudio(page)
    await startTranscription(page)
    await expect(page.locator('.ant-tag', { hasText: /^轉錄中$/ })).toBeVisible()
    await cancelOnCard(page)
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()
    return {
        uploaded,
        oldTaskStops: () => {
            oldTask('PROCESSING', '轉錄中 2/5 分鐘')
            oldTask('CANCELLED', '已取消')
        },
    }
}

test('取消之後馬上重新轉錄，新的音檔還在上傳時舊任務才停下來：檔案卡照樣上傳、轉錄這一次的（#428）', async ({ page, mockBackend }) => {
    const finished = gate()
    const { oldTaskStops, uploaded } = await cancelBeforeTheTaskStops(page, mockBackend, {
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            send({ ...processing, status_text: '轉錄中 1/5 分鐘' })
            await finished.opened
            send(completed)
        },
    })

    await startTranscription(page)
    await expect(page.getByText('上傳中', { exact: true })).toBeVisible()
    oldTaskStops()
    await cancelOnCard(page)
    await expect(page.getByText('任務尚未提交到佇列（可能還在上傳），請稍後再試。')).toBeVisible()

    uploaded.open()
    await expect(page.getByText('轉錄中 1/5 分鐘', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '處理中' })).toBeDisabled()
    finished.open()
    await waitUntilDone(page)
})

async function putBack(page) {
    await page.locator('button:has(svg.lucide-rotate-ccw)').click()
    await expect(page.getByText('等待處理', { exact: true })).toHaveCount(1)
}

async function addAnother(page) {
    await page.locator('input[type=file][multiple]').setInputFiles(audioFile('interview.wav'))
    await expect(page.getByText('interview.wav')).toBeVisible()
}

test('取消之後放回清單、還沒按開始時舊任務才停下來：檔案卡照樣等待處理（#428）', async ({ page, mockBackend }) => {
    const { oldTaskStops } = await cancelBeforeTheTaskStops(page, mockBackend)

    await putBack(page)
    oldTaskStops()

    await addAnother(page)
    await expect(page.getByText('等待處理', { exact: true })).toHaveCount(2)
})

async function cancelAsItFinishes(page, mockBackend, routes = {}) {
    const announced = gate()
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'meeting_1.wav' },
            'POST /transcription/:file_uid/cancel': ({ params }) => (
                { file_uid: params.file_uid, cancelled: false, reason: 'finished' }),
            'GET /history/:task_uuid': ({ params }) => ({ task_uuid: params.task_uuid, status: 'COMPLETED' }),
            ...routes,
        },
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            send(processing)
            await announced.opened
            send(completed)
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.locator('.ant-tag', { hasText: /^轉錄中$/ })).toBeVisible()
    await cancelOnCard(page)
    return announced
}

test('按取消時任務剛好轉完，照任務紀錄改成完成的檔案卡放回清單之後，才收到完成：照樣等待處理（#428）', async ({ page, mockBackend }) => {
    const announced = await cancelAsItFinishes(page, mockBackend)
    await waitUntilDone(page)

    await putBack(page)
    announced.open()

    await addAnother(page)
    await expect(page.getByText('等待處理', { exact: true })).toHaveCount(2)
})

test('按取消時任務剛好轉完、轉錄結果取不回來：收到完成時檔案卡補上結果（#428）', async ({ page, mockBackend }) => {
    const announced = await cancelAsItFinishes(page, mockBackend, {
        'GET /history/:task_uuid/download/:fmt': reply(500, { detail: '伺服器出錯了' }),
    })
    await expect(page.getByText(`完成，到「${PAGES.history.name}」下載`, { exact: true })).toBeVisible()

    announced.open()

    await waitUntilDone(page)
})

test('伺服器說取消了、已取消的廣播卻沒有送到（Docker 模式連不上 Redis）：檔案卡馬上變成已取消，之後才到的進度不改它（#428）', async ({ page, mockBackend }) => {
    let lateProgress = null
    await mockBackend({
        routes: {
            'POST /upload': { filename: 'meeting_1.wav' },
            'POST /transcription/:file_uid/cancel': ({ params }) => ({ file_uid: params.file_uid, cancelled: true }),
        },
        transcribe: async (request, send) => {
            const { processing } = transcriptionMessages(request)
            send(processing)
            lateProgress = () => send({ ...processing, status_text: '轉錄中 2/5 分鐘' })
        },
    })
    await openPage(page, PAGES.transcribe)
    await addAudio(page)
    await startTranscription(page)
    await expect(page.locator('.ant-tag', { hasText: /^轉錄中$/ })).toBeVisible()

    await cancelOnCard(page)
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()

    lateProgress()
    await addAnother(page)
    await expect(page.getByText('已取消', { exact: true })).toBeVisible()
})

test('取消之後改用批次再送，送出之後舊任務才停下來：檔案卡照樣等到這一批的結果（#428）', async ({ page, mockBackend }) => {
    const { oldTaskStops, uploaded } = await cancelBeforeTheTaskStops(page, mockBackend, {
        batch: async (request, send) => {
            oldTaskStops()
            uploadProgress(request).forEach(send)
            send(batchSubmitted(request.batch_id))
        },
    })
    uploaded.open()

    await page.getByLabel('處理模式').selectOption('batch')
    await startTranscription(page)

    await expect(page.getByText(`完成，到「${PAGES.history.name}」下載`, { exact: true })).toBeVisible()
})

test('選本機時，檔案卡不提供附加使用者文稿的按鈕；選 Gemini 時有（#66）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await page.getByLabel('供應商').selectOption('local')
    await expect(page.getByRole('button', { name: '附加使用者文稿' })).toHaveCount(0)
    await page.getByLabel('供應商').selectOption('google')
    await expect(page.getByRole('button', { name: '附加使用者文稿' })).toHaveCount(1)
})

test('所選的模型吃使用者文稿時，附加的使用者文稿隨請求送出', async ({ page, mockBackend }) => {
    const backend = await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.wav' } } })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')
    await page.getByLabel('處理模式').selectOption('standard')
    await addAudio(page)

    await page.getByRole('button', { name: '附加使用者文稿' }).click()
    const dialog = page.getByRole('dialog', { name: '附加使用者文稿' })
    await expect(dialog.getByText(/去掉靜音之後要在 15 分鐘以內/)).toBeVisible()
    await dialog.getByRole('textbox').fill('おはよう。')
    await dialog.getByRole('button', { name: /^保\s*存$/ }).click()
    await startTranscription(page)

    await waitUntilDone(page)
    expect(backend.transcriptionRequests).toEqual([
        expect.objectContaining({ provider: 'google', user_supplied_text: 'おはよう。' }),
    ])
})

test('批次不帶使用者文稿：沒有附加的按鈕，已經附加的標成不會帶上（#66）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')
    await page.getByLabel('處理模式').selectOption('standard')
    await addAudio(page)
    await page.getByRole('button', { name: '附加使用者文稿' }).click()
    const dialog = page.getByRole('dialog', { name: '附加使用者文稿' })
    await dialog.getByRole('textbox').fill('おはよう。')
    await dialog.getByRole('button', { name: /^保\s*存$/ }).click()

    await page.getByLabel('處理模式').selectOption('batch')

    await expect(page.getByRole('button', { name: '附加使用者文稿' })).toHaveCount(0)
    await expect(page.getByText('批次不支援使用者文稿，送出時不會帶上；要補時間戳請改用標準或 Flex')).toBeVisible()

    await page.getByLabel('處理模式').selectOption('standard')
    await expect(page.getByRole('button', { name: '附加使用者文稿' })).toHaveCount(1)
    await expect(page.getByText(/批次不支援使用者文稿/)).toHaveCount(0)
})

const DATED_FILES = [
    ['meeting.wav', '2025-03-14T10:00:00', '2025-03-20T08:15:30.000Z'],
    ['interview.wav', null, '2025-03-21T09:00:00.000Z'],
]

for (const mode of ['standard', 'batch']) {
    test(`送出時每個檔案帶自己的錄音時間與修改時間，畫面不顯示：${mode}（#441）`, async ({ page, mockBackend }, testInfo) => {
        const paths = DATED_FILES.map(([name]) => testInfo.outputPath(name))
        for (const [index, [, , modified]] of DATED_FILES.entries()) {
            await writeFile(paths[index], AUDIO.buffer)
            await utimes(paths[index], new Date(modified), new Date(modified))
        }
        const recorded = DATED_FILES.map(([, recordedAt]) => recordedAt)
        const sent = []
        await mockBackend({
            routes: { 'POST /upload': () => ({ filename: 'upload.wav', recorded_at: recorded.shift() }) },
            transcribe: async (request) => { sent.push(request) },
            batch: async (request) => { sent.push(...request.files) },
        })
        await openPage(page, PAGES.transcribe)
        await page.getByLabel('供應商').selectOption('google')
        await page.getByLabel('處理模式').selectOption(mode)
        await addFiles(page, paths)
        await expect(page.getByText('interview.wav')).toBeVisible()
        await startTranscription(page)

        await expect.poll(() => sent.map((file) => [file.original_filename, file.recorded_at, file.file_modified_at]))
            .toEqual(DATED_FILES)
        await expect(page.getByText(/2025/)).toHaveCount(0)
    })
}

test('去靜音與切點預覽是開發者工具：沒開時檔案卡沒有按鈕', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)
    await addAudio(page)

    await expect(page.getByRole('button', { name: '去靜音與切點預覽' })).toHaveCount(0)
})

const VAD_PREVIEW_ROUTES = {
    'GET /vad/enabled': { enabled: true },
    'POST /upload': { filename: 'meeting_1.wav' },
    'POST /vad/test': {
        success: true, task_id: 'abc', original_filename: AUDIO.name, artifact_dir: null, error: null,
        speech_extraction: {
            success: true, speech_ratio: 0.6, speech_duration_seconds: 3.0, total_duration_seconds: 5.0,
            segment_count: 1, would_use_speech_only: true, segments: [{ start: 0.5, end: 3.5 }],
            segments_truncated: false,
        },
        split: { success: true, split_point_seconds: 2.5, part1_duration_seconds: 2.5, part2_duration_seconds: 2.5 },
    },
}

test('開了開發者工具時，預覽一個檔案並顯示找到的切點', async ({ page, mockBackend }) => {
    const previewed = gate()
    const backend = await mockBackend({
        routes: {
            ...VAD_PREVIEW_ROUTES,
            'POST /vad/test': async () => {
                await previewed.opened
                return VAD_PREVIEW_ROUTES['POST /vad/test']
            },
        },
    })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')
    await addAudio(page)

    await page.getByRole('button', { name: '去靜音與切點預覽' }).click()
    await expect(page.getByText('預覽中', { exact: true })).toBeVisible()
    await expect(tab(page, PAGES.tasks.name)).toHaveText(PAGES.tasks.name)
    previewed.open()

    const dialog = page.getByRole('dialog', { name: '去靜音與切點預覽' })
    await expect(dialog.getByText('去靜音（speech_only）')).toBeVisible()
    await expect(dialog.getByText('2.5s').first()).toBeVisible()
    await expect(dialog.getByText('正式轉錄會使用 speech_only.wav')).toBeVisible()
    expect(backend.requests.find((r) => r.path === '/vad/test').body)
        .toEqual({ filename: 'meeting_1.wav', original_filename: AUDIO.name, include_split: true })
})

test('預覽依所選的模型說明正式轉錄：本機的模型不去靜音，切在靜音的正中間', async ({ page, mockBackend }) => {
    await mockBackend({ routes: VAD_PREVIEW_ROUTES })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('local')
    await addAudio(page)

    await page.getByRole('button', { name: '去靜音與切點預覽' }).click()

    const dialog = page.getByRole('dialog', { name: '去靜音與切點預覽' })
    await expect(dialog.getByText('所選的模型不去靜音：正式轉錄用原檔，分段轉錄時切在靜音的正中間'))
        .toBeVisible()
    await expect(dialog.getByText('正式轉錄會使用 speech_only.wav')).toHaveCount(0)
})

test('轉錄頁記住上次選的供應商與模型：重新開頁還是同一組，存的只有名稱', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('供應商')).toHaveValue('local')
    await expect(page.getByLabel('模型')).toHaveValue('moss-align')

    await page.getByLabel('供應商').selectOption('google')
    await expect(page.getByLabel('模型')).toHaveValue('gemini-3.5-flash')
    await page.reload()

    await expect(page.getByLabel('供應商')).toHaveValue('google')
    await expect(page.getByLabel('模型')).toHaveValue('gemini-3.5-flash')
    expect(await page.evaluate(() => ({ ...localStorage })))
        .toEqual({ ai_translate_last_selection: JSON.stringify({ provider: 'google', model: null }) })
})

test('上次選的供應商已經不在清單上時，退回清單上的第一個', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.addInitScript(() => {
        // eslint-disable-next-line no-restricted-syntax -- 測試先放一組已經不在清單上的供應商與模型名稱，不是金鑰
        localStorage.setItem('ai_translate_last_selection', JSON.stringify({ provider: 'openai', model: 'whisper-1' }))
    })
    await openPage(page, PAGES.transcribe)

    await expect(page.getByLabel('供應商')).toHaveValue('local')
    await expect(page.getByLabel('模型')).toHaveValue('moss-align')
})

test('「編輯 API」只有一個金鑰欄位，保存時只送這一把', async ({ page, mockBackend }) => {
    const newKey = 'AIzaSyNEWKEY000000abcd'
    const backend = await mockBackend({
        routes: {
            'GET /setting/models/google': { provider: 'Google', apiKeys: ['AIza********wxyz', 'AIza********9999'], model: 'gemini-3.5-flash', prompt: null },
            'POST /setting/models': { success: true },
        },
    })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('google')

    await page.getByRole('button', { name: '編輯 API' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByPlaceholder('API Key')).toHaveCount(1)
    await expect(dialog.getByPlaceholder('API Key')).toHaveValue('AIza********wxyz')

    await dialog.getByPlaceholder('API Key').fill(newKey)
    await dialog.getByRole('button', { name: '保 存' }).click()

    await expect(page.getByText('設定保存成功！')).toBeVisible()
    expect(backend.requests.filter((r) => r.method === 'POST' && r.path === '/setting/models').map((r) => r.body.apiKeys))
        .toEqual([[newKey]])
})
