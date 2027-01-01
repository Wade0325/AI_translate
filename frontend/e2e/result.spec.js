import { readFile } from 'node:fs/promises'
import JSZip from 'jszip'
import { test, expect, download } from './support/test.js'
import { TRANSCRIPTS, reply, transcriptionMessages } from './support/backend.js'
import {
    addAudio, addFiles, audioFile, openPage, openResults, resultsLink, startTranscription, waitUntilDone,
} from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

const AUDIO = ['a.mp3', 'a.wav', 'b.wav', 'c.wav'].map(audioFile)

const TRANSCRIPTS_OF = {
    'a.mp3': { ...TRANSCRIPTS, srt: TRANSCRIPTS.srt.replaceAll('測試', 'a.mp3 ') },
    'a.wav': { ...TRANSCRIPTS, srt: TRANSCRIPTS.srt.replaceAll('測試', 'a.wav ') },
    'b.wav': { ...TRANSCRIPTS, srt: '' },
    'c.wav': null,
}

async function transcribeAll(page, mockBackend, routes = {}) {
    const audioOf = {}
    const backend = await mockBackend({
        routes: {
            'POST /upload': { filename: 'meeting_1.wav' },
            'GET /history/:task_uuid': ({ params }) => ({ task_uuid: params.task_uuid, status: 'COMPLETED' }),
            'GET /history/:task_uuid/download/:fmt': ({ params }) => (
                TRANSCRIPTS_OF[audioOf[params.task_uuid]]?.[params.fmt]
                || reply(404, { detail: '無法產生此格式的字幕內容' })),
            ...routes,
        },
        transcribe: async (request, send) => {
            const { processing, completed } = transcriptionMessages(request)
            audioOf[completed.task_uuid] = request.original_filename
            send(processing)
            send(TRANSCRIPTS_OF[request.original_filename] ? completed : { ...completed, task_uuid: undefined })
        },
    })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('local')
    await addFiles(page, AUDIO)
    await startTranscription(page)
    await waitUntilDone(page, AUDIO.length)

    await openResults(page)
    await expect(page.getByText(`${AUDIO.length} completed`)).toBeVisible()
    return backend
}

async function downloadZip(page, action) {
    const [file] = await Promise.all([page.waitForEvent('download'), action()])
    const zip = await JSZip.loadAsync(await readFile(await file.path()))
    const entries = {}
    for (const name of Object.keys(zip.files)) entries[name] = await zip.file(name).async('string')
    return { filename: file.suggestedFilename(), entries }
}

async function pickFileFormat(page, n, label) {
    await page.getByRole('button', { name: 'Download', exact: true }).nth(n).hover()
    await page.getByText(label).filter({ visible: true }).click()
    await page.mouse.move(0, 0)
    await expect(page.locator('.ant-dropdown-menu').filter({ visible: true })).toHaveCount(0)
}

test('打包下載：主檔名相同的音檔各自一個檔，沒內容的不打包，訊息照實際打包的數目說', async ({ page, mockBackend }) => {
    await transcribeAll(page, mockBackend)

    await page.getByRole('button', { name: /Download All/ }).hover()
    const zip = await downloadZip(page, () => page.getByText('SRT (All files)').click())

    expect(zip.filename).toMatch(/^transcripts_SRT_\d{4}-\d{2}-\d{2}\.zip$/)
    expect(zip.entries).toEqual({
        'a.mp3.srt': TRANSCRIPTS_OF['a.mp3'].srt,
        'a.wav.srt': TRANSCRIPTS_OF['a.wav'].srt,
    })
    await expect(page.getByText(
        `已下載 2 個 SRT 檔的壓縮包；b.wav 沒有 SRT 內容；c.wav 的轉錄結果請到「${PAGES.history.name}」下載`,
    )).toBeVisible()
})

test('單檔下載：沒有內容時提示原因，不存出內容是 undefined 或空白的檔', async ({ page, mockBackend }) => {
    await transcribeAll(page, mockBackend)
    const downloads = []
    page.on('download', (d) => downloads.push(d.suggestedFilename()))

    expect(await download(page, () => pickFileFormat(page, 0, 'SRT (Subtitles)')))
        .toEqual({ filename: 'a.srt', text: TRANSCRIPTS_OF['a.mp3'].srt })

    await pickFileFormat(page, 2, 'SRT (Subtitles)')
    await expect(page.getByText('b.wav 沒有 SRT 內容')).toBeVisible()

    await pickFileFormat(page, 3, 'TXT (Plain Text)')
    await expect(page.getByText(`c.wav 的轉錄結果請到「${PAGES.history.name}」下載`)).toBeVisible()

    expect(downloads).toEqual(['a.srt'])
})

test('檔案卡下載的是校正後版本：向下載端點拿，不是完成時送到畫面的內容（#346）', async ({ page, mockBackend }) => {
    const corrected = TRANSCRIPTS.srt.replace('測試的第一句', '校正過的第一句')
    const backend = await transcribeAll(page, mockBackend, {
        'GET /history/:task_uuid/download/:fmt': () => corrected,
    })

    expect(await download(page, () => pickFileFormat(page, 1, 'SRT (Subtitles)')))
        .toEqual({ filename: 'a.srt', text: corrected })
    const downloads = backend.requests.filter((r) => r.path.endsWith('/download/srt'))
    expect(downloads.map((r) => r.query)).toEqual([{ version: 'corrected' }])

    await page.getByRole('button', { name: /Download All/ }).hover()
    const zip = await downloadZip(page, () => page.getByText('SRT (All files)').click())
    expect(Object.values(zip.entries)).toEqual([corrected, corrected, corrected])
})

test('任務紀錄已經在「已完成」刪掉時，檔案卡的下載說明原因，不出錯（#346）', async ({ page, mockBackend }) => {
    const deleted = { detail: '找不到此任務紀錄' }
    await transcribeAll(page, mockBackend, {
        'GET /history/:task_uuid': reply(404, deleted),
        'GET /history/:task_uuid/download/:fmt': reply(404, deleted),
    })
    const downloads = []
    page.on('download', (d) => downloads.push(d.suggestedFilename()))

    await pickFileFormat(page, 0, 'SRT (Subtitles)')
    await expect(page.getByText(`a.mp3 的任務紀錄已經在「${PAGES.history.name}」刪掉了，下載不到轉錄結果`)).toBeVisible()

    await page.getByRole('button', { name: /Download All/ }).hover()
    await page.getByText('SRT (All files)').click()
    await expect(page.getByText(
        `沒有可以下載的 SRT 內容：c.wav 的轉錄結果請到「${PAGES.history.name}」下載；`
        + `a.mp3、a.wav、b.wav 的任務紀錄已經在「${PAGES.history.name}」刪掉了，下載不到轉錄結果`,
    )).toBeVisible()
    expect(downloads).toEqual([])
})

test('轉錄頁有轉好的檔案時才有「看結果」，點了開結果頁（#429）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'POST /upload': { filename: 'meeting_1.wav' } } })
    await openPage(page, PAGES.transcribe)
    await page.getByLabel('供應商').selectOption('local')
    await addAudio(page)
    await expect(resultsLink(page)).toHaveCount(0)

    await startTranscription(page)
    await waitUntilDone(page)

    await openResults(page)
    await expect(page.getByText('1 completed')).toBeVisible()
})
