import { test, expect } from './support/test.js'
import { currentTasks, gate, reply, transcriptionMessages, unseenOnServer } from './support/backend.js'
import { MEETING, transcript } from './support/correction.js'
import { addAudio, addFiles, audioFile, litTab, showTab, startTranscription, tab, tabStrip, waitUntilDone } from './support/steps.js'

const TEXT = { PROCESSING: '轉錄中', QUEUED: '排隊中', FAILED: '顯示卡記憶體不足' }
const task = (status_code, n) => ({
    task_uuid: `${status_code}-${n}`, file_uid: `${status_code}-file-${n}`, batch_id: null, status_code, status_text: TEXT[status_code],
    progress_notice: null, progress_seconds: null, progress_total_seconds: null,
    error_code: status_code === 'FAILED' ? 'GPU_OUT_OF_MEMORY' : null, error_message: null,
    original_filename: `訪談_${n}.wav`, provider: 'local', model_used: 'moss-align',
    request_timestamp: '2026-12-20T10:00:00', completed_at: null,
})
const tasks = (status_code, count) => Array.from({ length: count }, (_, i) => task(status_code, i))

for (const { path, finished = '已完成 4 個新的' } of [
    { path: '/transcribe' }, { path: '/tasks' }, { path: '/history', finished: '已完成' }, { path: '/settings' }, { path: '/correction/task-1' },
]) {
    test(`在 ${path} 看得到數字，重新整理之後一樣`, async ({ page, mockBackend }) => {
        await mockBackend({
            routes: {
                'GET /tasks': currentTasks({
                    processing: tasks('PROCESSING', 1), queued: tasks('QUEUED', 3), failed: tasks('FAILED', 2), unseen_completed: 4,
                }),
                'GET /transcripts/task-1': transcript('task-1', MEETING, { audio_available: false }),
            },
        })
        await page.goto(path)

        for (let opened = 0; opened < 2; opened += 1) {
            await expect(tabStrip(page).getByRole('link')).toHaveText(['加入檔案', '轉錄中 1・排隊中 3 失敗 2', finished, '設定'])
            await expect(tabStrip(page).getByText('失敗 2')).toHaveCSS('background-color', 'rgb(196, 65, 79)')
            await page.reload()
        }
    })
}

test('數字是 0 的那一段不寫：只有排隊的時候是「轉錄中・排隊中 3」，都沒有的時候只有分頁的名字', async ({ page, mockBackend }) => {
    let answer = currentTasks({ queued: tasks('QUEUED', 3) })
    await mockBackend({ routes: { 'GET /tasks': () => answer } })
    await page.goto('/transcribe')
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中・排隊中 3')

    answer = currentTasks()

    await expect(tabStrip(page).getByRole('link')).toHaveText(['加入檔案', '轉錄中', '已完成', '設定'])
})

const recordLabels = (page) => tabStrip(page).evaluate((strip) => {
    window.labels = []
    const record = () => {
        const label = [...strip.querySelectorAll('a')].slice(0, 3).map((link) => link.textContent).join('｜')
        if (window.labels.at(-1) !== label) window.labels.push(label)
    }
    record()
    new MutationObserver(record).observe(strip, { subtree: true, childList: true, characterData: true })
})
const labels = (page) => page.evaluate(() => window.labels)

const timesAsked = (backend) => backend.requests.filter((r) => r.method === 'GET' && r.path === '/tasks').length

/** 伺服器的回答換了之後，讓畫面再問兩次：第一次可能是換之前就問的。要先 page.clock.install() */
async function askTwice(page, backend) {
    for (let i = 0; i < 2; i += 1) {
        const before = timesAsked(backend)
        await page.clock.fastForward(5000)
        // 快轉時上一次還沒回來的話，下一次要等真的 5 秒
        await expect.poll(() => timesAsked(backend), { timeout: 10_000 }).toBeGreaterThan(before)
    }
}

