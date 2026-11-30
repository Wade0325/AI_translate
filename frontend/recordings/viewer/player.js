import { clock, segmentStart, sideStateAt } from './sync.js'

/**
 * 比對頁的互動：兩支影片照時間軸同步播放、時間軸與步驟清單跳到某一步、那一步結束時的截圖與差異。
 *
 * lib/viewer.js 把 sync.js 與這個檔案去掉 import、export 之後寫進頁面（比對頁可能從 file:// 打開，
 * 瀏覽器不讓它載入別的檔案裡的模組）。頁面裡的資料是 report.json 的內容，所有字都用 textContent 放進頁面。
 */

const report = JSON.parse(document.getElementById('report-data').textContent)
const timeline = report.timeline
const SIDES = /** @type {const} */ (['before', 'after'])
const SPEEDS = [0.5, 1, 2]

const $ = (id) => document.getElementById(id)
/** 建一個元素：屬性照 props 設，文字一律是 textContent。 */
function el(tag, props = {}, ...children) {
    const node = document.createElement(tag)
    for (const [key, value] of Object.entries(props)) {
        if (key === 'text') node.textContent = value
        else if (key === 'className') node.className = value
        else if (key.startsWith('on')) node.addEventListener(key.slice(2), value)
        else node.setAttribute(key, value)
    }
    node.append(...children.filter(Boolean))
    return node
}

const screens = Object.fromEntries(SIDES.map((side) => [side, {
    video: $(`${side}-video`),
    card: $(`${side}-card`),
}]))

let position = 0
let playing = false
let rate = 1
let lastFrame = null
let selected = 0

// ── 頁首 ─────────────────────────────────────────────
function renderHeader() {
    $('eyebrow').textContent = `錄影比對 · 操作腳本 ${report.flow.name} · ${report.flow.title}`
    const conclusion = $('conclusion')
    const mark = el('span', { className: 'mark' })
    mark.style.background = `var(${report.conclusion.allSame ? '--ok' : '--changed'})`
    conclusion.append(mark, document.createTextNode(report.conclusion.text))
    const recorded = new Date(report.recordedAt).toLocaleString('zh-TW', {
        timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
    })
    $('versions').append(
        el('li', { className: 'before' }, el('b', { text: '改前 ' }), document.createTextNode(report.before.description)),
        el('li', { className: 'after' }, el('b', { text: '改後 ' }), document.createTextNode(report.after.description)),
        el('li', { text: `錄於 ${recorded}（台北時間）` }),
    )
    const problems = [
        ...SIDES.filter((side) => report[side].error).map((side) => `${report[side].label}的操作腳本中途出錯：${report[side].error}`),
        report.media.note,
    ].filter(Boolean)
    if (problems.length) {
        $('notice').hidden = false
        $('notice').textContent = problems.join('\u3000')
    }
    for (const side of SIDES) {
        $(`${side}-sub`).textContent = `${report[side].badge} ${report[side].subject}`
        $(`${side}-sub`).title = report[side].subject
        const { video } = screens[side]
        for (const [type, file] of [['video/mp4', report[side].video.mp4], ['video/webm', report[side].video.webm]]) {
            if (file) video.append(el('source', { src: file, type }))
        }
    }
    const links = [
        report.composite && ['左右並排的影片', report.composite],
        ...SIDES.map((side) => [`${report[side].label}的錄影`, report[side].video.mp4 || report[side].video.webm]),
        ['步驟摘要（Markdown）', 'summary.md'],
        ['完整結果（JSON）', 'report.json'],
    ].filter(Boolean)
    const downloads = $('downloads')
    downloads.append('檔案：')
    links.forEach(([text, href], i) => {
        if (i) downloads.append('、')
        downloads.append(el('a', { href, text }))
    })
}

// ── 時間軸與播放 ──────────────────────────────────────
function renderTrack() {
    const track = $('track')
    for (const segment of timeline.segments) {
        const step = report.steps[segment.index]
        const button = el('button', {
            type: 'button',
            'data-verdict': step.verdict,
            'aria-label': `第 ${segment.index + 1} 步 ${step.title}：${step.verdictText}`,
            title: `第 ${segment.index + 1} 步 ${step.title}：${step.verdictText}`,
            onclick: () => select(segment.index, { seek: true }),
        })
        button.style.flexGrow = String(segment.duration)
        track.insertBefore(button, $('playhead'))
    }
    const speeds = $('speeds')
    for (const speed of SPEEDS) {
        speeds.append(el('button', {
            type: 'button', text: `${speed}×`, 'aria-pressed': String(speed === rate),
            onclick: () => setRate(speed),
        }))
    }
    $('play').addEventListener('click', () => (playing ? pause() : play()))
}

