import { Buffer } from 'node:buffer'

/**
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
    const amplitude = 0.1 * 32767
    for (let i = 0; i < samples; i++) {
        wav.writeInt16LE(Math.round(amplitude * Math.sin((2 * Math.PI * frequency * i) / sampleRate)), 44 + i * 2)
    }
    return wav
}

/** @param {{ lines?: Array<[number, number, number, string]> } | null} transcript */
export function audioSecondsFor(transcript) {
    const ends = (transcript?.lines ?? []).map((line) => Number(line[1]))
    return Math.max(30, Math.ceil(Math.max(0, ...ends)) + 2)
}
