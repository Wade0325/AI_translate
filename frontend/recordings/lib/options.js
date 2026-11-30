import path from 'node:path'
import { parseArgs } from 'node:util'

/** 命令列的說明：README 的「用法」一節照這裡寫，改了要一起改。 */
export const USAGE = `用法：node recordings/compare.js --flow <操作腳本> [選項]

把改前、改後兩個版本照同一份操作腳本各錄一次，照步驟對齊成一頁比對頁。

  --flow <名稱或路徑>  操作腳本：recordings/flows/ 裡的名稱（例如 transcribe），或 .flow.js 檔的路徑
  --base <git ref>     改前的版本；預設是 HEAD 與 origin/main 的分岔點
  --head <git ref>     改後的版本；預設是這份工作目錄（含還沒 commit 的改動）
  --out <資料夾>       輸出到這裡（要是不存在或空的資料夾）；預設是系統暫存資料夾底下的新資料夾
  --python <路徑>      跑後端的 Python；預設是 backend/.venv 裡的
  --keep               留下暫存的 worktree、建置結果與 app 的資料，除錯用
  -h, --help           顯示這段說明`

/** 命令列寫錯：印出原因與用法，不印堆疊。 */
export class UsageError extends Error {}

/**
 * 解析命令列。只檢查寫法，不碰檔案系統：路徑一律照 cwd 轉成絕對路徑。
 *
 * @param {string[]} argv 不含 node 與腳本本身
 * @param {{ cwd: string, flowsDir: string }} where cwd 是相對路徑的基準，flowsDir 是內建操作腳本的資料夾
 * @returns {{ help: boolean, flow: string | null, base: string | null, head: string | null,
 *   out: string | null, python: string | null, keep: boolean }}
 */
export function parseOptions(argv, { cwd, flowsDir }) {
    let values
    try {
        ({ values } = parseArgs({
            args: argv,
            allowPositionals: false,
            options: {
                flow: { type: 'string' },
                base: { type: 'string' },
                head: { type: 'string' },
                out: { type: 'string' },
                python: { type: 'string' },
                keep: { type: 'boolean', default: false },
                help: { type: 'boolean', short: 'h', default: false },
            },
        }))
    } catch (error) {
        throw new UsageError(`命令列寫錯了：${error.message}`)
    }
    if (values.help) {
        return { help: true, flow: null, base: null, head: null, out: null, python: null, keep: false }
    }
    if (!values.flow) throw new UsageError('要用 --flow 指定操作腳本')
    for (const name of ['base', 'head', 'out', 'python']) {
        if (values[name] === '') throw new UsageError(`--${name} 不能是空的`)
    }
    return {
        help: false,
        flow: resolveFlowPath(values.flow, { cwd, flowsDir }),
        base: values.base ?? null,
        head: values.head ?? null,
        out: values.out ? path.resolve(cwd, values.out) : null,
        python: values.python ? path.resolve(cwd, values.python) : null,
        keep: values.keep,
    }
}

/**
 * 操作腳本的路徑：只寫名稱（沒有路徑分隔、不以 .js 結尾）是 flowsDir 裡的 <名稱>.flow.js，否則照 cwd 解析。
 *
 * @param {string} value
 * @param {{ cwd: string, flowsDir: string }} where
 */
export function resolveFlowPath(value, { cwd, flowsDir }) {
    const isPath = value.endsWith('.js') || value.includes('/') || value.includes('\\')
    return isPath ? path.resolve(cwd, value) : path.join(flowsDir, `${value}.flow.js`)
}
