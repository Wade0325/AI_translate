import { test, expect } from './support/test.js'
import { reply } from './support/backend.js'
import {
    LONG_RECORDING, MEETING, correctionsBackend, currentRow, highlight, openCorrection, openOutside, playerTime, row, rowAt,
    segment,
} from './support/correction.js'
import { PAGES } from '../src/constants/pages.js'

/**
 * 校正頁放在別的頁面裡（#425）：外面告訴它返回到哪、從哪裡開始，也問得到它停在哪、有沒有還沒存好的字。用假的外面
 * （support/correction-outside.jsx）代替之後的「已完成」與會議頁。
 */

const MEETING_PAGE = { name: '會議', path: '/meetings/7' }

/** 外面問校正頁停在哪。 */
const position = (page) => page.evaluate(() => window.outside.position())
/** 切到別的分頁再切回來：離開前問停在哪，收掉校正頁，再打開時原樣給回去。回離開時的位置。 */
async function leaveAndComeBack(page) {
    const startAt = await position(page)
    await page.evaluate(() => window.outside.close())
    // 真的收掉了才再打開：連著做時 React 只當成換了 props，校正頁一直開著
    await expect(page.getByLabel('片段列表')).toHaveCount(0)
    await page.evaluate((given) => window.outside.open({ back: null, startAt: given }), startAt)
    return startAt
}
/** 外面問有沒有還沒存好的字。 */
const unsaved = (page) => page.evaluate(() => window.outside.unsaved())
const editor = (page) => page.getByLabel('片段的文字')
/** 播放位置換到第 seconds 秒，和播到那裡一樣：列表跟著走，目前這個片段不換。 */
const playUntil = (page, seconds) => page.locator('audio').evaluate((a, t) => { a.currentTime = t }, seconds)

test('返回到外面給的地方；app 裡是 History', async ({ page, mockBackend }) => {
    await openOutside(page, mockBackend, { back: MEETING_PAGE })
    await expect(row(page, '大家早安')).toBeVisible()
    await page.getByRole('link', { name: '會議' }).click()
    await expect(page).toHaveURL('/meetings/7')

    await openCorrection(page, mockBackend)
    await page.getByRole('main').getByRole('link', { name: PAGES.history.name }).click()
    await expect(page).toHaveURL(PAGES.history.path)
})

test('外面沒有給返回的地方時，沒有返回的連結', async ({ page, mockBackend }) => {
    await openOutside(page, mockBackend, { back: null })
    await expect(row(page, '大家早安')).toBeVisible()
    await expect(page.getByRole('link')).toHaveCount(0)
})

test('校正頁開不起來時，也是回到外面給的地方', async ({ page, mockBackend }) => {
    const gone = { routes: { 'GET /transcripts/task-1': reply(404, { detail: '找不到此任務紀錄' }) } }
    await openOutside(page, mockBackend, { back: MEETING_PAGE }, gone)
    await page.getByRole('link', { name: '回到 會議' }).click()
    await expect(page).toHaveURL('/meetings/7')

    await openOutside(page, mockBackend, { back: null }, gone)
    await expect(page.getByText(`找不到這個任務，可能已經在 ${PAGES.history.name} 刪掉了。`)).toBeVisible()
    await expect(page.getByRole('link')).toHaveCount(0)
})