test('一個檔案從加入到轉好，標籤上從頭到尾都是一個，不多不少', async ({ page, mockBackend }) => {
    const uploaded = gate()
    const told = gate()
    const sent = { ...task('QUEUED', 0), task_uuid: null }
    let answer = currentTasks()
    const backend = await mockBackend({
        routes: {
            'GET /tasks': () => answer,
            'POST /upload': async () => {
                await uploaded.opened
                return { filename: 'meeting_1.wav' }
            },
        },
        transcribe: async (request, send) => {
            const { queued, completed } = transcriptionMessages(request)
            sent.task_uuid = queued.task_uuid
            send(queued)
            await told.opened
            send(completed)
        },
    })
    await page.clock.install()
    await page.goto('/transcribe')
    await recordLabels(page)
    await addAudio(page)
    await startTranscription(page)
    await askTwice(page, backend)

    uploaded.open()
    await expect.poll(() => sent.task_uuid).not.toBeNull()
    await askTwice(page, backend)
    for (const next of [{ queued: [sent] }, { processing: [{ ...sent, status_code: 'PROCESSING' }] }, { unseen_completed: 1 }]) {
        answer = currentTasks(next)
        await askTwice(page, backend)
    }
    told.open()
    await waitUntilDone(page)
    await askTwice(page, backend)

    expect(await labels(page)).toEqual([
        '加入檔案｜轉錄中｜已完成',
        '加入檔案 1｜轉錄中｜已完成',
        '加入檔案｜轉錄中・排隊中 1｜已完成',
        '加入檔案｜轉錄中 1｜已完成',
        '加入檔案｜轉錄中｜已完成 1 個新的',
    ])
})

test('轉好一個，「已完成」加一；打開清單就歸零，離開之後也不會再出現', async ({ page, mockBackend }) => {
    const server = unseenOnServer(1)
    await mockBackend({ routes: server.routes })
    await page.clock.install()
    await page.goto('/transcribe')
    await expect(tab(page, '已完成')).toHaveText('已完成 1 個新的')
    server.unseen = 2
    await page.clock.fastForward(5000)
    await expect(tab(page, '已完成')).toHaveText('已完成 2 個新的')
    await page.clock.pauseAt(Date.now() + 60_000)

    await tab(page, '已完成').click()
    await expect(litTab(page)).toHaveText('已完成')
    await expect.poll(() => server.unseen).toBe(0)
    await tab(page, '設定').click()

    await expect(litTab(page)).toHaveText('設定')
    await expect(tab(page, '已完成')).toHaveText('已完成')
})

for (const { name, path } of [{ name: '校正頁', path: '/correction/task-1' }, { name: '結果頁', path: '/result' }]) {
    test(`停在${name}時，轉好的還算沒看過`, async ({ page, mockBackend }) => {
        const server = unseenOnServer(0)
        const backend = await mockBackend({
            routes: { ...server.routes, 'GET /transcripts/task-1': transcript('task-1', MEETING, { audio_available: false }) },
        })
        await page.clock.install()
        await page.goto(path)
        await expect(litTab(page)).toHaveText('已完成')

        server.unseen = 1
        await askTwice(page, backend)

        await expect(litTab(page)).toHaveText('已完成 1 個新的')
        expect(server.unseen).toBe(1)
    })
}

test('停在「已完成」再切到別的網頁，這時轉好的還算沒看過；切回來之後歸零，標題回到原來的', async ({ page, mockBackend }) => {
    const server = unseenOnServer(0, tasks('PROCESSING', 1))
    await mockBackend({ routes: server.routes })
    await page.clock.install()
    await page.goto('/history')
    await expect(page).toHaveTitle('轉錄中 1 - Mimiji')
    await showTab(page, false)

    Object.assign(server, { unseen: 1, processing: [] })
    await page.clock.fastForward(10_000)
    await expect(page).toHaveTitle('轉好了 - Mimiji')
    await expect(tab(page, '已完成')).toHaveText('已完成 1 個新的')
    await page.waitForTimeout(200)
    expect(server.unseen).toBe(1)

    await showTab(page, true)
    await expect(page).toHaveTitle('Mimiji - 日文、中文語音轉錄與字幕')
    await expect(tab(page, '已完成')).toHaveText('已完成')
    await expect.poll(() => server.unseen).toBe(0)
})

test('記成看過還沒有回應時，不再送第二次', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'GET /tasks': currentTasks({ unseen_completed: 1 }), 'POST /tasks/seen': () => new Promise(() => {}) },
    })
    const timesMarked = () => backend.requests.filter((r) => r.path === '/tasks/seen').length
    await page.clock.install()
    await page.goto('/history')
    await askTwice(page, backend)
    const marked = timesMarked()
    expect(marked).toBeGreaterThan(0)

    await askTwice(page, backend)

    expect(timesMarked()).toBe(marked)
})