function setRate(speed) {
    rate = speed
    for (const button of $('speeds').children) button.setAttribute('aria-pressed', String(button.textContent === `${speed}×`))
    for (const side of SIDES) screens[side].video.playbackRate = speed
}

function play() {
    if (position >= timeline.duration - 0.05) position = 0
    playing = true
    lastFrame = null
    $('play').textContent = '❚❚'
    $('play').setAttribute('aria-label', '暫停')
    requestAnimationFrame(tick)
}

function pause() {
    playing = false
    $('play').textContent = '▶'
    $('play').setAttribute('aria-label', '播放')
    render()
}

function seek(seconds) {
    position = Math.min(Math.max(seconds, 0), timeline.duration)
    render()
}

/** 有一邊正在播、卻還沒載入到能播的資料時，時間軸先不往前走，兩邊才不會越差越多。 */
function buffering() {
    return SIDES.some((side) => {
        const state = sideStateAt(timeline, position, side)
        return state && state.kind === 'video' && !state.frozen && screens[side].video.readyState < 3
    })
}

function tick(now) {
    if (!playing) return
    if (lastFrame !== null && !buffering()) position = Math.min(position + ((now - lastFrame) / 1000) * rate, timeline.duration)
    lastFrame = now
    render()
    if (position >= timeline.duration) pause()
    else requestAnimationFrame(tick)
}

/** 兩邊照時間軸顯示：該播的播、播完這一步的停在最後一格、沒錄到的顯示說明卡。 */
function render() {
    for (const side of SIDES) {
        const state = sideStateAt(timeline, position, side)
        if (!state) continue
        const { video, card } = screens[side]
        if (state.kind === 'card') {
            if (!video.paused) video.pause()
            video.hidden = true
            card.hidden = false
            card.querySelector('strong').textContent = state.text
            card.querySelector('span').textContent = `第 ${state.segment + 1} 步\u3000${report.steps[state.segment].title}`
            continue
        }
        video.hidden = false
        card.hidden = true
        if (playing && !state.frozen) {
            if (Math.abs(video.currentTime - state.time) > 0.3) video.currentTime = state.time
            if (video.paused) video.play().catch(() => {})
        } else {
            if (!video.paused) video.pause()
            if (Math.abs(video.currentTime - state.time) > 0.04) video.currentTime = state.time
        }
    }
    const current = sideStateAt(timeline, position, 'after')?.segment ?? 0
    const buttons = $('track').querySelectorAll('button')
    buttons.forEach((button, i) => button.classList.toggle('current', i === current))
    renderNow(current)
    $('playhead').style.left = `${(position / timeline.duration) * 100}%`
    $('time').textContent = `${clock(position)} / ${clock(timeline.duration)}`
    if (current !== selected && playing) select(current, { seek: false })
}

/** 影片底下的「現在是第幾步」：錄影裡沒有步驟字幕（見 lib/recorder.js），由這裡寫出來。 */
function renderNow(index) {
    const step = report.steps[index]
    const now = $('now')
    if (!step || now.dataset.index === String(index)) return
    now.dataset.index = String(index)
    now.replaceChildren(
        el('span', { className: 'count', text: `第 ${index + 1} 步／共 ${report.steps.length} 步` }),
        el('span', { text: step.title }),
        el('span', { className: 'verdict', 'data-verdict': step.verdict, text: step.verdictText }),
    )
}

// ── 步驟清單與截圖 ────────────────────────────────────
function renderSteps() {
    const body = $('steps')
    for (const step of report.steps) {
        const sideCell = (side) => el('td', { className: 'side' },
            document.createTextNode(step[side].text),
            step[side].error ? el('span', { className: 'error', text: step[side].error }) : null)
        const row = el('tr', { 'aria-selected': 'false', onclick: () => select(step.index, { seek: true }) },
            el('td', { className: 'num', text: String(step.index + 1) }),
            el('td', { className: 'title' }, el('button', { type: 'button', text: step.title })),
            sideCell('before'),
            sideCell('after'),
            el('td', {}, el('span', { className: 'verdict', 'data-verdict': step.verdict, text: step.verdictText })),
        )
        body.append(row)
    }
}