test.describe('外面問它停在哪，原樣給回去就回到那裡', () => {
    test('邊聽邊看，框還留在前面：回來時停在正在唸的片段', async ({ page, mockBackend }) => {
        await openOutside(page, mockBackend, { back: null }, LONG_RECORDING)
        await expect.poll(() => playerTime(page)).toBe(0)
        await playUntil(page, 74.8)
        await expect(highlight(page, '第 150 句')).toBeInViewport()

        const left = await leaveAndComeBack(page)
        expect(left).toEqual({ segKey: '0.0000', seconds: 74.8, follow: 'now' })
        await expect.poll(() => playerTime(page)).toBe(74.8)
        await expect(highlight(page, '第 150 句')).toBeInViewport()
        await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
        expect(await position(page)).toEqual(left)
    })

    test('播放停在後面，用尋找跳到前面、點了那個片段在改：回來時停在那個片段', async ({ page, mockBackend }) => {
        await openOutside(page, mockBackend, { back: null, startAt: { segKey: '0.0149', seconds: 74.8 } }, LONG_RECORDING)
        await expect(currentRow(page)).toContainText('第 150 句')
        await page.keyboard.press('Control+f')
        await page.getByRole('textbox', { name: '尋找', exact: true }).fill('第 21 句')
        // 點行的空白處，不點字：點了字會從那個字開始播
        await row(page, '第 21 句').click({ position: { x: 2, y: 2 } })
        await expect(currentRow(page)).toContainText('第 21 句')
        await page.keyboard.press('Enter')
        await expect(editor(page)).toBeFocused()

        const left = await leaveAndComeBack(page)
        expect(left).toEqual({ segKey: '0.0020', seconds: 74.8 })
        await expect.poll(() => playerTime(page)).toBe(74.8)
        await expect(currentRow(page)).toContainText('第 21 句')
        await expect(currentRow(page)).toBeInViewport()
        await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toBeVisible()
        expect(await position(page)).toEqual(left)
    })

    for (const [name, leaveEditor] of [
        ['文字框還開著', async () => {}],
        // 按分頁時，文字框先失去焦點、存起來，外面才問
        ['按分頁離開，文字框先失去焦點', (page) => editor(page).blur()],
    ]) {
        test(`正在改字時離開，播放已經走到後面（${name}）：回來時停在改的片段`, async ({ page, mockBackend }) => {
            await openOutside(page, mockBackend, { back: null, startAt: { segKey: '0.0100' } }, LONG_RECORDING)
            await expect.poll(() => playerTime(page)).toBe(50)
            await page.keyboard.press('Enter')
            await expect(editor(page)).toBeFocused()
            await playUntil(page, 74.8)
            await expect(page.getByLabel('目前時間與總長')).toHaveText('01:14 / 01:40')
            await leaveEditor(page)

            const left = await leaveAndComeBack(page)
            await expect.poll(() => playerTime(page)).toBe(74.8)
            await expect(currentRow(page)).toContainText('第 101 句')
            await expect(currentRow(page)).toBeInViewport()
            // 什麼都沒做又離開，也還是這裡
            expect(await position(page)).toEqual(left)

            // 和離開前一樣還跟著播放：接著播，唸到下一個片段列表就跟過去
            await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
            await page.getByRole('button', { name: '播放' }).click()
            await expect(page.locator('[data-active]')).toBeInViewport()
            expect((await position(page)).follow).toBe('now')
        })
    }

    test('正在唸的片段被篩選掉了：回來時停在目前這個片段', async ({ page, mockBackend }) => {
        const segments = LONG_RECORDING.segments.map((s, i) => (i === 20 ? { ...s, review_state: 'flagged' } : s))
        await openOutside(page, mockBackend, { back: null, startAt: { segKey: '0.0149', seconds: 74.8 } }, { ...LONG_RECORDING, segments })
        await expect.poll(() => playerTime(page)).toBe(74.8)
        await page.getByText('只看待查的 1').click()
        await expect(currentRow(page)).toContainText('第 21 句')

        const left = await leaveAndComeBack(page)
        await expect.poll(() => playerTime(page)).toBe(74.8)
        await expect(currentRow(page)).toContainText('第 21 句')
        await expect(currentRow(page)).toBeInViewport()
        expect(await position(page)).toEqual(left)
    })

    test('剛打開、什麼都還沒做就離開：回來時和平常一樣', async ({ page, mockBackend }) => {
        await openOutside(page, mockBackend, { back: null })
        await expect(row(page, '大家早安')).toBeVisible()

        const left = await leaveAndComeBack(page)
        expect(left).toEqual({ segKey: '0.0000', seconds: 0, follow: 'now' })
        await expect(currentRow(page)).toContainText('大家早安')
        // 第一個片段在 0.5 秒開口：從頭播時照樣跟著，不會出現「回到正在播放的片段」
        await expect.poll(() => playerTime(page)).toBe(0)
        await playUntil(page, 4.5)
        await expect(highlight(page, '前端的校正頁')).toHaveCount(1)
        await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
    })
})

