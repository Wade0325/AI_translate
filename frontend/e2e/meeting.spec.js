import { test, expect } from './support/test.js'
import { LOCAL_DATA, reply } from './support/backend.js'
import { row, segment, serveAudio, transcript } from './support/correction.js'
import { openPage } from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

const quote = (seq, start, end, speaker, text) => ({
    task_uuid: 'task-1', seg_key: `0.${String(seq).padStart(4, '0')}`, start, end, speaker, text,
})
const point = (id, text, citations, fields = {}) => ({ id, text, matter: null, assignee: null, due: null, citations, ...fields })

const BUDGET = quote(0, 1, 2, '王小明', '那预算就八十万，不要再往上加了。')
const ASKED = quote(1, 4, 5, '王小明', '怡君你下周三以前，再请三家供应商报一次价。')
const ANSWERED = quote(2, 6, null, 'S1', '好，我来问。')

const MINUTES = {
    summary: [point(1, '預算定為 80 萬。', [BUDGET])],
    decisions: [point(2, 'A 案預算定為 80 萬。', [BUDGET])],
    action_items: [
        point(3, '請三家供應商重新報價', [ASKED, ANSWERED], { assignee: 'S1', due: '下周三以前' }),
        point(4, '訂會議室', [ANSWERED]),
    ],
    open_items: [],
    discussion_points: [
        point(5, '拿掉外包測試。', [BUDGET], { matter: '預算' }),
        point(6, '報價太舊。', [ASKED], { matter: '供應商' }),
        point(7, '測試改成自己做。', [ANSWERED], { matter: '預算' }),
    ],
}

const meeting = (fields = {}) => ({
    id: 'meeting-1', title: 'A 案週會', held_at: '2026-12-18T14:00:00', duration_seconds: 2520, status: 'completed',
    error_code: null, files: [{ task_uuid: 'task-1', audio_available: true }], participants: ['王小明', 'S1'],
    minutes: MINUTES, ...fields,
})

async function openMeeting(page, mockBackend, answer, routes = {}) {
    const backend = await mockBackend({ routes: { 'GET /meetings/meeting-1': answer, ...routes } })
    await serveAudio(page, 10)
    await page.goto('/meetings/meeting-1')
    return backend
}

const section = (page, name) => page.getByRole('region', { name, exact: true })
const shownStatus = (page) => page.getByRole('article').getByRole('status')
const audioState = (page) => page.locator('audio').evaluate((/** @type {HTMLAudioElement} */ a) => ({ paused: a.paused, time: a.currentTime }))

test('五段都在，沒有的寫「沒有」；待辦事項寫出誰、做什麼、期限（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting())

    await expect(page.getByRole('heading', { name: 'A 案週會' })).toBeVisible()
    await expect(page.getByText('2026 年 12 月 18 日・42 分鐘・王小明、S1')).toBeVisible()
    await expect(page.getByRole('region')).toHaveCount(5)
    await expect(section(page, '摘要')).toContainText('預算定為 80 萬。')
    await expect(section(page, '還沒決定的事')).toContainText('沒有')
    const actions = section(page, '待辦事項').getByRole('listitem')
    await expect(actions.first()).toContainText('S1請三家供應商重新報價下周三以前')
    await expect(section(page, '討論重點').getByRole('heading', { level: 3 })).toHaveText(['預算', '供應商'])
})

test('決議和待辦事項的原話直接看得到，其他點了才展開（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting())

    await expect(section(page, '決議')).toContainText('00:01王小明那预算就八十万，不要再往上加了。')
    await expect(section(page, '待辦事項')).toContainText('00:06S1好，我来问。')
    const summary = section(page, '摘要')
    await expect(summary).not.toContainText('那预算就八十万')

    const sentence = summary.getByRole('button', { name: /預算定為 80 萬/ })
    await sentence.click()
    await expect(summary).toContainText('00:01王小明那预算就八十万，不要再往上加了。')
    await sentence.click()
    await expect(summary).not.toContainText('那预算就八十万')
})

