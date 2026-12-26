import { execFileSync, spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { UsageError } from './options.js'
import { SIDE_LABELS } from './timeline.js'

/**
 * @typedef {{ side: 'before' | 'after', label: string, commit: string, short: string, subject: string,
 *   name: string, dirty: boolean, repoDir: string | null, description: string, badge: string }} Version
 */

/** @param {string} cwd @param {string[]} args */
export function git(cwd, args) {
    return execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim()
}

/**
 * @param {{ repoRoot: string, base: string | null, head: string | null }} options
 * @returns {{ before: Version, after: Version }}
 */
export function resolveVersions({ repoRoot, base, head }) {
    let before
    if (base) {
        before = versionOf(repoRoot, 'before', commitOf(repoRoot, base, '--base'), base)
    } else {
        let commit
        try {
            commit = git(repoRoot, ['merge-base', 'HEAD', 'origin/main'])
        } catch {
            throw new UsageError('找不到 HEAD 與 origin/main 的分岔點：先 git fetch origin main，或用 --base 指定改前的版本')
        }
        before = versionOf(repoRoot, 'before', commit, 'origin/main 的分岔點')
    }
    const after = head
        ? versionOf(repoRoot, 'after', commitOf(repoRoot, head, '--head'), head)
        : { ...versionOf(repoRoot, 'after', git(repoRoot, ['rev-parse', 'HEAD']), '工作目錄', isDirty(repoRoot)), repoDir: repoRoot }
    return { before, after }
}

/** @param {string} repoRoot @param {string} ref @param {string} option */
function commitOf(repoRoot, ref, option) {
    try {
        return git(repoRoot, ['rev-parse', '--verify', '--quiet', `${ref}^{commit}`])
    } catch {
        throw new UsageError(`${option} 的「${ref}」不是這個 repo 裡的 commit`)
    }
}

/** @param {string} repoRoot */
function isDirty(repoRoot) {
    return git(repoRoot, ['status', '--porcelain']) !== ''
}

/**
 * @param {string} repoRoot
 * @param {'before' | 'after'} side
 * @param {string} commit
 * @param {string} name
 * @param {boolean} [dirty]
 * @returns {Version}
 */
function versionOf(repoRoot, side, commit, name, dirty = false) {
    const short = commit.slice(0, 7)
    const subject = git(repoRoot, ['log', '-1', '--format=%s', commit])
    const named = commit.startsWith(name) ? '' : name
    const notes = [named, dirty ? '含還沒 commit 的改動' : ''].filter(Boolean).join('，')
    return {
        side,
        label: SIDE_LABELS[side],
        commit,
        short,
        subject,
        name,
        dirty,
        repoDir: null,
        description: notes ? `${short}（${notes}）` : short,
        badge: dirty ? `${short}＋未 commit` : short,
    }
}

/**
 * @param {Version} version
 * @param {{ repoRoot: string, workDir: string, logsDir: string, log: (line: string) => void }} options
 * @returns {Promise<() => void>}
 */
export async function checkout(version, { repoRoot, workDir, logsDir, log }) {
    const dir = path.join(workDir, version.side)
    git(repoRoot, ['worktree', 'add', '--detach', '--quiet', dir, version.commit])
    version.repoDir = dir
    const remove = () => removeWorktree(repoRoot, dir)
    const lockfile = (root) => fs.readFileSync(path.join(root, 'frontend', 'package-lock.json'), 'utf8')
    const ours = path.join(repoRoot, 'frontend', 'node_modules')
    try {
        if (fs.existsSync(ours) && lockfile(dir) === lockfile(repoRoot)) {
            // Windows 上建立 symlink 要系統管理員權限，junction 不用；其他平台會忽略 'junction'
            fs.symlinkSync(ours, path.join(dir, 'frontend', 'node_modules'), 'junction')
        } else {
            log(`${version.label}的前端依賴和這份工作目錄不同，在 worktree 裡 npm ci（要一點時間）`)
            await run(process.platform === 'win32' ? 'npm.cmd' : 'npm', ['ci', '--no-audit', '--no-fund'],
                { cwd: path.join(dir, 'frontend'), logFile: path.join(logsDir, `${version.side}-npm.log`) })
        }
    } catch (error) {
        remove()
        throw error
    }
    return remove
}

/**
 * 先拿掉連到這份工作目錄 node_modules 的連結，免得刪資料夾時順著連結刪到這份工作目錄的檔案。
 *
 * @param {string} repoRoot
 * @param {string} dir
 */
function removeWorktree(repoRoot, dir) {
    const link = path.join(dir, 'frontend', 'node_modules')
    try {
        if (fs.lstatSync(link).isSymbolicLink()) fs.unlinkSync(link)
    } catch {
        // 沒有連結（npm ci 裝的，或還沒建立）
    }
    const removed = spawnSync('git', ['worktree', 'remove', '--force', dir], { cwd: repoRoot, stdio: 'ignore' })
    if (removed.status !== 0) {
        fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 })
        spawnSync('git', ['worktree', 'prune'], { cwd: repoRoot, stdio: 'ignore' })
    }
}

/**
 * @param {Version} version
 * @param {{ outDir: string, logFile: string }} options
 */
export function buildFrontend(version, { outDir, logFile }) {
    const frontend = path.join(version.repoDir, 'frontend')
    const vite = path.join(frontend, 'node_modules', 'vite', 'bin', 'vite.js')
    return run(process.execPath, [vite, 'build', '--outDir', outDir, '--emptyOutDir'], { cwd: frontend, logFile })
}

/**
 * @param {string} command
 * @param {string[]} args
 * @param {{ cwd: string, logFile: string }} options
 * @returns {Promise<void>}
 */
function run(command, args, { cwd, logFile }) {
    return new Promise((resolve, reject) => {
        const log = fs.openSync(logFile, 'w')
        // npm.cmd 在 Windows 上要經過 shell 才能執行（Node 20 起不直接執行 .cmd）
        const child = spawn(command, args, { cwd, stdio: ['ignore', log, log], shell: command.endsWith('.cmd') })
        fs.closeSync(log)
        child.on('error', reject)
        child.on('close', (code) => {
            if (code === 0) return resolve()
            const tail = fs.readFileSync(logFile, 'utf8').trim().split('\n').slice(-15).join('\n')
            reject(new Error(`${path.basename(command)} ${args.join(' ')} 失敗（結束碼 ${code}，完整輸出在 ${logFile}）：\n${tail}`))
        })
    })
}
