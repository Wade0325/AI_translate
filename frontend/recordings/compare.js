/**
 * 錄影比對：改前、改後兩個版本照同一份操作腳本各錄一次，照步驟對齊成一頁比對頁。
 *
 * 用法與輸出見同一個資料夾的 README.md；命令列說明在 lib/options.js 的 USAGE。
 */

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import process from 'node:process'
import { pathToFileURL } from 'node:url'
import { chromium, expect } from '@playwright/test'
import { findPython, startApp } from './lib/app.js'
import { audioSecondsFor, toneWav } from './lib/audio.js'
import { diffScreenshots } from './lib/imagediff.js'
import { checkFfmpeg, compositeArgs, renderCard, renderFooter, renderHeader, runFfmpeg, transcodeArgs } from './lib/media.js'
import { USAGE, UsageError, parseOptions } from './lib/options.js'
import { ACTION_TIMEOUT, VIEWPORT, firstLine, recordSide } from './lib/recorder.js'
import { VERDICT_COLORS, conclusion, markdownSummary, sideText, verdictOf, verdictText } from './lib/report.js'
import { SIDE_COLORS, buildTimeline } from './lib/timeline.js'
import { buildFrontend, checkout, resolveVersions } from './lib/versions.js'
import { renderViewer } from './lib/viewer.js'

const HERE = import.meta.dirname
const REPO_ROOT = path.resolve(HERE, '..', '..')
const SIDES = /** @type {const} */ (['before', 'after'])

const log = (line) => console.log(`[錄影比對] ${line}`)

/** @param {string[]} argv @returns {Promise<number>} 結束碼 */
async function main(argv) {
    const startedAt = Date.now()
    const options = parseOptions(argv, { cwd: process.cwd(), flowsDir: path.join(HERE, 'flows') })
    if (options.help) {
        console.log(USAGE)
        return 0
    }
    const flow = await loadFlow(options.flow)
    const python = findPython(REPO_ROOT, options.python)
    const versions = resolveVersions({ repoRoot: REPO_ROOT, base: options.base, head: options.head })
    const outDir = prepareOutDir(options.out)
    // 建置與 app 的輸出：失敗時錯誤訊息會指到這裡，所以放在輸出的資料夾、不放在收尾會刪掉的暫存資料夾
    const logsDir = path.join(outDir, 'logs')
    fs.mkdirSync(logsDir)
    const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ait-recordings-'))

    // 收尾的步驟都是同步的：按 Ctrl+C 時也能在結束前做完（停掉 app、拿掉 worktree、刪暫存資料夾）
    const cleanups = []
    const cleanup = () => {
        while (cleanups.length) {
            try {
                cleanups.pop()()
            } catch (error) {
                console.error(`[錄影比對] 收尾時出錯：${firstLine(error)}`)
            }
        }
    }
    cleanups.push(() => {
        if (options.keep) log(`暫存的 worktree、建置結果與 app 的資料留在 ${workDir}`)
        else fs.rmSync(workDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
    })
    const interrupted = () => {
        cleanup()
        process.exit(130)
    }
    process.once('SIGINT', interrupted)
    let browser = null
    try {
        log(`改前：${versions.before.description}\u3000改後：${versions.after.description}`)
        for (const side of SIDES) {
            if (!versions[side].repoDir) cleanups.push(await checkout(versions[side], { repoRoot: REPO_ROOT, workDir, logsDir, log }))
        }
        log('建置兩邊的前端')
        const staticDirs = { before: path.join(workDir, 'before-dist'), after: path.join(workDir, 'after-dist') }
        await Promise.all(SIDES.map((side) => buildFrontend(versions[side],
            { outDir: staticDirs[side], logFile: path.join(logsDir, `${side}-build.log`) })))

        let transcript = null
        if (flow.transcript) {
            transcript = path.join(workDir, 'transcript.json')
            fs.writeFileSync(transcript, JSON.stringify(flow.transcript), 'utf8')
        }
        const audio = path.join(workDir, 'meeting.wav')
        fs.writeFileSync(audio, toneWav({ seconds: audioSecondsFor(flow.transcript) }))

        log('啟動兩邊的 app')
        const started = await Promise.allSettled(SIDES.map((side) => startApp({
            python,
            repoRoot: REPO_ROOT,
            repoDir: versions[side].repoDir,
            staticDir: staticDirs[side],
            dataDir: path.join(workDir, `${side}-data`),
            transcript,
            logFile: path.join(logsDir, `${side}-app.log`),
        })))
        for (const result of started) if (result.status === 'fulfilled') cleanups.push(result.value.stop)
        const failedApp = started.find((result) => result.status === 'rejected')
        if (failedApp) throw failedApp.reason
        const apps = { before: started[0].value, after: started[1].value }

        browser = await chromium.launch()
        log(`照「${flow.title}」錄兩邊`)
        const [before, after] = await Promise.all(SIDES.map((side) => recordSide({
            browser,
            side,
            // expect 預設只等 5 秒，比動作短：統一成 ACTION_TIMEOUT，慢一點的電腦也不會誤判失敗
            run: (context) => flow.run({ ...context, expect: expect.configure({ timeout: ACTION_TIMEOUT }) }),
            appUrl: apps[side].url,
            outDir,
            files: { audio },
        })))
        apps.before.stop()
        apps.after.stop()
        const recorded = { before, after }
        padAfterError(recorded)

        log('比對每一步的截圖')
        const timeline = buildTimeline(before.steps, after.steps)
        const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 1 })
        const steps = []
        for (const segment of timeline.segments) {
            steps.push(await compareStep(page, segment, recorded, outDir))
        }
        const media = await writeMedia({ page, timeline, steps, versions, outDir })
        await page.close()

        const report = {
            flow: { name: flow.name, title: flow.title, file: flow.shownFile },
            recordedAt: new Date().toISOString(),
            viewport: VIEWPORT,
            ...Object.fromEntries(SIDES.map((side) => [side, {
                label: versions[side].label,
                description: versions[side].description,
                badge: versions[side].badge,
                commit: versions[side].commit,
                subject: versions[side].subject,
                dirty: versions[side].dirty,
                color: SIDE_COLORS[side],
                video: media.video[side],
                error: recorded[side].error,
            }])),
            timeline,
            steps,
            conclusion: conclusion(steps.map((step) => step.verdict)),
            composite: media.composite,
            media: { note: media.note },
        }
        fs.writeFileSync(path.join(outDir, 'report.json'), `${JSON.stringify(report, null, 2)}\n`, 'utf8')
        fs.writeFileSync(path.join(outDir, 'summary.md'), markdownSummary(report), 'utf8')
        fs.writeFileSync(path.join(outDir, 'index.html'), renderViewer(report), 'utf8')

        printSummary(report, outDir, Date.now() - startedAt)
        const afterFailed = after.error || after.steps.some((step) => step.status === 'failed')
        return afterFailed ? 1 : 0
    } finally {
        process.off('SIGINT', interrupted)
        if (browser) await browser.close().catch(() => {})
        cleanup()
    }
}

