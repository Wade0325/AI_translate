import { spawn } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import process from 'node:process'
import { setTimeout as sleep } from 'node:timers/promises'
import { UsageError } from './options.js'

/**
 * 啟動一邊的 app：tools/recording_app.py（免安裝模式、換上假供應商），資料只寫進 dataDir。
 */

/** app 多久沒起來就放棄（毫秒）。第一次 import 後端在 Windows 上可能要十幾秒。 */
const START_TIMEOUT = 60_000

/**
 * 跑後端用的 Python：--python 指定的，否則是 repo 的 backend/.venv。
 *
 * @param {string} repoRoot
 * @param {string | null} override
 */
export function findPython(repoRoot, override) {
    if (override) return override
    const candidates = [
        path.join(repoRoot, 'backend', '.venv', 'bin', 'python'),
        path.join(repoRoot, 'backend', '.venv', 'Scripts', 'python.exe'),
    ]
    const found = candidates.find((candidate) => fs.existsSync(candidate))
    if (!found) {
        throw new UsageError('找不到 backend/.venv 裡的 Python：照 recordings/README.md 建好後端的虛擬環境，或用 --python 指定')
    }
    return found
}

/**
 * @param {{ python: string, repoRoot: string, repoDir: string, staticDir: string, dataDir: string,
 *   transcript: string | null, logFile: string }} options
 *   repoRoot 是這份工作目錄（用它的 tools/recording_app.py），repoDir 是這一邊的原始碼
 * @returns {Promise<{ url: string, stop: () => void }>}
 */
export async function startApp({ python, repoRoot, repoDir, staticDir, dataDir, transcript, logFile }) {
    const port = await freePort()
    const args = [path.join(repoRoot, 'tools', 'recording_app.py'),
        '--repo', repoDir, '--port', String(port), '--data', dataDir, '--static', staticDir]
    if (transcript) args.push('--transcript', transcript)
    const log = fs.openSync(logFile, 'w')
    const child = spawn(python, args, { stdio: ['ignore', log, log], env: { ...process.env, PYTHONUNBUFFERED: '1' } })
    fs.closeSync(log)
    let exited = null
    child.on('exit', (code) => { exited = code ?? 'signal' })
    child.on('error', (error) => { exited = error.message })
    const url = `http://127.0.0.1:${port}`
    const deadline = Date.now() + START_TIMEOUT
    while (true) {
        if (exited !== null) throw new Error(`app 啟動失敗（${exited}）：\n${tail(logFile)}`)
        try {
            const response = await fetch(`${url}/api/v1/health`)
            if (response.ok) break
        } catch {
            // 還沒開始聽這個埠
        }
        if (Date.now() > deadline) {
            child.kill()
            throw new Error(`app 等了 ${START_TIMEOUT / 1000} 秒還沒起來：\n${tail(logFile)}`)
        }
        await sleep(200)
    }
    return { url, stop: () => child.kill() }
}

/** 一個現在沒人用的埠（交給 app 之前有極小的機會被別人搶走）。 */
function freePort() {
    return new Promise((resolve, reject) => {
        const server = net.createServer()
        server.on('error', reject)
        server.listen(0, '127.0.0.1', () => {
            const { port } = server.address()
            server.close(() => resolve(port))
        })
    })
}

/** @param {string} logFile */
function tail(logFile) {
    try {
        return fs.readFileSync(logFile, 'utf8').trim().split('\n').slice(-20).join('\n')
    } catch {
        return '（沒有輸出）'
    }
}
