import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { conclusion, markdownSummary, percent, shownFile, sideText, verdictOf, verdictText } from './report.js'

const passed = (start = 0, end = 2.14) => ({ index: 0, title: '打開校正頁', only: null, status: 'passed', start, end, error: null })
const skipped = { ...passed(), status: 'skipped', start: null, end: null, only: 'after' }
const failed = { ...passed(0, 15), status: 'failed', error: 'locator.click: Timeout 15000ms exceeded.' }
const notRun = { ...passed(), status: 'notRun', start: null, end: null }
const same = { changed: 0, total: 1024000, ratio: 0 }
const changed = { changed: 2199, total: 1024000, ratio: 2199 / 1024000 }

describe('shownFile：比對頁會給別人看，操作腳本不寫出本機的路徑', () => {
    it.each([
        ['repo 裡的寫相對路徑', 'C:\\repo\\frontend\\recordings\\flows\\queue.flow.js', 'frontend/recordings/flows/queue.flow.js'],
        ['repo 外的只寫檔名', 'C:\\Users\\someone\\demo.flow.js', 'demo.flow.js'],
        ['在另一個磁碟的只寫檔名', 'D:\\someone\\demo.flow.js', 'demo.flow.js'],
        ['在網路磁碟的只寫檔名', '\\\\nas\\someone\\demo.flow.js', 'demo.flow.js'],
    ])('%s', (_, file, shown) => {
        expect(shownFile(file, 'C:\\repo', path.win32)).toBe(shown)
    })
})

describe('verdictOf：一步的判定', () => {
    it.each([
        ['兩邊都做完、截圖相同', passed(), passed(), same, 'same'],
        ['兩邊都做完、截圖有不同', passed(), passed(), changed, 'changed'],
        ['改前沒有這一步', skipped, passed(), null, 'onlyAfter'],
        ['改後沒有這一步', passed(), { ...skipped, only: 'before' }, null, 'onlyBefore'],
        ['改後失敗（優先於其他）', skipped, failed, null, 'failed'],
        ['改前失敗', failed, passed(), null, 'failed'],
        ['前一步失敗、這一步沒有執行', notRun, passed(), null, 'notRun'],
    ])('%s', (_, before, after, diff, verdict) => {
        expect(verdictOf(before, after, diff)).toBe(verdict)
    })

    it('兩邊都做完卻沒有比對結果是呼叫的人寫錯了，不猜', () => {
        expect(() => verdictOf(passed(), passed(), null)).toThrow('沒有截圖的比對結果')
    })
})

describe('畫面上的字', () => {
    it('一邊的狀況：做完寫秒數，其他寫原因', () => {
        expect([passed(), failed, skipped, notRun].map(sideText)).toEqual(['2.1 秒', '失敗', '沒有這一步', '沒有執行'])
    })

    it('「畫面」那一欄：不同時寫出比例，失敗時寫出是哪一邊、為什麼', () => {
        expect(verdictText('same', passed(), passed(), same)).toBe('相同')
        expect(verdictText('changed', passed(), passed(), changed)).toBe('不同（0.21%）')
        expect(verdictText('onlyAfter', skipped, passed(), null)).toBe('只有改後')
        expect(verdictText('failed', passed(), failed, null)).toBe('改後失敗：locator.click: Timeout 15000ms exceeded.')
        expect(verdictText('failed', failed, passed(), null)).toBe('改前失敗：locator.click: Timeout 15000ms exceeded.')
        expect(verdictText('notRun', notRun, passed(), null)).toBe('沒有執行（前一步失敗）')
    })

    it('很小但不是 0 的比例不寫成 0.00%', () => {
        expect(percent(0)).toBe('0.00%')
        expect(percent(0.00001)).toBe('不到 0.01%')
        expect(percent(0.0325)).toBe('3.25%')
    })
})

describe('conclusion：整體的結論（docs/agents/merging.md 照它決定能不能直接合併）', () => {
    it('每一步都相同才是 allSame', () => {
        expect(conclusion(['same', 'same'])).toEqual({ allSame: true, text: '2 步的畫面都相同' })
    })

    it('有一步不是相同就不是，並列出各有幾步', () => {
        expect(conclusion(['same', 'changed', 'onlyAfter', 'onlyAfter', 'changed'])).toEqual({
            allSame: false, text: '5 步裡 2 步不同、2 步只有改後',
        })
        expect(conclusion(['same', 'failed', 'notRun']).text).toBe('3 步裡 1 步失敗、1 步沒有執行')
    })

    it('沒有任何一步不能算成相同', () => {
        expect(conclusion([]).allSame).toBe(false)
    })
})

describe('markdownSummary：貼進 PR 內文的步驟摘要', () => {
    it('一步一列，標題裡的 | 與換行不會弄壞表格', () => {
        const report = {
            flow: { name: 'speaker-unsure', title: '校正頁標出說話者不確定的片段' },
            before: { description: 'd061ef8' },
            after: { description: 'e2806de（工作目錄，含還沒 commit 的改動）' },
            steps: [
                { index: 0, title: '打開 | 校正頁', before: passed(), after: passed(0, 2.5), verdict: 'changed', diff: changed },
                { index: 1, title: '只看\n不確定的', before: skipped, after: passed(), verdict: 'onlyAfter', diff: null },
            ],
            conclusion: { text: '2 步裡 1 步不同、1 步只有改後' },
        }

        expect(markdownSummary(report)).toBe([
            '**錄影比對：校正頁標出說話者不確定的片段**（操作腳本 `speaker-unsure`）',
            '',
            '改前：d061ef8；改後：e2806de（工作目錄，含還沒 commit 的改動）',
            '',
            '| 步驟 | 改前 | 改後 | 畫面 |',
            '| --- | --- | --- | --- |',
            '| 1. 打開 \\| 校正頁 | 2.1 秒 | 2.5 秒 | 不同（0.21%） |',
            '| 2. 只看 不確定的 | 沒有這一步 | 2.1 秒 | 只有改後 |',
            '',
            '結果：2 步裡 1 步不同、1 步只有改後。',
            '',
        ].join('\n'))
    })
})