/**
 * 讀進操作腳本：export const title、export default async function，與可以省略的 export const transcript。
 *
 * @param {string} file
 */
async function loadFlow(file) {
    if (!fs.existsSync(file)) throw new UsageError(`找不到操作腳本：${file}`)
    const module = await import(pathToFileURL(file).href)
    if (typeof module.default !== 'function') {
        throw new UsageError(`${file} 要 export default 一個 async function（寫法見 recordings/README.md）`)
    }
    if (typeof module.title !== 'string' || !module.title) throw new UsageError(`${file} 要 export const title = '這份腳本在做什麼'`)
    const inRepo = !path.relative(REPO_ROOT, file).startsWith('..')
    return {
        name: path.basename(file).replace(/(\.flow)?\.js$/, ''),
        title: module.title,
        run: module.default,
        transcript: module.transcript ?? null,
        // 比對頁可能給別人看：repo 外的腳本只寫檔名，不寫出本機的路徑
        shownFile: inRepo ? path.relative(REPO_ROOT, file).split(path.sep).join('/') : path.basename(file),
    }
}

/** 輸出的資料夾：不存在或空的才用，不蓋掉別的東西。 @param {string | null} out */
function prepareOutDir(out) {
    const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15)
    const dir = out ?? path.join(os.tmpdir(), 'ait-recordings', stamp)
    if (fs.existsSync(dir) && fs.readdirSync(dir).length) throw new UsageError(`--out 要是不存在或空的資料夾：${dir}`)
    fs.mkdirSync(path.join(dir, 'steps'), { recursive: true })
    return dir
}

/**
 * 一邊的操作腳本在步驟之外出錯而中途結束時，照另一邊補上沒跑到的步驟（記成沒有執行），兩邊才對得起來。
 * 沒出錯卻步驟數不同，是操作腳本兩邊走了不同的路，交給 buildTimeline 報錯。
 */
function padAfterError(recorded) {
    for (const [side, other] of [['before', 'after'], ['after', 'before']]) {
        const mine = recorded[side]
        const theirs = recorded[other]
        if (!mine.error) continue
        for (let i = mine.steps.length; i < theirs.steps.length; i++) {
            const { title, only } = theirs.steps[i]
            const status = only && only !== side ? 'skipped' : 'notRun'
            mine.steps.push({ index: i, title, only, status, start: null, end: null, error: null })
            mine.screenshots.push(null)
        }
    }
}