test('播放一句，播到那一句結束就停；沒有寫結束的播到檔案結束（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting())
    const decision = section(page, '決議')

    await decision.getByRole('button', { name: '播放 00:01' }).click()
    await expect(decision.getByRole('button', { name: '停止 00:01' })).toBeVisible()
    expect((await audioState(page)).time).toBeGreaterThanOrEqual(1)

    await expect(decision.getByRole('button', { name: '播放 00:01' })).toBeVisible()
    const stopped = await audioState(page)
    expect(stopped.paused).toBe(true)
    expect(stopped.time).toBeGreaterThanOrEqual(2)
    expect(stopped.time).toBeLessThan(3)

    const action = section(page, '待辦事項').getByRole('listitem').first()
    await decision.getByRole('button', { name: '播放 00:01' }).click()
    await action.getByRole('button', { name: '播放 00:06' }).click()
    await expect(page.getByRole('button', { name: /^停止/ })).toHaveCount(1)
    await expect(action.getByRole('button', { name: '停止 00:06' })).toBeVisible()
    await action.getByRole('button', { name: '停止 00:06' }).click()
    expect((await audioState(page)).paused).toBe(true)
})

test('用別的方法暫停時，按鈕變回播放（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting())
    const action = section(page, '待辦事項').getByRole('listitem').first()
    await action.getByRole('button', { name: '播放 00:06' }).click()
    await expect(action.getByRole('button', { name: '停止 00:06' })).toBeVisible()

    await page.locator('audio').evaluate((/** @type {HTMLAudioElement} */ a) => a.pause())

    await expect(action.getByRole('button', { name: '播放 00:06' })).toBeVisible()
})

test('這次讀不到錄音，再按一次會重新讀（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting())
    const decision = section(page, '決議')
    let reads = 0
    const broken = (route) => {
        reads += 1
        return route.fulfill({ status: 500 })
    }
    await page.route('**/api/v1/transcripts/task-1/audio', broken)

    await decision.getByRole('button', { name: '播放 00:01' }).click()
    await expect.poll(() => reads).toBeGreaterThan(0)
    await expect(decision.getByRole('button', { name: '播放 00:01' })).toBeVisible()
    const before = reads
    await decision.getByRole('button', { name: '播放 00:01' }).click()
    await expect.poll(() => reads).toBeGreaterThan(before)
    await expect(decision.getByRole('button', { name: '播放 00:01' })).toBeVisible()

    await page.unroute('**/api/v1/transcripts/task-1/audio', broken)
    await decision.getByRole('button', { name: '播放 00:01' }).click()
    await expect(decision.getByRole('button', { name: '停止 00:01' })).toBeVisible()
})

test('錄音不在了，沒有播放鈕，原話都在（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting({ files: [{ task_uuid: 'task-1', audio_available: false }] }))

    await expect(section(page, '決議')).toContainText('那预算就八十万')
    await expect(page.getByRole('button', { name: /^播放/ })).toHaveCount(0)
})

test('「看前後文」跳到逐字稿那一句，按上一頁回到會議（#443）', async ({ page, mockBackend }) => {
    const words = [BUDGET, ASKED, ANSWERED].map((q, i) => segment(i, q.start, q.end ?? 7, 'S0', q.text))
    await openMeeting(page, mockBackend, meeting(), { 'GET /transcripts/task-1': transcript('task-1', words) })

    await section(page, '待辦事項').getByRole('listitem').first().getByRole('link', { name: '看前後文' }).last().click()

    await expect(page).toHaveURL(/\/correction\/task-1\?segment=0\.0002&t=6$/)
    await expect(row(page, '好，我来问。')).toBeVisible()
    await page.goBack()
    await expect(page.getByRole('heading', { name: 'A 案週會' })).toBeVisible()
})

test('整理中的時候定時來問，整理好就換成會議紀錄（#443）', async ({ page, mockBackend }) => {
    const answers = [
        meeting({ status: 'waiting', minutes: null }), meeting({ status: 'organizing', minutes: null }), meeting(),
    ]
    await openMeeting(page, mockBackend, () => (answers.length > 1 ? answers.shift() : answers[0]))

    await expect(page.getByText('整理中')).toBeVisible()
    await expect(page.getByRole('region')).toHaveCount(0)
    await expect(section(page, '決議')).toContainText('A 案預算定為 80 萬。', { timeout: 10_000 })
    await expect(page.getByText('整理中')).toHaveCount(0)
})