function select(index, { seek: jump }) {
    selected = index
    $('steps').querySelectorAll('tr').forEach((row, i) => row.setAttribute('aria-selected', String(i === index)))
    renderDetail(report.steps[index])
    if (jump) {
        // 停在這一步的開頭；按播放就從這一步開始看
        seek(segmentStart(timeline, index) + 0.01)
    }
}

function shot(caption, src, boxes, emptyText) {
    const frame = el('div', { className: 'img' })
    if (src) {
        frame.append(el('a', { href: src, target: '_blank', rel: 'noopener', 'aria-label': `${caption}（開大圖）` },
            el('img', { src, alt: caption, loading: 'lazy' })))
        if (boxes && boxes.length) {
            const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
            svg.setAttribute('viewBox', `0 0 ${report.viewport.width} ${report.viewport.height}`)
            svg.setAttribute('preserveAspectRatio', 'xMidYMid meet')
            for (const box of boxes) {
                const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect')
                // 框往外留幾個像素，不要壓在不同的地方上
                rect.setAttribute('x', String(box.x - 4))
                rect.setAttribute('y', String(box.y - 4))
                rect.setAttribute('width', String(box.width + 8))
                rect.setAttribute('height', String(box.height + 8))
                rect.setAttribute('rx', '4')
                svg.append(rect)
            }
            frame.append(svg)
        }
    } else {
        frame.append(el('div', { className: 'empty', text: emptyText }))
    }
    return el('figure', { className: 'shot' }, el('figcaption', { text: caption }), frame)
}

function renderDetail(step) {
    const detail = $('detail')
    detail.replaceChildren()
    const boxes = step.diff ? step.diff.boxes : null
    const why = (side) => (step[side].status === 'skipped' ? `${report[side].label}沒有這一步` : '這一步沒有執行')
    detail.append(
        el('h3', { text: `第 ${step.index + 1} 步\u3000${step.title}：${step.verdictText}` }),
        el('p', { className: 'hint', text: step.diff
            ? `這一步做完時的畫面。${step.diff.changed ? `有 ${step.diff.changed.toLocaleString('zh-TW')} 個像素不同，紅框圈出 ${step.diff.boxes.length} 處；點圖看大圖。` : '兩邊沒有任何像素算不同。'}`
            : '這一步做完時的畫面；只有一邊有截圖，沒有逐像素比對。' }),
        el('div', { className: 'shots' },
            shot('改前', step.before.screenshot, boxes, why('before')),
            shot('改後', step.after.screenshot, boxes, why('after')),
            step.diff && step.diff.image ? shot('差異（紅色是不同的像素）', step.diff.image, null, '') : null),
    )
    // 有不同的步驟才需要疊在同一處切換著比
    if (step.diff && step.diff.changed) {
        let showing = 'after'
        const view = el('div', { className: 'shot flipview' })
        const show = (side) => {
            showing = side
            view.replaceChildren(shot(`疊在同一處：現在是${report[side].label}`, step[side].screenshot, boxes, ''))
            for (const button of buttons.querySelectorAll('button')) button.setAttribute('aria-pressed', String(button.dataset.side === side))
        }
        const buttons = el('div', { className: 'flip', role: 'group', 'aria-label': '切換改前、改後' },
            el('span', { className: 'label', text: '疊在同一處切換：' }),
            ...SIDES.map((side) => el('button', { type: 'button', 'data-side': side, text: report[side].label, onclick: () => show(side) })),
            el('button', { type: 'button', text: '交換', onclick: () => show(showing === 'after' ? 'before' : 'after') }))
        detail.append(buttons, view)
        show('after')
    }
}

// ── 鍵盤 ─────────────────────────────────────────────
document.addEventListener('keydown', (event) => {
    if (event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable]')) return
    if (event.key === ' ' && !(event.target instanceof HTMLButtonElement)) {
        event.preventDefault()
        if (playing) pause()
        else play()
    } else if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
        event.preventDefault()
        const next = Math.min(Math.max(selected + (event.key === 'ArrowRight' ? 1 : -1), 0), report.steps.length - 1)
        select(next, { seek: true })
    }
})

renderHeader()
renderTrack()
renderSteps()
if (report.steps.length) {
    // 一打開就停在第一個不相同的步驟，沒有的話停在第一步
    const first = report.steps.findIndex((step) => step.verdict !== 'same')
    select(first < 0 ? 0 : first, { seek: true })
}
for (const side of SIDES) screens[side].video.addEventListener('loadeddata', () => { if (!playing) render() })