/** 一步的比對：兩邊都做完時比截圖，判定這一步。 */
async function compareStep(page, segment, recorded, outDir) {
    const i = segment.index
    const before = recorded.before.steps[i]
    const after = recorded.after.steps[i]
    const shots = { before: recorded.before.screenshots[i], after: recorded.after.screenshots[i] }
    let diff = null
    if (before.status === 'passed' && after.status === 'passed' && shots.before && shots.after) {
        const result = await diffScreenshots(page,
            fs.readFileSync(path.join(outDir, shots.before)), fs.readFileSync(path.join(outDir, shots.after)))
        const image = `steps/${String(i + 1).padStart(2, '0')}-diff.png`
        if (result.changed) fs.writeFileSync(path.join(outDir, image), result.diffPng)
        diff = { changed: result.changed, total: result.total, ratio: result.ratio, boxes: result.boxes, image: result.changed ? image : null }
    }
    const verdict = verdictOf(before, after, diff)
    const side = (step, screenshot) => ({
        status: step.status, text: sideText(step), error: step.error, start: step.start, end: step.end, screenshot,
    })
    return {
        index: i,
        title: segment.title,
        only: before.only ?? after.only,
        verdict,
        verdictText: verdictText(verdict, before, after, diff),
        before: side(before, shots.before),
        after: side(after, shots.after),
        diff,
    }
}

/**
 * ffmpeg 的後製：兩邊各轉一份 MP4、合成左右並排的影片。沒有 ffmpeg 或後製失敗時照樣產生比對頁（播 WebM）。
 */
async function writeMedia({ page, timeline, steps, versions, outDir }) {
    const video = { before: { webm: 'before.webm', mp4: null }, after: { webm: 'after.webm', mp4: null } }
    const ffmpeg = checkFfmpeg()
    if (!ffmpeg.ok) {
        return { video, composite: null, note: `${ffmpeg.reason}：比對頁播的是 WebM（iPhone 可能播不了），也沒有左右並排的影片` }
    }
    try {
        log('轉檔與合成左右並排的影片')
        await Promise.all(SIDES.map(async (side) => {
            await runFfmpeg(transcodeArgs(path.join(outDir, `${side}.webm`), path.join(outDir, `${side}.mp4`)))
            video[side].mp4 = `${side}.mp4`
        }))
        // 合成用的圖放在暫存的 frames/，合成完就刪掉
        const frames = path.join(outDir, 'frames')
        fs.mkdirSync(frames, { recursive: true })
        const image = async (name, png) => {
            const file = path.join(frames, name)
            fs.writeFileSync(file, await png)
            return file
        }
        const header = await image('header.png', renderHeader(page, {
            width: VIEWPORT.width,
            sides: SIDES.map((side) => ({ label: versions[side].label, color: SIDE_COLORS[side], badge: versions[side].badge, subject: versions[side].subject })),
        }))
        const cards = new Map()
        const footers = []
        for (const segment of timeline.segments) {
            const n = String(segment.index + 1).padStart(2, '0')
            const stepText = `第 ${segment.index + 1} 步／共 ${timeline.segments.length} 步\u3000${segment.title}`
            footers.push(await image(`footer-${n}.png`, renderFooter(page, {
                width: VIEWPORT.width,
                step: stepText,
                verdict: steps[segment.index].verdictText,
                color: VERDICT_COLORS[steps[segment.index].verdict],
            })))
            for (const side of SIDES) {
                const clip = segment[side]
                if (clip.kind !== 'card') continue
                cards.set(`${segment.index}-${side}`, await image(`card-${n}-${side}.png`, renderCard(page, {
                    size: VIEWPORT,
                    label: `${versions[side].label} · ${versions[side].badge}`,
                    color: SIDE_COLORS[side],
                    step: `第 ${segment.index + 1} 步\u3000${segment.title}`,
                    text: clip.text,
                })))
            }
        }
        await runFfmpeg(compositeArgs({
            timeline,
            videos: { before: path.join(outDir, 'before.webm'), after: path.join(outDir, 'after.webm') },
            cardImage: (index, side) => cards.get(`${index}-${side}`),
            header,
            footerImage: (index) => footers[index],
            output: path.join(outDir, 'side-by-side.mp4'),
            size: VIEWPORT,
        }))
        fs.rmSync(frames, { recursive: true, force: true })
        return { video, composite: 'side-by-side.mp4', note: null }
    } catch (error) {
        return { video, composite: null, note: `影片後製失敗，比對頁改播 WebM：${firstLine(error)}` }
    }
}

function printSummary(report, outDir, elapsed) {
    log(`完成，花了 ${Math.round(elapsed / 1000)} 秒`)
    console.log(`  比對頁：${path.join(outDir, 'index.html')}`)
    console.log(`  改前：${report.before.description}`)
    console.log(`  改後：${report.after.description}`)
    for (const side of SIDES) {
        if (report[side].error) console.log(`  ${report[side].label}的操作腳本中途出錯：${report[side].error}`)
    }
    for (const step of report.steps) console.log(`  ${String(step.index + 1).padStart(2)}. ${step.title}\u3000${step.verdictText}`)
    console.log(`  結果：${report.conclusion.text}`)
    if (report.media.note) console.log(`  注意：${report.media.note}`)
}

main(process.argv.slice(2)).then(
    (code) => { process.exitCode = code },
    (error) => {
        if (error instanceof UsageError) console.error(`${error.message}\n\n${USAGE}`)
        else console.error(error)
        process.exitCode = 2
    },
)