test('整理到一半連不上時照樣再問；檔案被刪掉就寫找不到，不再問（#443）', async ({ page, mockBackend }) => {
    let answer = meeting({ status: 'organizing', minutes: null })
    const backend = await openMeeting(page, mockBackend, () => answer)
    const timesAsked = () => backend.requests.filter(({ path }) => path.startsWith('/meetings/')).length
    await expect(page.getByText('整理中')).toBeVisible()

    answer = reply(500, { detail: '編的' })
    const before = timesAsked()
    await expect.poll(timesAsked, { timeout: 10_000 }).toBeGreaterThan(before)
    await expect(page.getByText('整理中')).toBeVisible()

    answer = reply(404, { detail: '編的' })
    await expect(page.getByText('找不到這場會議')).toBeVisible({ timeout: 10_000 })
    const asked = timesAsked()
    await page.waitForTimeout(3500)
    expect(timesAsked()).toBe(asked)
})

test('整理失敗寫得出原因，按「再試一次」重新整理（#443）', async ({ page, mockBackend }) => {
    let answer = meeting({ status: 'failed', error_code: 'LANGUAGE_MODEL_FAILED', minutes: null })
    const backend = await openMeeting(page, mockBackend, () => answer, {
        'POST /meetings/meeting-1/organize': () => (answer = meeting({ status: 'waiting', minutes: null })),
    })

    await expect(page.getByText('整理失敗')).toBeVisible()
    await expect(page.getByText('語言模型沒有回覆完')).toBeVisible()
    await page.getByRole('button', { name: '再試一次' }).click()

    await expect(page.getByText('等候整理')).toBeVisible()
    expect(backend.requests.filter(({ method }) => method === 'POST')).toHaveLength(1)
})

test('關掉 app 而中斷的，不會叫人重新轉錄（#443）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting({ status: 'failed', error_code: 'INTERRUPTED', minutes: null }))

    await expect(page.getByText('整理失敗')).toBeVisible()
    await expect(page.getByText(/重新轉錄/)).toHaveCount(0)
})

for (const [status, text, button] of [
    ['transcribing', '轉錄中', null],
    ['transcription_failed', '轉錄失敗', null],
    ['waiting_for_files', '等其他檔案轉完', '現在整理'],
    ['waiting', '等候整理', null],
    ['language_model_not_open', '語言模型沒有開', null],
    ['organizing', '整理中', '取消'],
    ['failed', '整理失敗', '再試一次'],
    ['cancelled', '已取消', '整理'],
]) {
    test(`會議的狀態寫「${text}」，${button ? `可以按「${button}」` : '沒有可以按的'}（#445）`, async ({ page, mockBackend }) => {
        await openMeeting(page, mockBackend, meeting({ status, minutes: null }))

        await expect(shownStatus(page)).toHaveText(text)
        await expect(page.getByRole('article').getByRole('button').filter({ hasText: /\S/ })).toHaveText(button ? [button] : [])
    })
}

test('還沒整理完的狀態都會自己更新，整理好就換成會議紀錄、不再寫狀態（#445）', async ({ page, mockBackend }) => {
    let answer = meeting({ status: 'transcribing', minutes: null })
    await page.clock.install()
    await openMeeting(page, mockBackend, () => answer)
    await expect(shownStatus(page)).toHaveText('轉錄中')

    for (const [status, text] of [
        ['waiting_for_files', '等其他檔案轉完'], ['waiting', '等候整理'], ['language_model_not_open', '語言模型沒有開'],
        ['organizing', '整理中'],
    ]) {
        answer = meeting({ status, minutes: null })
        await page.clock.runFor(3_000)
        await expect(shownStatus(page)).toHaveText(text)
    }
    answer = meeting()
    await page.clock.runFor(3_000)
    await expect(section(page, '決議')).toContainText('A 案預算定為 80 萬。')
    await expect(shownStatus(page)).toHaveCount(0)
})

test('「現在整理」「取消」「整理」各送出自己的請求，畫面馬上換成新的狀態（#445）', async ({ page, mockBackend }) => {
    const pressed = []
    const answers = (status) => ({ path }) => {
        pressed.push(path)
        return meeting({ status, minutes: null })
    }
    await openMeeting(page, mockBackend, meeting({ status: 'waiting_for_files', minutes: null }), {
        'POST /meetings/meeting-1/organize': answers('organizing'),
        'POST /meetings/meeting-1/cancel': answers('cancelled'),
    })

    await page.getByRole('button', { name: '現在整理' }).click()
    await expect(shownStatus(page)).toHaveText('整理中')
    await page.getByRole('button', { name: '取消' }).click()
    await expect(shownStatus(page)).toHaveText('已取消')
    // antd 轉圈的圖示縮到看不見之後，可能還留在按鈕裡，按鈕的名稱就是「loading 整理」
    await page.getByRole('button').filter({ hasText: /^整理$/ }).click()
    await expect(shownStatus(page)).toHaveText('整理中')
    expect(pressed).toEqual([
        '/meetings/meeting-1/organize', '/meetings/meeting-1/cancel', '/meetings/meeting-1/organize'])
})

