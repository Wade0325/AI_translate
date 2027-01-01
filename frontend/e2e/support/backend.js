/**
 * 資料的形狀照後端實際的回應，
 * 欄位一改名，這裡要跟著改。
 */

export const GEMINI_UPLOAD_NOTICE = {
    text: '音檔、提示詞與使用者文稿會上傳到 Google。金鑰所屬的專案沒有啟用計費時（免費層），'
        + 'Google 可能拿這些內容改善產品，也可能由人工審閱；條款要求不要送出敏感或個人資訊。',
    terms_url: 'https://ai.google.dev/gemini-api/terms',
}

export const PROVIDERS = [
    {
        provider: 'local',
        label: '本機',
        requires_api_key: false,
        checks_transcribing_machine: true,
        upload_notice: null,
        models: [
            {
                model: 'moss-align',
                label: 'MOSS-Transcribe-Diarize',
                capabilities: {
                    single_pass_seconds: 4200.0, queue: 'local_asr', can_terminate: false,
                    split_retry_on_failure: false, accepts_prompt: false, accepts_user_text: false,
                    supports_batch: false, supports_flex: false, pricing: 'free', remove_silence: false,
                },
            },
        ],
    },
    {
        provider: 'google',
        label: 'Gemini',
        requires_api_key: true,
        checks_transcribing_machine: false,
        upload_notice: GEMINI_UPLOAD_NOTICE,
        models: [
            {
                model: 'gemini-3.5-flash',
                label: 'gemini-3.5-flash',
                capabilities: {
                    single_pass_seconds: 900.0, queue: 'celery', can_terminate: true,
                    split_retry_on_failure: true, accepts_prompt: true, accepts_user_text: true,
                    supports_batch: true, supports_flex: true, pricing: 'per_token', remove_silence: true,
                },
            },
        ],
    },
]

export const GPU_DEVICE = {
    id: 'GPU-c4a26d6e-f99e-efda-2728-7682d6d22d21', kind: 'gpu', label: '顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）',
    available: true, unavailable_reason: null, vram_notice: null,
}
export const CPU_DEVICE = {
    id: 'cpu', kind: 'cpu', label: 'CPU｜Intel Core i7-12700K', available: true, unavailable_reason: null, vram_notice: null,
}

export const readiness = (fields) => ({
    checked: true, ready: true, reason: null, message: null,
    devices: [GPU_DEVICE, CPU_DEVICE], default_device: GPU_DEVICE.id, ...fields,
})

export const MASKED_KEY = 'AIza********wxyz'

export const GOOGLE_CONFIG = { provider: 'Google', apiKeys: [MASKED_KEY], model: 'gemini-3.5-flash', prompt: null }

export const TRANSCRIPTS = {
    lrc: '[00:00.000][S0]測試的第一句\n[00:02.500][S0]測試的第二句\n',
    srt: '1\n00:00:00,000 --> 00:00:02,500\n[S0]測試的第一句\n\n2\n00:00:02,500 --> 00:00:05,000\n[S0]測試的第二句\n',
    vtt: 'WEBVTT\n\n00:00:00.000 --> 00:00:02.500\n[S0]測試的第一句\n\n00:00:02.500 --> 00:00:05.000\n[S0]測試的第二句\n',
    txt: '[S0]測試的第一句\n[S0]測試的第二句\n',
}

export const LOCAL_DATA = {
    data_folder: null,
    retained_audio: { enabled: true, retention_days: 30, folder: '/app/audio_store', file_count: 0, total_bytes: 0 },
    meeting_audio: null,
}

const MORE_EXTENSIONS = { AMR: ['.awb'], OGG: ['.oga'], '3GP': ['.3gpp'] }

const uploadFormats = (kind, labels) => labels.flatMap((label) =>
    [`.${label.toLowerCase()}`, ...(MORE_EXTENSIONS[label] ?? [])].map((extension) => ({ extension, label, kind })))