test('給的位置只在打開時看一次：之後換了也不動，換 key 才從新的位置開始', async ({ page, mockBackend }) => {
    const open = (props) => page.evaluate((given) => window.outside.open(given), { back: null, ...props })
    await openOutside(page, mockBackend, { back: null, key: 'first', startAt: { segKey: '0.0149' } }, LONG_RECORDING)
    await expect.poll(() => playerTime(page)).toBe(74.5)

    await open({ key: 'first', startAt: { segKey: '0.0020' }, back: MEETING_PAGE })
    await expect(page.getByRole('link', { name: '會議' })).toBeVisible()
    await expect(currentRow(page)).toContainText('第 150 句')
    expect(await playerTime(page)).toBe(74.5)

    await open({ key: 'second', startAt: { segKey: '0.0020' } })
    await expect(currentRow(page)).toContainText('第 21 句')
    await expect(currentRow(page)).toBeInViewport()
    await expect.poll(() => playerTime(page)).toBe(10)
})

test.describe('給的位置不會因為還沒讀到、讀不到就丟掉', () => {
    const startAt = { segKey: '0.0149', seconds: 74.8, follow: 'now' }
    const never = () => new Promise(() => {})
    const AUDIO = 'GET /transcripts/task-1/audio'

    test('錄音還沒讀到就離開', async ({ page, mockBackend }) => {
        await openOutside(page, mockBackend, { back: null, startAt }, { ...LONG_RECORDING, audio: false, routes: { [AUDIO]: never } })
        await expect(currentRow(page)).toContainText('第 150 句')
        expect(await position(page)).toEqual(startAt)
    })

    test('片段還沒讀到就離開', async ({ page, mockBackend }) => {
        const backend = await openOutside(page, mockBackend, { back: null, startAt }, { routes: { 'GET /transcripts/task-1': never } })
        await expect.poll(() => backend.requests.length).toBeGreaterThan(0)
        expect(await position(page)).toEqual(startAt)
    })

    for (const [name, given, shown] of [
        ['正跟著播放', { segKey: '0.0000', seconds: 74.8, follow: 'now' }, '第 150 句'],
        ['正在改字', { segKey: '0.0100', seconds: 74.8, follow: 'next' }, '第 101 句'],
        ['沒有跟著播放', { segKey: '0.0100', seconds: 74.8 }, '第 101 句'],
    ]) {
        test(`錄音讀不到（上次離開時${name}）`, async ({ page, mockBackend }) => {
            const gone = { [AUDIO]: reply(404, { detail: '音檔已不存在（未保留或已超過保留期限）' }) }
            await openOutside(page, mockBackend, { back: null, startAt: given }, { ...LONG_RECORDING, audio: false, routes: gone })
            await expect(page.getByRole('status')).toHaveText('保留音檔無法播放；文字照樣可以校正')
            await expect(row(page, shown)).toBeInViewport()
            expect(await position(page)).toEqual(given)
        })
    }

    test('保留音檔已經不在：換到別的片段，回來時停在那個片段', async ({ page, mockBackend }) => {
        const fields = { ...LONG_RECORDING.fields, audio_available: false }
        await openOutside(page, mockBackend, { back: null }, { ...LONG_RECORDING, fields })
        await page.getByLabel('片段列表').evaluate((list) => { list.scrollTop = list.scrollHeight / 2 })
        const middle = page.locator('[data-index="100"]')
        await middle.click({ position: { x: 2, y: 2 } })
        await expect(currentRow(page)).toContainText('第 101 句')

        await leaveAndComeBack(page)
        await expect(currentRow(page)).toContainText('第 101 句')
        await expect(currentRow(page)).toBeInViewport()
    })
})