test('「取消」沒有送出時寫出來，可以再按一次（#445）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting({ status: 'organizing', minutes: null }), {
        'POST /meetings/meeting-1/cancel': reply(500, { detail: '編的' }),
    })

    await page.getByRole('button', { name: '取消' }).click()

    await expect(page.getByText('沒有送出，請再試一次')).toBeVisible()
    await expect(shownStatus(page)).toHaveText('整理中')
    await expect(page.getByRole('button', { name: '取消' })).toBeEnabled()
})

const WITHOUT_RECORDING = { files: [{ task_uuid: 'task-1', audio_available: false }] }
const DELETION = { retained_audio: 1, transcripts: 1, corrected_segments: 12, minutes: true, minutes_items: 0 }
const menuItems = (page) => page.locator('.ant-dropdown').getByRole('menuitem')
const dialog = (page) => page.getByRole('dialog')
/** 打開「已完成」就會送 /tasks/seen，和會議無關。 */
const sent = (backend) => backend.requests.filter(({ method, path }) => method !== 'GET' && path !== '/tasks/seen')
    .map(({ method, path }) => `${method} ${path}`)

async function choose(page, item) {
    await page.getByRole('button', { name: '更多' }).click()
    await menuItems(page).filter({ hasText: item }).click()
}

/** antd 會在兩個字的按鈕中間加空白，轉過圈的按鈕名稱前面會多出 loading。 */
const dialogButton = (page, text) => dialog(page).getByRole('button').filter({ hasText: new RegExp(`^${[...text].join('\\s*')}$`) })
const press = (page, text) => dialogButton(page, text).click()

test('「⋯」有三項，沒有錄音時不能按「只刪錄音」（#446）', async ({ page, mockBackend }) => {
    let answer = meeting()
    await openMeeting(page, mockBackend, () => answer)
    await page.getByRole('button', { name: '更多' }).click()
    await expect(menuItems(page)).toHaveText(['不再當成會議', '只刪錄音', '刪除會議'])
    await expect(menuItems(page).nth(1)).toBeEnabled()

    answer = meeting(WITHOUT_RECORDING)
    await page.reload()
    await page.getByRole('button', { name: '更多' }).click()
    await expect(menuItems(page).nth(1)).toBeDisabled()
})

test('刪除會議之前列出會刪掉什麼，確定才刪；刪完到歷史頁，按上一頁不會回到它（#446）', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: {
            'GET /meetings/meeting-1': meeting(),
            'GET /meetings/meeting-1/deletion': DELETION,
            'DELETE /meetings/meeting-1': { success: true },
        },
    })
    await openPage(page, PAGES.settings)
    await page.goto('/meetings/meeting-1')

    await choose(page, '刪除會議')
    await expect(dialog(page)).toContainText('刪除這場會議？')
    await expect(dialog(page)).toContainText('會刪掉 1 個錄音、1 份逐字稿、12 句校正、會議紀錄，無法復原。')
    await expect(dialogButton(page, '取消'), '按住 Enter 不會就這樣刪掉').toBeFocused()
    await press(page, '取消')
    await expect(dialog(page)).toHaveCount(0)
    expect(sent(backend)).toEqual([])

    await choose(page, '刪除會議')
    await press(page, '刪除')
    await expect(page).toHaveURL(PAGES.history.path)
    expect(sent(backend)).toEqual(['DELETE /meetings/meeting-1'])
    await page.goBack()
    await expect(page).toHaveURL(PAGES.settings.path)
})

for (const [status, reason] of [[409, '任務還沒結束，結束或取消之後才能刪除'], [404, '找不到這場會議']]) {
    test(`現在不能刪時直接寫「${reason}」，不開對話框（#446）`, async ({ page, mockBackend }) => {
        await openMeeting(page, mockBackend, meeting(), {
            'GET /meetings/meeting-1/deletion': reply(status, { detail: reason }),
        })

        await choose(page, '刪除會議')

        await expect(page.getByText(reason)).toBeVisible()
        await expect(dialog(page)).toHaveCount(0)
    })
}