export const UPLOAD_LIMITS = {
    formats: [
        ...uploadFormats('audio', ['MP3', 'WAV', 'M4A', 'FLAC', 'AAC', 'AMR', '3GA', 'OGG', 'OPUS', 'QTA']),
        ...uploadFormats('video', ['MP4', 'MOV', 'MKV', 'WebM', 'AVI', 'WMV', 'M4V', '3GP', 'MPG', 'MPEG']),
    ],
    max_bytes: 2 * 1024 ** 3,
}

const EMPTY_STATS = {
    total_tasks: 0, completed_tasks: 0, failed_tasks: 0, success_rate: 0.0, total_cost: 0.0,
    total_tokens: 0, total_audio_duration_seconds: 0.0, avg_processing_time_seconds: 0.0,
}

export const currentTasks = (fields = {}) => ({
    processing: [], queued: [], failed: [], batches: [], unseen_completed: 0, ...fields,
})

export function unseenOnServer(unseen, processing = []) {
    const server = { unseen, processing }
    return Object.assign(server, {
        routes: {
            'GET /tasks': () => currentTasks({ processing: server.processing, unseen_completed: server.unseen }),
            'POST /tasks/seen': () => {
                const seen = server.unseen
                server.unseen = 0
                return { seen }
            },
        },
    })
}

const DEFAULT_ROUTES = {
    'GET /providers': PROVIDERS,
    'GET /version': { version: 'v0.1.0-test' },
    'GET /upload/limits': UPLOAD_LIMITS,
    'GET /setting/models/google': GOOGLE_CONFIG,
    'GET /setting/models/local': { provider: 'Local', apiKeys: [], model: null, prompt: null },
    'GET /setting/local-models/status': { standalone: false },
    'GET /setting/local-models/readiness': {
        checked: false, ready: null, reason: null, message: null, devices: [], default_device: null,
    },
    'GET /setting/local-models/power': { on_battery: false },
    'GET /local-data': LOCAL_DATA,
    'GET /history/usage': { daily: [], by_model: [], pricing: [] },
    'GET /history/stats': EMPTY_STATS,
    'GET /history': { items: [], total: 0, page: 1, page_size: 10, total_pages: 1 },
    'GET /history/active': [],
    'GET /history/:task_uuid/download/:fmt': ({ params }) => TRANSCRIPTS[params.fmt],
    'GET /batch/tasks': [],
    'GET /tasks': currentTasks(),
    'POST /tasks/seen': { seen: 0 },
    'GET /meetings/:meeting_id': () => reply(404, { detail: '會議的功能沒有開' }),
    'GET /vad/enabled': { enabled: false },
}

const REPLY = Symbol('reply')

export const reply = (status, body) => ({ [REPLY]: true, status, body })

export function gate() {
    let open
    const opened = new Promise((resolve) => { open = resolve })
    return { opened, open }
}

function toFulfill(response) {
    const { status, body } = response?.[REPLY] ? response : { status: 200, body: response }
    return typeof body === 'string'
        ? { status, contentType: 'text/plain; charset=utf-8', body }
        : { status, json: body }
}

function findRoute(table, key) {
    if (key in table) return { handler: table[key], params: {} }
    for (const [pattern, handler] of Object.entries(table)) {
        if (!pattern.includes('/:')) continue
        const names = []
        const source = pattern.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/:(\w+)/g, (_, name) => {
            names.push(name)
            return '([^/]+)'
        })
        const match = new RegExp(`^${source}$`).exec(key)
        if (match) return { handler, params: Object.fromEntries(names.map((name, i) => [name, decodeURIComponent(match[i + 1])])) }
    }
    return null
}

function requestBody(request) {
    try {
        return request.postDataJSON()
    } catch {
        return request.postData()
    }
}

export const QUEUED_TEXT = '排隊中'

export const COMPLETED_TEXT = '完成'

export const SUBMISSION_FAILED_TEXT = '提交任務失敗，任務沒有開始。請重新轉錄；一直失敗時，請到設定頁回報問題並附上日誌'

