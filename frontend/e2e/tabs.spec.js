import { test, expect } from './support/test.js'
import { LONG_RECORDING, MEETING, openCorrection, playerTime, rowAt, transcript } from './support/correction.js'
import { litTab, tab, tabStrip } from './support/steps.js'

const A_MEETING = {
    id: '7', title: '產品週會', held_at: '2026-12-22T14:30:00', duration_seconds: 3780, participants: ['王小明'],
    status: 'completed', error_code: null, minutes: null, files: [],
}

const record = (i) => ({
    task_uuid: `task-${i}`, original_filename: `訪談_${i}.wav`, status: 'COMPLETED', model_used: 'moss-align', total_tokens: 0, cost: 0,
    request_timestamp: '2026-12-20T10:00:00', completed_at: '2026-12-20T10:03:00', audio_duration_seconds: 300, is_batch: false,
})
const historyOf = (items) => ({ items, total: items.length, page: 1, page_size: 10, total_pages: 1 })

for (const { path, name, content } of [
    { path: '/transcribe', name: '加入檔案', content: (main) => main.getByText('Drag audio or video files here') },
    { path: '/tasks', name: '轉錄中', content: (main) => main.getByText('目前沒有進行中或最近完成的任務') },
    { path: '/history', name: '已完成', content: (main) => main.getByPlaceholder('搜尋檔案名稱...') },
    { path: '/settings', name: '設定', content: (main) => main.getByText('About') },
    { path: '/result', name: '已完成', content: (main) => main.getByText('尚無完成的轉錄紀錄') },
    { path: '/correction/task-1', name: '已完成', content: (main) => main.getByText('大家早安，今天先看進度。') },
]) {
    test(`舊的書籤 ${path} 照樣打得開，亮著「${name}」`, async ({ page, mockBackend }) => {
        await mockBackend({ routes: { 'GET /transcripts/task-1': transcript('task-1', MEETING, { audio_available: false }) } })

        await page.goto(path)

        await expect(content(page.getByRole('main'))).toBeVisible()
        await expect(page).toHaveURL(path)
        await expect(tabStrip(page).getByRole('link')).toHaveText(['加入檔案', '轉錄中', '已完成', '設定'])
        await expect(litTab(page)).toHaveText(name)
        const strip = await tabStrip(page).boundingBox()
        expect((await page.getByRole('main').boundingBox()).y).toBe(strip.y + strip.height)
    })
}

for (const { path, title } of [{ path: '/billing', title: 'Usage & Billing' }, { path: '/meetings/7', title: '會議' }]) {
    test(`${path} 不屬於任何分頁：一個都不亮，照舊寫標題`, async ({ page, mockBackend }) => {
        await mockBackend({ routes: { 'GET /meetings/:meeting_id': A_MEETING } })

        await page.goto(path)

        await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
        await expect(tab(page, '加入檔案')).toBeVisible()
        await expect(litTab(page)).toHaveCount(0)
    })
}

test('校正頁的片段清單從上面的工具列一直到視窗的最下面，清單在裡面捲', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, LONG_RECORDING)
    await expect(rowAt(page, 0)).toBeInViewport()

    const { y, height } = await page.getByLabel('片段列表').boundingBox()

    expect(y + height).toBe(page.viewportSize().height)
    expect(height).toBeGreaterThan(page.viewportSize().height / 2)
    expect(await page.evaluate(() => document.documentElement.scrollHeight - window.innerHeight)).toBe(0)
})

test('停在分頁上按左右鍵換分頁，到頭就繞回來，焦點跟著走', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/transcribe')
    await tab(page, '加入檔案').focus()

    for (const { key, path, name } of [
        { key: 'ArrowRight', path: '/tasks', name: '轉錄中' },
        { key: 'ArrowRight', path: '/history', name: '已完成' },
        { key: 'ArrowRight', path: '/transcribe', name: '加入檔案' },
        { key: 'ArrowLeft', path: '/history', name: '已完成' },
        { key: 'ArrowLeft', path: '/tasks', name: '轉錄中' },
    ]) {
        await page.keyboard.press(key)

        await expect(page).toHaveURL(path)
        await expect(litTab(page)).toHaveText(name)
        await expect(tab(page, name)).toBeFocused()
    }
})

test('按著 Alt、Ctrl、Shift 或 Windows 鍵時，左右鍵不換分頁', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/transcribe')
    await tab(page, '加入檔案').focus()

    for (const modifier of ['Alt', 'Control', 'Shift', 'Meta']) await page.keyboard.press(`${modifier}+ArrowRight`)
    await page.keyboard.press('ArrowRight')

    await expect(page).toHaveURL('/tasks')
})

test('在校正頁按左右鍵照舊倒退、前進；點分頁離開再按上一頁回來也一樣', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend)
    const pressRight = async () => {
        await expect.poll(() => playerTime(page)).toBe(0)
        await page.keyboard.press('ArrowRight')
        await expect.poll(() => playerTime(page)).toBeCloseTo(3, 1)
        await expect(page).toHaveURL('/correction/task-1')
    }
    await pressRight()

    await tab(page, '轉錄中').click()
    await expect(litTab(page)).toHaveText('轉錄中')
    await page.goBack()

    await pressRight()
})

test('重新整理、按上一頁都停在原本的分頁', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/transcribe')
    for (const name of ['轉錄中', '已完成']) {
        await tab(page, name).click()
        await expect(litTab(page)).toHaveText(name)
    }

    await page.reload()
    await expect(page).toHaveURL('/history')
    await expect(litTab(page)).toHaveText('已完成')

    await page.goBack()
    await expect(page).toHaveURL('/tasks')
    await expect(litTab(page)).toHaveText('轉錄中')
    await page.goBack()
    await expect(page).toHaveURL('/transcribe')
    await expect(litTab(page)).toHaveText('加入檔案')
})

test('分頁列不跟著內容捲走；用鍵盤往回走時，停著的地方不會被它蓋住', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /history': historyOf(Array.from({ length: 10 }, (_, i) => record(i))) } })
    await page.setViewportSize({ width: 1280, height: 420 })
    await page.goto('/history')
    await page.getByRole('row', { name: '訪談_9.wav' }).getByRole('button').last().focus()

    const strip = await tabStrip(page).boundingBox()
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(400)
    expect(strip.y).toBe(0)
    const focusedTop = () => page.evaluate(() => {
        const { activeElement } = document
        return activeElement.closest('nav') ? null : activeElement.getBoundingClientRect().top
    })
    const tops = []
    for (let top = await focusedTop(); top !== null; top = await focusedTop()) {
        tops.push(top)
        await page.keyboard.press('Shift+Tab')
    }
    expect(tops.length).toBeGreaterThan(10)
    expect(Math.min(...tops)).toBeGreaterThan(strip.height - 1)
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

test('視窗窄時分頁列照樣放得下，沒有左右捲軸', async ({ page, mockBackend }) => {
    await mockBackend()
    await page.goto('/history')

    for (const width of [360, 480, 600, 601, 800]) {
        await page.setViewportSize({ width, height: 740 })

        expect(await tabLayout(page), `視窗寬 ${width}`).toEqual({ pageWidth: width, allInside: true, noneOverlap: true })
    }
})
