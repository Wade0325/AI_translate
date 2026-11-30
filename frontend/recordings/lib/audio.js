import { Buffer } from 'node:buffer'

/**
 * 錄影時上傳的測試音檔：單聲道、16 位元的 WAV，內容是小聲的正弦波。
 *
 * 假供應商不聽音檔內容，照劇本回片段；音檔只要是 app 收得下、播得了的真檔案。不用使用者的錄音，
 * 也不用合成語音（隱私優先，見 CLAUDE.md）。
 *
 * @param {{ seconds: number, sampleRate?: number, frequency?: number }} options
 * @returns {Buffer}
 */
export function toneWav({ seconds, sampleRate = 16000, frequency = 440 }) {
    const samples = Math.round(seconds * sampleRate)
    const dataBytes = samples * 2
    const wav = Buffer.alloc(44 + dataBytes)
    wav.write('RIFF', 0, 'ascii')
    wav.writeUInt32LE(36 + dataBytes, 4)
    wav.write('WAVEfmt ', 8, 'ascii')
    wav.writeUInt32LE(16, 16) // fmt 區塊的長度
    wav.writeUInt16LE(1, 20) // PCM
    wav.writeUInt16LE(1, 22) // 單聲道
    wav.writeUInt32LE(sampleRate, 24)
    wav.writeUInt32LE(sampleRate * 2, 28) // 每秒的位元組數
    wav.writeUInt16LE(2, 32) // 每個取樣的位元組數
    wav.writeUInt16LE(16, 34)
    wav.write('data', 36, 'ascii')
    wav.writeUInt32LE(dataBytes, 40)
    // 音量約 -20 dBFS：播得出來，不會太吵
    const amplitude = 0.1 * 32767
    for (let i = 0; i < samples; i++) {
        wav.writeInt16LE(Math.round(amplitude * Math.sin((2 * Math.PI * frequency * i) / sampleRate)), 44 + i * 2)
    }
    return wav
}

/**
 * 測試音檔要多長：蓋過劇本裡最晚結束的片段再多 2 秒，至少 30 秒（recording_app.py 預設的片段在 20 秒內結束）。
 *
 * @param {{ lines?: Array<[number, number, number, string]> } | null} transcript 操作腳本給的轉錄結果
 */
export function audioSecondsFor(transcript) {
    const ends = (transcript?.lines ?? []).map((line) => Number(line[1]))
    return Math.max(30, Math.ceil(Math.max(0, ...ends)) + 2)
}
