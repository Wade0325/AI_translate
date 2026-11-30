import { describe, expect, it } from 'vitest'
import { FOOTER_HEIGHT, HEADER_HEIGHT, compositeArgs, transcodeArgs } from './media.js'
import { buildTimeline } from './timeline.js'

const step = (index, title, start, end, extra = {}) => ({ index, title, only: null, status: 'passed', start, end, error: null, ...extra })
const SIZE = { width: 1280, height: 800 }

/** 參數裡 -filter_complex 後面那一串，照分號拆開。 */
const filters = (args) => args[args.indexOf('-filter_complex') + 1].split(';')
/** 參數裡每一個 -i 後面的檔案。 */
const inputs = (args) => args.flatMap((arg, i) => (arg === '-i' ? [args[i + 1]] : []))

describe('compositeArgs：左右並排的影片照時間軸一段一段接起來', () => {
    const timeline = buildTimeline(
        [step(0, '打開', 0.2, 2.2), step(1, '新功能', null, null, { status: 'skipped', only: 'after' })],
        [step(0, '打開', 0.3, 3.3), step(1, '新功能', 3.3, 5.3, { only: 'after' })],
    )
    const args = compositeArgs({
        timeline,
        videos: { before: 'before.webm', after: 'after.webm' },
        cardImage: (index, side) => `card-${index}-${side}.png`,
        header: 'header.png',
        footerImage: (index) => `footer-${index}.png`,
        output: 'side-by-side.mp4',
        size: SIZE,
    })

    it('輸入是兩支錄影，加上說明卡、每一步的步驟列與標籤列的圖', () => {
        expect(inputs(args)).toEqual([
            'before.webm', 'after.webm', 'footer-0.png', 'card-1-before.png', 'footer-1.png', 'header.png',
        ])
        expect(args.at(-1)).toBe('side-by-side.mp4')
    })

    it('較快的一邊剪出自己那一段，停在最後一格補到和較慢的一邊一樣長', () => {
        const [before0, after0] = filters(args)
        expect(before0).toBe('[0:v]trim=start=0.200:end=2.200,setpts=PTS-STARTPTS,'
            + 'fps=25,scale=1280:800,setsar=1,format=yuv420p,tpad=stop_mode=clone:stop_duration=1.000[before0]')
        expect(after0).toContain('[1:v]trim=start=0.300:end=3.300')
        expect(after0).toContain('tpad=stop_mode=clone:stop_duration=0.000[after0]')
    })

    it('沒錄到的一邊放說明卡，長度就是這一段的長度', () => {
        const card = filters(args).find((f) => f.endsWith('[before1]'))
        expect(card).toBe('[3:v]fps=25,scale=1280:800,setsar=1,format=yuv420p,trim=duration=2.000,setpts=PTS-STARTPTS[before1]')
        const loop = args.indexOf('card-1-before.png')
        expect(args.slice(loop - 7, loop)).toEqual(['-loop', '1', '-framerate', '25', '-t', '2.000', '-i'])
    })

    it('每一段左右並排、照順序接起來，上面接標籤列、下面接步驟列', () => {
        const graph = filters(args)
        expect(graph).toContain('[before0][after0]hstack=inputs=2[step0]')
        expect(graph).toContain('[step0][step1]concat=n=2:v=1:a=0[body]')
        expect(graph).toContain('[footer0][footer1]concat=n=2:v=1:a=0[footer]')
        expect(graph.find((f) => f.endsWith('[header]'))).toContain(`scale=2560:${HEADER_HEIGHT}`)
        expect(graph.find((f) => f.endsWith('[footer0]'))).toContain(`scale=2560:${FOOTER_HEIGHT}`)
        expect(graph.at(-1)).toBe('[header][body][footer]vstack=inputs=3[out]')
        expect(args.slice(args.indexOf('-map'), args.indexOf('-map') + 2)).toEqual(['-map', '[out]'])
    })

    it('時間軸是空的時候不合成', () => {
        expect(() => compositeArgs({ timeline: { duration: 0, segments: [] } })).toThrow('時間軸是空的')
    })
})

describe('transcodeArgs：錄影轉成 MP4', () => {
    it('H.264、每秒一個關鍵格、可以邊下載邊播', () => {
        const args = transcodeArgs('before.webm', 'before.mp4')
        expect(args).toEqual(expect.arrayContaining(['-i', 'before.webm', '-c:v', 'libx264', '-g', '25', '+faststart']))
        expect(args.at(-1)).toBe('before.mp4')
    })
})
