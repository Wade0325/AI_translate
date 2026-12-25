import { addTestAudio, chooseProvider, openPage, startTranscription, switchPage } from './steps.js'

/**
 * 一次送出三個檔案，第一個在轉、後面兩個在排隊時，看轉錄頁、任務頁與歷史頁。
 * 改到排隊中的任務怎麼顯示，或任務頁、歷史頁的清單時用。
 */

export const title = '送出三個檔案，看排隊中的任務'

// 假供應商和本機一樣，一次轉一個。每次轉錄花的時間要比打開後面兩頁久：看到最後一頁時第一個還在轉
export const transcript = { seconds: 30 }

const NAMES = ['週會.wav', '訪談.wav', '課程.wav']

/** 送出的日期與時間：兩邊不是同一秒送出的，截圖時蓋掉。 @param {import('@playwright/test').Page} page */
const times = (page) => [page.getByText(/\d{1,2}:\d{2}/)]

/** @param {import('./steps.js').Context} context */
export default async function queue(context) {
    const { page, step, expect } = context

    await step('放三個檔案', async () => {
        await openPage(context, 'transcribe')
        await chooseProvider(context, '假供應商')
        await addTestAudio(context, NAMES)
    })
    await step('開始轉錄，後面兩個在排隊', async () => {
        await startTranscription(context)
        await expect(page.getByText(/^排隊中/)).toHaveCount(2)
    })
    await step('打開任務頁', async () => {
        await switchPage(context, 'tasks')
        await expect(page.getByText(NAMES[0])).toBeVisible()
    }, { mask: times })
    await step('打開歷史頁', async () => {
        await switchPage(context, 'history')
        await expect(page.getByText(NAMES[0])).toBeVisible()
    }, { mask: times })
}