test.describe('外面問有沒有還沒存好的字', () => {
    const PATCH = 'PATCH /transcripts/task-1/segments/:seg_key'
    const NAME = 'PUT /transcripts/task-1/speakers/:speaker/name'
    /** 沒有逐字時間的片段（Gemini）：點文字只開始改，不會跳播。 */
    const PLAIN = MEETING.map((s) => segment(s.seq, s.start, s.end, s.speaker, s.text, { words: false }))
    const startEditing = (page, index) => rowAt(page, index).locator('.correction-text').click()

    /** 打開校正頁；server.answer 決定存的時候怎麼回：'ok'、'down'（連不上），或等 server.release() 才回的 'slow'。 */
    async function openWithServer(page, mockBackend) {
        const fake = correctionsBackend(PLAIN)
        const server = { answer: 'ok', release: () => {} }
        const handle = (key) => async (request) => {
            const { answer } = server
            if (answer === 'slow') await new Promise((resolve) => { server.release = resolve })
            return answer === 'down' ? reply(500, { detail: 'Internal Server Error' }) : fake.routes[key](request)
        }
        await openOutside(page, mockBackend, { back: null }, {
            segments: PLAIN, routes: { ...fake.routes, [PATCH]: handle(PATCH), [NAME]: handle(NAME) },
        })
        await expect(rowAt(page, 0)).toBeVisible()
        return server
    }

    test('打了還沒送出、正在存、存好了', async ({ page, mockBackend }) => {
        const server = await openWithServer(page, mockBackend)
        expect(await unsaved(page)).toBeNull()

        // 文字框打開了、還沒改，或改回原本的樣子，都不算
        await startEditing(page, 1)
        await expect(editor(page)).toBeFocused()
        expect(await unsaved(page)).toBeNull()
        await editor(page).fill('前端的校正頁可以改字了。')
        expect(await unsaved(page)).toBe('typing')
        await editor(page).fill('前端的校正頁可以播放了。')
        expect(await unsaved(page)).toBeNull()

        await editor(page).fill('前端的校正頁可以改字了。')
        server.answer = 'slow'
        await editor(page).press('Enter')
        await expect(rowAt(page, 1)).toContainText('存檔中')
        expect(await unsaved(page)).toBe('saving')
        server.release()
        await expect(rowAt(page, 1)).toContainText('已存')
        expect(await unsaved(page)).toBeNull()

        // 按 Esc 放棄的不算；下一次打開時也不會記得上一次打的
        await startEditing(page, 2)
        await editor(page).fill('不要了')
        await editor(page).press('Escape')
        expect(await unsaved(page)).toBeNull()
        await startEditing(page, 2)
        await expect(editor(page)).toHaveValue('等一下。')
        expect(await unsaved(page)).toBeNull()
    })

    test('沒存進去的；放棄之後就沒有了', async ({ page, mockBackend }) => {
        const server = await openWithServer(page, mockBackend)
        server.answer = 'down'
        await startEditing(page, 1)
        await editor(page).fill('前端的校正頁可以改字了。')
        await editor(page).press('Enter')
        await expect(rowAt(page, 1).getByRole('alert')).toContainText('沒有存到')
        expect(await unsaved(page)).toBe('failed')

        await rowAt(page, 1).getByRole('button', { name: '放棄' }).click()
        await expect(rowAt(page, 1).getByRole('alert')).toHaveCount(0)
        expect(await unsaved(page)).toBeNull()
    })

    test('同時有好幾種時說最要緊的', async ({ page, mockBackend }) => {
        const server = await openWithServer(page, mockBackend)
        server.answer = 'slow'
        await startEditing(page, 0)
        await editor(page).fill('大家午安，今天先看進度。')
        await editor(page).press('Enter')
        await expect(rowAt(page, 0)).toContainText('存檔中')
        await startEditing(page, 1)
        await editor(page).fill('前端的校正頁可以改字了。')
        expect(await unsaved(page)).toBe('typing')

        server.answer = 'down'
        await editor(page).press('Enter')
        await expect(rowAt(page, 1).getByRole('alert')).toContainText('沒有存到')
        await startEditing(page, 3)
        await editor(page).fill('點一個字就從那裡開始。')
        expect(await unsaved(page)).toBe('failed')
    })

    test('正在取的說話者名稱', async ({ page, mockBackend }) => {
        const server = await openWithServer(page, mockBackend)
        const dialog = page.getByRole('dialog')
        const nameInput = dialog.getByRole('textbox', { name: '說話者名稱' })
        await rowAt(page, 0).locator('.correction-speaker').click()
        await page.getByRole('menuitem', { name: '替 S0 取名字…', exact: true }).click()
        await expect(nameInput).toBeFocused()
        expect(await unsaved(page)).toBeNull()

        await nameInput.fill('王小明')
        expect(await unsaved(page)).toBe('typing')
        server.answer = 'down'
        await nameInput.press('Enter')
        await expect(dialog.getByRole('alert')).toContainText('連不上 Mimiji')
        expect(await unsaved(page)).toBe('failed')

        // 同一個名稱再存一次：上一次沒存進去的原因還寫著，但這一次正在存
        server.answer = 'slow'
        await nameInput.press('Enter')
        await expect.poll(() => unsaved(page)).toBe('saving')
        server.release()
        await expect(dialog).toHaveCount(0)
        expect(await unsaved(page)).toBeNull()
    })
})
