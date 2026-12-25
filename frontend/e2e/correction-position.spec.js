import { test, expect } from './support/test.js'
import { reply } from './support/backend.js'
import { LONG_RECORDING, audioState, currentRow, highlight, openCorrection, playerTime, row } from './support/correction.js'

/**
 * 校正頁從給的位置開始（#425）：網址帶哪個片段、哪一秒，打開就停在那裡；沒有給、給的不對時和平常一樣。
 */

test('網址帶哪個片段、哪一秒：打開就停在那裡，列表捲到那個片段，不自己開始播', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: '?segment=0.0149&t=74.8' })

    await expect(currentRow(page)).toContainText('第 150 句')
    await expect(currentRow(page)).toBeInViewport()
    await expect(highlight(page, '第 150 句')).toHaveCount(1)
    await expect(page.getByLabel('目前時間與總長')).toHaveText('01:14 / 01:40')
    await expect.poll(() => playerTime(page)).toBe(74.8)
    expect((await audioState(page)).paused).toBe(true)

    // 按播放就從那一秒接著播，列表跟著走
    await page.getByRole('button', { name: '播放' }).click()
    await expect.poll(() => playerTime(page)).toBeGreaterThan(75.5)
    await expect(page.locator('[data-active]')).toBeInViewport()
    await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
})

test('網址只帶哪個片段：從它的開頭開始', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: '?segment=0.0149' })

    await expect(currentRow(page)).toContainText('第 150 句')
    await expect(currentRow(page)).toBeInViewport()
    await expect.poll(() => playerTime(page)).toBe(74.5)
})

for (const [name, t] of [['不是數字', 'NaN'], ['是負的', '-5'], ['比錄音長', '999']]) {
    test(`網址帶的秒數${name}時當成沒有給：從那個片段的開頭開始，頁面照常能用`, async ({ page, mockBackend }) => {
        await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: `?segment=0.0149&t=${t}` })

        await expect(currentRow(page)).toContainText('第 150 句')
        await expect(currentRow(page)).toBeInViewport()
        await expect.poll(() => playerTime(page)).toBe(74.5)
        await page.getByRole('button', { name: '播放' }).click()
        await expect.poll(() => playerTime(page)).toBeGreaterThan(74.5)
    })
}

for (const [name, query] of [['沒有帶位置', ''], ['帶的片段不在這個任務裡', '?segment=9.0001&t=74.8']]) {
    test(`網址${name}時和平常一樣：從第一個片段、錄音的開頭開始`, async ({ page, mockBackend }) => {
        await openCorrection(page, mockBackend, { ...LONG_RECORDING, query })

        await expect(currentRow(page)).toContainText('第 1 句')
        await expect.poll(() => playerTime(page)).toBe(0)
        await expect(page.getByLabel('目前時間與總長')).toHaveText('00:00 / 01:40')
        expect(await page.getByLabel('片段列表').evaluate((list) => list.scrollTop)).toBe(0)
        await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
    })
}

test('播放停在別的地方時，停在給的片段，不跟著播放；按「回到正在播放的片段」才過去', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: '?segment=0.0149&t=20.2' })

    await expect(currentRow(page)).toContainText('第 150 句')
    // 捲到列表中間，前後的片段也看得到
    for (const text of ['第 149 句', '第 150 句', '第 151 句']) await expect(row(page, text)).toBeInViewport({ ratio: 1 })
    await expect.poll(() => playerTime(page)).toBe(20.2)
    await page.getByRole('button', { name: '回到正在播放的片段' }).click()
    await expect(highlight(page, '第 41 句')).toBeInViewport()
})

test('離開時正跟著播放的，停在正在唸的片段；目前這個片段還在原本的地方', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: '?segment=0.0001&t=74.8&follow=now' })

    await expect(highlight(page, '第 150 句')).toBeInViewport()
    await expect.poll(() => playerTime(page)).toBe(74.8)
    await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
    // 目前這個片段在前面，按 ↓ 從它的下一個開始
    await page.keyboard.press('ArrowDown')
    await expect(currentRow(page)).toContainText('第 3 句')
})

test('離開時正在改字的，停在改的片段；接著播，唸到下一個片段才跟過去', async ({ page, mockBackend }) => {
    await openCorrection(page, mockBackend, { ...LONG_RECORDING, query: '?segment=0.0149&t=20.2&follow=next' })

    await expect.poll(() => playerTime(page)).toBe(20.2)
    await expect(currentRow(page)).toContainText('第 150 句')
    await expect(currentRow(page)).toBeInViewport()
    await expect(page.getByRole('button', { name: '回到正在播放的片段' })).toHaveCount(0)
    await page.getByRole('button', { name: '播放' }).click()
    await expect(page.locator('[data-active]')).toBeInViewport()
})

test.describe('錄音不能播時，照樣捲到給的片段', () => {
    test('保留音檔已經不在', async ({ page, mockBackend }) => {
        await openCorrection(page, mockBackend, {
            ...LONG_RECORDING, query: '?segment=0.0149&t=74.8', fields: { ...LONG_RECORDING.fields, audio_available: false },
        })

        await expect(page.getByRole('status')).toHaveText('保留音檔已經不在，無法播放；文字照樣可以校正')
        await expect(currentRow(page)).toContainText('第 150 句')
        await expect(currentRow(page)).toBeInViewport()
    })

    test('打開之後才讀不到', async ({ page, mockBackend }) => {
        await openCorrection(page, mockBackend, {
            ...LONG_RECORDING,
            query: '?segment=0.0149&t=74.8',
            audio: false,
            routes: { 'GET /transcripts/task-1/audio': reply(404, { detail: '音檔已不存在（未保留或已超過保留期限）' }) },
        })

        await expect(page.getByRole('status')).toHaveText('保留音檔無法播放；文字照樣可以校正')
        await expect(currentRow(page)).toContainText('第 150 句')
        await expect(currentRow(page)).toBeInViewport()
    })
})