test('停在「已完成」時，檔案只有進度往前就不重讀清單', async ({ page, mockBackend }) => {
    let seconds = 0
    const backend = await mockBackend({
        routes: {
            'GET /tasks': () => {
                seconds += 1
                return currentTasks({ processing: [{ ...task('PROCESSING', 0), progress_seconds: seconds, progress_total_seconds: 600 }] })
            },
        },
    })
    const timesRead = () => backend.requests.filter((r) => r.path === '/history').length
    await page.clock.install()
    await page.goto('/history')
    await askTwice(page, backend)
    const read = timesRead()
    expect(read).toBeGreaterThan(0)

    await askTwice(page, backend)

    expect(timesRead()).toBe(read)
})

test('在背景打開的「已完成」照樣讀清單，看到了才算看過', async ({ page, mockBackend }) => {
    const server = unseenOnServer(1)
    const backend = await mockBackend({ routes: server.routes })
    await page.addInitScript(() => Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }))
    await page.goto('/history')
    await expect.poll(() => backend.requests.some((r) => r.path === '/history')).toBe(true)
    await expect(tab(page, '已完成')).toHaveText('已完成 1 個新的')
    expect(server.unseen).toBe(1)

    await showTab(page, true)

    await expect(tab(page, '已完成')).toHaveText('已完成')
    await expect.poll(() => server.unseen).toBe(0)
})

test('上傳被拒的檔案算在「加入檔案」，不算失敗', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'POST /upload': reply(400, { detail: '檔案是空的' }) } })
    await page.goto('/transcribe')
    await addAudio(page)

    await startTranscription(page)

    await expect(page.getByText('檔案沒有上傳成功')).toBeVisible()
    await expect(tabStrip(page).getByRole('link')).toHaveText(['加入檔案 1', '轉錄中', '已完成', '設定'])
})

test('切到別的網頁：還有沒結束的檔案就繼續問，都結束了就不問，切回來馬上問', async ({ page, mockBackend }) => {
    let answer = currentTasks({ processing: tasks('PROCESSING', 1) })
    const backend = await mockBackend({ routes: { 'GET /tasks': () => answer } })
    await page.clock.install()
    await page.goto('/settings')
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中 1')
    await showTab(page, false)

    answer = currentTasks({ unseen_completed: 1 })
    await page.clock.fastForward(10_000)
    await expect(tab(page, '已完成')).toHaveText('已完成 1 個新的')

    const asked = timesAsked(backend)
    answer = currentTasks({ unseen_completed: 2 })
    await page.clock.fastForward(60_000)
    await page.waitForTimeout(200)
    expect(timesAsked(backend)).toBe(asked)

    await showTab(page, true)
    await expect(tab(page, '已完成')).toHaveText('已完成 2 個新的')
    expect(timesAsked(backend)).toBe(asked + 1)
})

test('恢復中的批次，檔案都先記成失敗了；切到別的網頁照樣繼續問，轉好之後標題跟著變', async ({ page, mockBackend }) => {
    const files = tasks('FAILED', 3).map((file) => ({ ...file, batch_id: 'batch-1' }))
    let answer = currentTasks({ failed: files, batches: [{ batch_id: 'batch-1', is_alive: true, files }] })
    await mockBackend({ routes: { 'GET /tasks': () => answer } })
    await page.clock.install()
    await page.goto('/settings')
    await expect(page).toHaveTitle('失敗 3 - Mimiji')
    await showTab(page, false)

    answer = currentTasks({ unseen_completed: 3 })
    await page.clock.fastForward(10_000)

    await expect(page).toHaveTitle('轉好了 - Mimiji')
})

test('連不上時最上面寫出來，標籤上的數字留著；開了之後自己接上', async ({ page, mockBackend }) => {
    let answer = currentTasks({ queued: tasks('QUEUED', 2) })
    const backend = await mockBackend({ routes: { 'GET /tasks': () => answer } })
    await page.clock.install()
    await page.goto('/settings')
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中・排隊中 2')
    const notice = page.getByText('連不上 Mimiji，請重新開啟它；開了會自動接上')
    const closed = (url) => url.pathname === '/api/v1/tasks'
    await expect(notice).toHaveCount(0)

    await page.route(closed, (route) => route.abort('connectionrefused'))
    await page.clock.fastForward(5000)
    await expect(notice).toBeInViewport()
    await expect(tab(page, '轉錄中')).toHaveText('轉錄中・排隊中 2')

    answer = currentTasks({ unseen_completed: 2 })
    await page.unroute(closed)
    await askTwice(page, backend)
    await expect(notice).toHaveCount(0)
    await expect(tab(page, '已完成')).toHaveText('已完成 2 個新的')
})

