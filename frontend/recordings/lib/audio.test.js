import { describe, expect, it } from 'vitest'
import { audioSecondsFor, toneWav } from './audio.js'

describe('toneWav：錄影時上傳的測試音檔', () => {
    it('是單聲道、16 位元、照指定取樣率與長度的 WAV', () => {
        const wav = toneWav({ seconds: 2, sampleRate: 8000 })

        expect(wav.toString('ascii', 0, 4)).toBe('RIFF')
        expect(wav.toString('ascii', 8, 16)).toBe('WAVEfmt ')
        expect(wav.readUInt16LE(20)).toBe(1) // PCM
        expect(wav.readUInt16LE(22)).toBe(1) // 單聲道
        expect(wav.readUInt32LE(24)).toBe(8000)
        expect(wav.readUInt16LE(34)).toBe(16)
        expect(wav.toString('ascii', 36, 40)).toBe('data')
        expect(wav.readUInt32LE(40)).toBe(2 * 8000 * 2)
        expect(wav.length).toBe(44 + 2 * 8000 * 2)
        expect(wav.readUInt32LE(4)).toBe(wav.length - 8)
    })

    it('內容是小聲的正弦波，不是靜音', () => {
        const wav = toneWav({ seconds: 0.01, sampleRate: 16000 })
        const samples = Array.from({ length: 160 }, (_, i) => wav.readInt16LE(44 + i * 2))

        expect(Math.max(...samples)).toBeGreaterThan(3000)
        expect(Math.max(...samples.map(Math.abs))).toBeLessThanOrEqual(Math.round(0.1 * 32767))
    })
})

describe('audioSecondsFor：測試音檔要多長', () => {
    it('沒給轉錄結果時 30 秒（蓋過 recording_app.py 預設的片段）', () => {
        expect(audioSecondsFor(null)).toBe(30)
    })

    it('蓋過最晚結束的片段再多 2 秒', () => {
        expect(audioSecondsFor({ lines: [[0, 10, 0, '短'], [40, 45.5, 1, '長']] })).toBe(48)
        expect(audioSecondsFor({ lines: [[0, 10, 0, '短']] })).toBe(30)
    })
})