export function transcriptionMessages(request) {
    const task_uuid = `task-${request.file_uid}`
    return {
        queued: { task_uuid, status_code: 'PROCESSING', status_text: QUEUED_TEXT, file_uid: request.file_uid },
        processing: { task_uuid, status_code: 'PROCESSING', status_text: '轉錄中', file_uid: request.file_uid },
        completed: {
            task_uuid,
            status_code: 'COMPLETED',
            status_text: COMPLETED_TEXT,
            file_uid: request.file_uid,
            result: {
                task_uuid,
                transcripts: TRANSCRIPTS,
                tokens_used: 0,
                cost: 0.0,
                model: request.model,
                source_language: request.source_lang,
                audio_duration_seconds: 5.0,
                speaker_count: 2,
                selected_speaker_count: request.speaker_count ?? 'auto',
                tail_loss_from_seconds: null,
            },
        },
    }
}

async function completeTranscription(request, send) {
    const { queued, processing, completed } = transcriptionMessages(request)
    send(queued)
    send(processing)
    send(completed)
}

const TRANSCRIPTION_SOCKET = /^\/api\/v1\/ws\/[^/]+$/

const REATTACH_SOCKET = /^\/api\/v1\/ws\/([^/]+)\/tasks\/([^/]+)$/

const BATCH_SOCKET = /^\/api\/v1\/batch\/ws\/[^/]+$/

const BATCH_REATTACH_SOCKET = /^\/api\/v1\/batch\/ws\/([^/]+)\/reattach$/

export async function mockBackend(page, {
    routes = {}, transcribe = completeTranscription, batch, reattach, batchReattach,
} = {}) {
    const table = { ...DEFAULT_ROUTES, ...routes }
    const backend = {
        requests: [], transcriptionRequests: [], reattachments: [], batchReattachments: [], unhandled: [], external: [],
    }

    await page.route((url) => url.hostname !== '127.0.0.1' && url.hostname !== 'localhost',
        (route) => {
            backend.external.push(route.request().url())
            return route.abort()
        })

    await page.route('**/api/v1/**', async (route) => {
        const request = route.request()
        const url = new URL(request.url())
        const path = url.pathname.replace(/^\/api\/v1/, '')
        const key = `${request.method()} ${path}`
        const entry = {
            method: request.method(), path, query: Object.fromEntries(url.searchParams), body: requestBody(request),
        }
        backend.requests.push(entry)

        const matched = findRoute(table, key)
        if (!matched) {
            backend.unhandled.push(key)
            await route.fulfill({ status: 404, json: { detail: `假後端沒有設定 ${key}` } })
            return
        }
        const { handler, params } = matched
        const response = typeof handler === 'function' ? await handler({ ...entry, params }) : handler
        await route.fulfill(toFulfill(response))
    })

    await page.routeWebSocket((url) => url.pathname.startsWith('/api/'), (ws) => {
        const path = new URL(ws.url()).pathname
        const id = path.split('/').pop()
        const send = (payload) => ws.send(JSON.stringify(payload))
        const close = () => ws.close()
        const reattaching = REATTACH_SOCKET.exec(path)
        const reattachingBatch = BATCH_REATTACH_SOCKET.exec(path)
        if (batchReattach && reattachingBatch) {
            backend.batchReattachments.push(reattachingBatch[1])
            ws.onMessage(() => {})
            batchReattach(reattachingBatch[1], send, close)
        } else if (reattach && reattaching) {
            const task = { file_uid: reattaching[1], task_uuid: reattaching[2] }
            backend.reattachments.push(task)
            ws.onMessage(() => {})
            reattach(task, send, close)
        } else if (TRANSCRIPTION_SOCKET.test(path)) {
            ws.onMessage(async (message) => {
                const data = JSON.parse(String(message))
                if (data.type === 'ping') return
                backend.transcriptionRequests.push(data)
                await transcribe({ ...data, file_uid: id }, send, close)
            })
        } else if (batch && BATCH_SOCKET.test(path)) {
            ws.onMessage(async (message) => {
                const data = JSON.parse(String(message))
                if (data.type === 'ping') return
                await batch({ ...data, batch_id: id }, send, close)
            })
        } else {
            backend.unhandled.push(`WebSocket ${path}`)
            ws.close()
        }
    })

    return backend
}