test('切到別的網頁之後標題照樣跟著變：還有幾個、轉好了、失敗幾個，連不上也寫；從頭到尾沒有檔名', async ({ page, mockBackend }) => {
    let answer = currentTasks()
    await mockBackend({ routes: { 'GET /tasks': () => answer } })
    await page.clock.install()
    await page.goto('/transcribe')
    await expect(page).toHaveTitle('Mimiji - 日文、中文語音轉錄與字幕')
    await page.evaluate(() => {
        window.titles = []
        new MutationObserver(() => window.titles.push(document.title)).observe(document.querySelector('title'), { childList: true })
    })

    answer = currentTasks({ processing: tasks('PROCESSING', 1), queued: tasks('QUEUED', 3) })
    await page.clock.fastForward(5000)
    await expect(page).toHaveTitle('轉錄中 1・還有 3 個 - Mimiji')
    await showTab(page, false)
    for (const { next, title } of [
        { next: { queued: tasks('QUEUED', 3) }, title: '還有 3 個 - Mimiji' },
        { next: null, title: '連不上 Mimiji' },
        { next: { processing: tasks('PROCESSING', 2), failed: tasks('FAILED', 2), unseen_completed: 1 }, title: '轉錄中 2 - Mimiji' },
        { next: { failed: tasks('FAILED', 2), unseen_completed: 3 }, title: '轉好了・失敗 2 - Mimiji' },
    ]) {
        answer = next ? currentTasks(next) : reply(500, { detail: 'Internal Server Error' })
        await page.clock.fastForward(10_000)
        await expect(page).toHaveTitle(title)
    }

    const titles = await page.evaluate(() => window.titles)
    expect(titles).toHaveLength(5)
    for (const title of titles) expect(title).not.toMatch(/訪談|\.wav/)
})

const tabLayout = (page) => tabStrip(page).evaluate((strip) => {
    const boxes = [...strip.querySelectorAll('a')].map((link) => link.getBoundingClientRect())
    const apart = (a, b) => a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top
    return {
        pageWidth: document.documentElement.scrollWidth,
        allInside: boxes.every(({ left, right }) => left >= 0 && right <= window.innerWidth),
        noneOverlap: boxes.every((a, i) => boxes.slice(i + 1).every((b) => apart(a, b))),
    }
})

test('視窗窄時標籤縮短，不疊在一起，也沒有左右捲軸；再多一個「會議」也放得下', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /tasks': currentTasks({
                processing: tasks('PROCESSING', 4), queued: tasks('QUEUED', 200), failed: tasks('FAILED', 20), unseen_completed: 200,
            }),
        },
    })
    await page.goto('/transcribe')
    await addFiles(page, Array.from({ length: 20 }, (_, i) => audioFile(`訪談_${i}.wav`)))
    const running = tabStrip(page).getByRole('link', { name: /^轉錄/ })
    await expect(tab(page, '加入檔案')).toHaveText('加入檔案 20')
    await expect(running).toHaveText('轉錄中 4・排隊中 200 失敗 20')
    // CI 在 Linux 上跑，系統的字型比較寬，所以固定成 Arial（Linux 上是同寬的 Liberation Sans）
    await page.addStyleTag({ content: "* { font-family: Arial, 'Liberation Sans', sans-serif !important; }" })

    for (const meeting of [false, true]) {
        if (meeting) {
            await tab(page, '已完成').evaluate((done) => {
                const added = done.cloneNode(false)
                added.textContent = '會議'
                done.after(added)
            })
        }
        for (const width of [360, 480, 600, 601, 720, 721, 960, 1280]) {
            await page.setViewportSize({ width, height: 740 })

            expect(await tabLayout(page), `${meeting ? '有' : '沒有'}會議，視窗寬 ${width}`)
                .toEqual({ pageWidth: width, allInside: true, noneOverlap: true })
        }
    }

    await expect(running).toHaveText('轉錄中 4 ・排隊中 200 失敗 20', { useInnerText: true })
    await page.setViewportSize({ width: 360, height: 740 })
    await expect(running).toHaveText('轉錄 4 ・排隊 200 失敗 20', { useInnerText: true })
    expect((await running.getByText('失敗').boundingBox()).width).toBe(1)
})
