import { describe, expect, it } from 'vitest'
import { inlineModule, jsonForScript, renderViewer } from './viewer.js'

const report = {
    flow: { name: 'demo', title: '示範 </script><b>', file: 'flows/demo.flow.js' },
    recordedAt: '2026-11-30T07:19:00.000Z',
    viewport: { width: 1280, height: 800 },
    before: { label: '改前', description: 'd061ef8', badge: 'd061ef8', subject: 'A & B', video: { webm: 'before.webm', mp4: null }, error: null },
    after: { label: '改後', description: 'e2806de', badge: 'e2806de', subject: '$& $1', video: { webm: 'after.webm', mp4: null }, error: null },
    timeline: { duration: 0, segments: [] },
    steps: [],
    conclusion: { allSame: false, text: '操作腳本沒有任何一步' },
    composite: null,
    media: { note: null },
}

describe('renderViewer：比對頁', () => {
    const html = renderViewer(report)

    it('標題跳脫過，資料裡的 </script> 不會提早結束資料那一段', () => {
        expect(html).toContain('<title>示範 &lt;/script&gt;&lt;b&gt;（錄影比對）</title>')
        const data = html.match(/<script type="application\/json" id="report-data">([^<]*)<\/script>/)
        expect(data).not.toBeNull()
        expect(JSON.parse(data[1])).toEqual(report)
    })

    it('資料裡的 $& 之類不會被當成取代的特殊符號', () => {
        expect(html).toContain('$\\u0026 $1')
    })

    it('程式直接寫在頁面裡（file:// 打開也能跑）：沒有 import／export，語法正確', () => {
        const script = html.match(/<script>\r?\n([\s\S]*)<\/script>/)[1]
        expect(script).not.toMatch(/^\s*(import|export)\b/m)
        expect(script).toContain('function sideStateAt(')
        expect(() => new Function(script)).not.toThrow()
    })
})

describe('inlineModule：模組改成可以直接放進 <script> 的程式', () => {
    it('拿掉 import 那幾行與宣告前面的 export', () => {
        const source = "import { a } from './a.js'\nexport function f() {}\nexport const x = 1\nexport async function g() {}\n"
        expect(inlineModule(source, 'm.js')).toBe('\nfunction f() {}\nconst x = 1\nasync function g() {}\n')
    })

    it('認不得的 export 直接拒絕，不默默放進頁面', () => {
        expect(() => inlineModule('export default 1\n', 'm.js')).toThrow('m.js 有比對頁放不進去的 import／export')
        expect(() => inlineModule('const a = 1\nexport { a }\n', 'm.js')).toThrow('export { a }')
    })
})

describe('jsonForScript', () => {
    it('<、>、& 換成跳脫字元，JSON.parse 讀回來和原本一樣', () => {
        const value = { text: '</script><!-- & -->' }
        const json = jsonForScript(value)
        expect(json).not.toMatch(/[<>&]/)
        expect(JSON.parse(json)).toEqual(value)
    })
})
