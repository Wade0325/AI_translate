import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { UsageError, parseOptions, resolveFlowPath } from './options.js'

const where = { cwd: path.resolve('/repo/frontend'), flowsDir: path.resolve('/repo/frontend/recordings/flows') }

describe('parseOptions：命令列', () => {
    it('只給操作腳本時，其他都用預設（改前是分岔點、改後是工作目錄）', () => {
        expect(parseOptions(['--flow', 'transcribe'], where)).toEqual({
            help: false,
            flow: path.join(where.flowsDir, 'transcribe.flow.js'),
            base: null,
            head: null,
            out: null,
            python: null,
            keep: false,
        })
    })

    it('路徑照目前的資料夾轉成絕對路徑，ref 原樣交給 git', () => {
        const options = parseOptions(
            ['--flow', 'x.flow.js', '--base', 'd061ef8', '--head', 'origin/main', '--out', 'out/388', '--keep'], where)

        expect(options).toMatchObject({
            flow: path.join(where.cwd, 'x.flow.js'),
            base: 'd061ef8',
            head: 'origin/main',
            out: path.join(where.cwd, 'out', '388'),
            keep: true,
        })
    })

    it('--help 不必給操作腳本', () => {
        expect(parseOptions(['-h'], where).help).toBe(true)
    })

    it.each([
        [[], '要用 --flow 指定操作腳本'],
        [['--flow', 'a', '--bogus'], '命令列寫錯了'],
        [['--flow', 'a', 'extra'], '命令列寫錯了'],
        [['--flow', 'a', '--base', ''], '--base 不能是空的'],
    ])('寫錯時說哪裡錯：%j', (argv, message) => {
        expect(() => parseOptions(argv, where)).toThrow(UsageError)
        expect(() => parseOptions(argv, where)).toThrow(message)
    })
})

describe('resolveFlowPath：操作腳本的名稱或路徑', () => {
    it('只寫名稱是內建的操作腳本', () => {
        expect(resolveFlowPath('correction', where)).toBe(path.join(where.flowsDir, 'correction.flow.js'))
    })

    it.each(['my.flow.js', './flows/a', 'C:\\work\\a.flow.js'])('有路徑分隔或以 .js 結尾的是路徑：%s', (value) => {
        expect(resolveFlowPath(value, where)).toBe(path.resolve(where.cwd, value))
    })
})