test('只刪錄音之後留在原頁：文字都在，沒有播放鈕，正在播的也停下（#446）', async ({ page, mockBackend }) => {
    const backend = await openMeeting(page, mockBackend, meeting(), {
        'DELETE /meetings/meeting-1/audio': meeting(WITHOUT_RECORDING),
    })
    const action = section(page, '待辦事項').getByRole('listitem').first()
    await action.getByRole('button', { name: '播放 00:06' }).click()
    await expect(action.getByRole('button', { name: '停止 00:06' })).toBeVisible()
    const audio = await page.locator('audio').elementHandle()

    await choose(page, '只刪錄音')
    await expect(dialog(page)).toContainText('只刪掉錄音？')
    await expect(dialog(page)).toContainText('文字都留著，之後不能再播放。')
    await press(page, '刪除')

    await expect(page.getByRole('button', { name: /^(播放|停止)/ })).toHaveCount(0)
    await expect(action).toContainText('好，我来问。')
    expect(await audio.evaluate((/** @type {HTMLAudioElement} */ a) => a.paused)).toBe(true)
    await expect(page).toHaveURL('/meetings/meeting-1')
    expect(sent(backend)).toEqual(['DELETE /meetings/meeting-1/audio'])
})

for (const [item, request] of [['只刪錄音', 'DELETE /meetings/meeting-1/audio'], ['刪除會議', 'DELETE /meetings/meeting-1']]) {
    test(`聽過一句之後按「${item}」，送出之前先放開錄音，不然 Windows 刪不掉（#446）`, async ({ page, mockBackend }) => {
        const held = []
        await openMeeting(page, mockBackend, meeting(), {
            'GET /meetings/meeting-1/deletion': DELETION,
            [request]: async () => {
                held.push(await page.locator('audio').getAttribute('src'))
                return meeting(WITHOUT_RECORDING)
            },
        })
        await section(page, '決議').getByRole('button', { name: '播放 00:01' }).click()
        await expect(page.locator('audio')).toHaveAttribute('src', /task-1/)

        await choose(page, item)
        await press(page, '刪除')

        await expect.poll(() => held).toEqual([null])
    })
}

for (const [when, days, fields, text] of [
    ['', 14, {}, '會議紀錄會刪掉。檔案和逐字稿都留著，錄音再留 14 天。'],
    ['；保留音檔不會自動刪除時不寫錄音', 0, {}, '會議紀錄會刪掉。檔案和逐字稿都留著。'],
    ['；沒有錄音時不寫錄音', 14, WITHOUT_RECORDING, '會議紀錄會刪掉。檔案和逐字稿都留著。'],
    ['；還沒有會議紀錄時不寫會議紀錄', 14, { status: 'organizing', minutes: null }, '檔案和逐字稿都留著，錄音再留 14 天。'],
]) {
    test(`不再當成會議之前說會刪掉什麼、留下什麼${when}（#446）`, async ({ page, mockBackend }) => {
        const backend = await openMeeting(page, mockBackend, meeting(fields), {
            'GET /local-data': { ...LOCAL_DATA, retained_audio: { ...LOCAL_DATA.retained_audio, retention_days: days } },
            'POST /meetings/meeting-1/unmark': { success: true },
        })

        await choose(page, '不再當成會議')
        await expect(dialog(page)).toContainText(`不再當成會議？${text}`)
        await press(page, '確定')

        await expect(page).toHaveURL(PAGES.history.path)
        expect(sent(backend)).toEqual(['POST /meetings/meeting-1/unmark'])
    })
}

test('沒有送出去時寫出來，會議還在（#446）', async ({ page, mockBackend }) => {
    await openMeeting(page, mockBackend, meeting(), {
        'DELETE /meetings/meeting-1/audio': reply(500, { detail: '編的' }),
    })

    await choose(page, '只刪錄音')
    await press(page, '刪除')

    await expect(page.getByText('沒有送出，請再試一次')).toBeVisible()
    await expect(page.getByRole('button', { name: '播放 00:06' }).first()).toBeVisible()
})

test('找不到這場會議、會議的功能沒有開時寫一句說明；分頁列沒有會議（#443）', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/meetings/no-such-meeting')

    await expect(page.getByText('找不到這場會議')).toBeVisible()
    await expect(page.getByRole('link', { name: PAGES.meeting.name })).toHaveCount(0)
})
