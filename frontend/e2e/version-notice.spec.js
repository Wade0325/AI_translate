import { test, expect } from './support/test.js'
import { reply } from './support/backend.js'
import { MEETING, correctionsBackend, openCorrection, rowAt } from './support/correction.js'
import { AUDIO, addAudio, correctionPage, openPage, showTab } from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

/** 伺服器換了版本，這一頁還是原本那一版的畫面：頁首底下的提示（#379）。 */
const notice = (page) => page.getByText('版本已變更')
const refreshButton = (page) => page.getByRole('button', { name: '重新整理' })

const homepage = (url) => url.pathname === '/'
/**
 * 伺服器換成某一個版本：首頁用到的建置產物是那一版的。這裡跑的是 Vite 的開發模式，頁面本身沒有建置產物，重新整理拿到的
 * 畫面也不會真的換，所以只換首頁。
 */
const serveVersion = (page, hash) => page.route(homepage, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!DOCTYPE html><script type="module" crossorigin src="/assets/index-${hash}.js"></script><div id="root"></div>`,
}))
const anotherVersion = (page) => serveVersion(page, 'BBBBBBBB')
/** 伺服器關著：連不上。 */
const closeServer = (page) => page.route(homepage, (route) => route.abort('connectionrefused'))

/** 從別的程式回到瀏覽器：視窗重新得到焦點。 */
const focusWindow = (page) => page.evaluate(() => window.dispatchEvent(new Event('focus')))

/**
 * 打開一頁（open），等它問過伺服器現在是哪一版：還沒回答之前，切回來不會再問一次。
 *
 * 回傳的物件一直記著問了幾次（sent）、回答或連不上幾次（answered）：在頁面上抓首頁才算，打開頁面的那一次不算。
 */
async function openAndAsk(page, open) {
    const asks = { sent: 0, answered: 0 }
    const isAsk = (request) => request.resourceType() === 'fetch' && homepage(new URL(request.url()))
    page.on('request', (request) => { if (isAsk(request)) asks.sent += 1 })
    for (const event of ['requestfinished', 'requestfailed']) {
        page.on(event, (request) => { if (isAsk(request)) asks.answered += 1 })
    }
    await open()
    await expect.poll(() => asks.answered).toBe(1)
    return asks
}
/** 等第 count 次回答，再等畫面照它更新完。 */
async function waitForAnswer(page, asks, count) {
    await expect.poll(() => asks.answered).toBe(count)
    await page.waitForTimeout(100)
}

test('分頁開著的時候伺服器換了版本：切回來就提示，選好的檔案都還在；按了才重新整理', async ({ page, mockBackend }) => {
    await mockBackend()
    const asks = await openAndAsk(page, () => openPage(page, PAGES.transcribe))
    await addAudio(page)
    await page.evaluate(() => { window.sameLoad = true })
    await showTab(page, false)
    await anotherVersion(page)

    await showTab(page, true)

    await expect(notice(page)).toBeVisible()
    expect(asks.sent).toBe(2) // 打開時、切回來時；看不見的時候不問
    await expect(page.getByText(AUDIO.name)).toBeVisible()
    expect(await page.evaluate(() => window.sameLoad)).toBe(true)

    await Promise.all([page.waitForEvent('load'), refreshButton(page).click()])

    await expect(page).toHaveURL(PAGES.transcribe.path)
    expect(await page.evaluate(() => window.sameLoad)).toBeUndefined()
})

test('去別的程式做事再回來，分頁一直看得見：視窗得到焦點時也問', async ({ page, mockBackend }) => {
    await mockBackend()
    await openAndAsk(page, () => openPage(page, PAGES.history))
    await anotherVersion(page)

    await focusWindow(page)

    await expect(notice(page)).toBeVisible()
})

test('伺服器還沒回答之前不再問：切回分頁時，看得見與得到焦點的事件連著來', async ({ page, mockBackend }) => {
    await mockBackend()
    const asks = await openAndAsk(page, () => openPage(page, PAGES.history))
    await anotherVersion(page)

    await page.evaluate(() => {
        document.dispatchEvent(new Event('visibilitychange'))
        window.dispatchEvent(new Event('focus'))
        window.dispatchEvent(new Event('focus'))
    })

    await expect(notice(page)).toBeVisible()
    expect(asks.sent).toBe(2)
})

test('一打開就是舊的畫面：按上一頁、還原上次的分頁時，瀏覽器用的是它存著的那一份', async ({ page, mockBackend }) => {
    await mockBackend()
    await anotherVersion(page)

    await openPage(page, PAGES.settings)

    await expect(notice(page)).toBeVisible()
})

test('提示在頁首底下自己佔一條，不蓋住內容；捲到下面時停在最上面，照樣看得到', async ({ page, mockBackend }) => {
    await mockBackend()
    await openAndAsk(page, () => openPage(page, PAGES.settings))
    await expect(page.getByRole('heading', { name: PAGES.settings.title })).toBeVisible()
    const content = page.locator('.ant-layout-content')
    const contentTop = (await content.boundingBox()).y
    await anotherVersion(page)
    await focusWindow(page)
    await expect(notice(page)).toBeInViewport()
    // 內容往下讓出提示的高度，不是被蓋住
    const strip = await page.getByRole('status').boundingBox()
    expect(strip.y).toBe(contentTop)
    expect((await content.boundingBox()).y).toBe(contentTop + strip.height)

    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))

    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(strip.y + strip.height)
    await expect(notice(page)).toBeInViewport()
    await expect(refreshButton(page)).toBeInViewport()
})

test('捲到下面時才出現：內容照樣往下讓出一條，原本看得到的不會被蓋住，表格固定在右邊的欄也不會畫到它上面', async ({ page, mockBackend }) => {
    const items = Array.from({ length: 10 }, (_, i) => ({
        task_uuid: `task-${i}`, original_filename: `客戶訪談_${i}.wav`, status: 'COMPLETED', model_used: 'moss-align', total_tokens: 0, cost: 0,
        request_timestamp: '2026-10-20T10:00:00', completed_at: '2026-10-20T10:03:00', audio_duration_seconds: 300, is_batch: false,
    }))
    await mockBackend({ routes: { 'GET /history': { items, total: 10, page: 1, page_size: 10, total_pages: 1 } } })
    await page.setViewportSize({ width: 1280, height: 420 })
    await openAndAsk(page, () => openPage(page, PAGES.history))
    const topRow = page.getByRole('row', { name: '客戶訪談_1.wav' })
    await topRow.evaluate((row) => window.scrollBy(0, row.getBoundingClientRect().top))
    expect((await topRow.boundingBox()).y).toBeCloseTo(0, 0)
    await anotherVersion(page)

    await focusWindow(page)

    const strip = page.getByRole('status')
    await expect(strip).toBeInViewport({ ratio: 1 })
    expect((await topRow.boundingBox()).y).toBeCloseTo((await strip.boundingBox()).height, 0)
    const paintedOver = await strip.evaluate((element) => {
        const { left, width, top, height } = element.getBoundingClientRect()
        return Array.from({ length: Math.floor(width / 10) }, (_, i) => left + i * 10 + 5)
            .filter((x) => !element.contains(document.elementFromPoint(x, top + height / 2)))
    })
    expect(paintedOver).toEqual([])
})

test('伺服器還是同一個版本：不提示', async ({ page, mockBackend }) => {
    await mockBackend()
    const asks = await openAndAsk(page, () => openPage(page, PAGES.history))
    // 這一頁載入過 AAAAAAAA 那一版的程式
    await page.route('**/assets/index-AAAAAAAA.js', (route) => route.fulfill({ contentType: 'text/javascript', body: '' }))
    await page.addScriptTag({ url: '/assets/index-AAAAAAAA.js' })
    await serveVersion(page, 'AAAAAAAA')

    await focusWindow(page)

    await waitForAnswer(page, asks, 2)
    await expect(notice(page)).toHaveCount(0)
})

test('伺服器關著，問不到：當沒事，下次再問；提示已經出現時也收起來，這時重新整理只會看到連線錯誤', async ({ page, mockBackend }) => {
    await mockBackend()
    const asks = await openAndAsk(page, () => openPage(page, PAGES.history))

    await closeServer(page)
    await focusWindow(page)
    await waitForAnswer(page, asks, 2)
    await expect(notice(page)).toHaveCount(0)

    await anotherVersion(page)
    await focusWindow(page)
    await expect(notice(page)).toBeVisible()

    await closeServer(page)
    await focusWindow(page)
    await expect(notice(page)).toHaveCount(0)
})

const PATCH = 'PATCH /transcripts/task-1/segments/:seg_key'
const editor = (page) => page.getByLabel('片段的文字')
/** 校正頁：改第一句，字打好了還沒存。 */
async function typeInFirstSegment(page, text) {
    await rowAt(page, 0).locator('.correction-text').click()
    await editor(page).fill(text)
}
/** 按「重新整理」；瀏覽器問要不要離開（beforeunload）時照 answer 回答：'accept' 離開，'dismiss' 留下。沒有問就算失敗。 */
async function refreshAndAnswer(page, answer) {
    const asked = page.waitForEvent('dialog').then(async (question) => {
        await question[answer]()
        return question.type()
    })
    await refreshButton(page).click()
    expect(await asked).toBe('beforeunload')
}

test('校正頁有存不進去的字：按重新整理先問，選留下就什麼都不變，選離開才重新整理', async ({ page, mockBackend }) => {
    const fake = correctionsBackend(MEETING)
    const failing = { ...fake.routes, [PATCH]: reply(500, { detail: 'Internal Server Error' }) }
    await openAndAsk(page, () => openCorrection(page, mockBackend, { routes: failing }))
    await typeInFirstSegment(page, '大家早安，今天先看新的畫面。')
    await editor(page).press('Enter')
    await expect(rowAt(page, 0)).toContainText('沒有存到')
    await anotherVersion(page)
    await focusWindow(page)
    await expect(notice(page)).toBeVisible()

    await refreshAndAnswer(page, 'dismiss')
    await expect(rowAt(page, 0)).toContainText('大家早安，今天先看新的畫面。')
    await expect(notice(page)).toBeVisible()

    await Promise.all([page.waitForEvent('load'), refreshAndAnswer(page, 'accept')])
    await expect(page).toHaveURL(correctionPage('task-1').path)
    await expect(rowAt(page, 0)).toContainText('大家早安，今天先看進度。')
})

test('校正頁字打到一半就按重新整理：按下去的時候先存；還沒存完也先問', async ({ page, mockBackend }) => {
    const fake = correctionsBackend(MEETING)
    let finishSaving = () => {}
    const saving = new Promise((resolve) => { finishSaving = resolve })
    const save = async (request) => { await saving; return fake.routes[PATCH](request) }
    await openAndAsk(page, () => openCorrection(page, mockBackend, { routes: { ...fake.routes, [PATCH]: save } }))
    await typeInFirstSegment(page, '大家早安，今天先看新的畫面。')
    await anotherVersion(page)
    await focusWindow(page)
    await expect(notice(page)).toBeVisible()

    await refreshAndAnswer(page, 'dismiss')
    finishSaving()
    await expect(rowAt(page, 0)).toContainText('已存')

    await Promise.all([page.waitForEvent('load'), refreshButton(page).click()])
    await expect(rowAt(page, 0)).toContainText('大家早安，今天先看新的畫面。')
})
