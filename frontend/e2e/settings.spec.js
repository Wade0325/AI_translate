import { test, expect } from './support/test.js'
import { GEMINI_UPLOAD_NOTICE, GOOGLE_CONFIG, LOCAL_DATA, MASKED_KEY, PROVIDERS, reply } from './support/backend.js'
import { openPage, switchPage } from './support/steps.js'
import { PAGES } from '../src/constants/pages.js'

/** 設定頁上某個供應商的卡片。 */
const providerCard = (page, label) => page.locator('.ant-card').filter({ hasText: label })

/** 畫面送出的「儲存供應商設定」請求。 */
const saveRequests = (backend) => backend.requests.filter((r) => r.method === 'POST' && r.path === '/setting/models')

test('金鑰欄位只顯示遮罩值；沒改金鑰就儲存時，送回的是遮罩值', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'POST /setting/models': { success: true } },
    })
    await openPage(page, PAGES.settings)

    const gemini = providerCard(page, 'Gemini')
    await expect(gemini.getByPlaceholder('API Key')).toHaveValue(MASKED_KEY)
    // 本機不用金鑰，沒有金鑰欄位
    await expect(providerCard(page, '本機').getByPlaceholder('API Key')).toHaveCount(0)

    await gemini.getByRole('textbox').last().fill('請保留說話者標記')
    await gemini.getByRole('button', { name: 'Save' }).click()

    await expect(page.getByText('設定保存成功！')).toBeVisible()
    // 後端收到遮罩值時保留資料庫裡原本的金鑰（#10，由 tests 的 test_api_key_masking.py 涵蓋）
    expect(saveRequests(backend)).toEqual([
        expect.objectContaining({
            body: expect.objectContaining({ provider: 'google', apiKeys: [MASKED_KEY], prompt: '請保留說話者標記' }),
        }),
    ])
})

test('輸入新金鑰儲存後，欄位換成後端回的遮罩值，明文不留在畫面上', async ({ page, mockBackend }) => {
    const newKey = 'AIzaSyNEWKEY000000abcd'
    const newMasked = 'AIza**************abcd'
    let stored = MASKED_KEY
    const backend = await mockBackend({
        routes: {
            'GET /setting/models/google': () => ({ ...GOOGLE_CONFIG, apiKeys: [stored] }),
            'POST /setting/models': () => {
                stored = newMasked
                return { success: true }
            },
        },
    })
    await openPage(page, PAGES.settings)

    const keyField = providerCard(page, 'Gemini').getByPlaceholder('API Key')
    await keyField.fill(newKey)
    await providerCard(page, 'Gemini').getByRole('button', { name: 'Save' }).click()

    await expect(keyField).toHaveValue(newMasked)
    // 明文只送一次，給後端存起來
    expect(saveRequests(backend).map((r) => r.body.apiKeys)).toEqual([[newKey]])
    const fieldValues = await page.locator('input').evaluateAll((inputs) => inputs.map((input) => input.value))
    expect(fieldValues).not.toContain(newKey)
})

test('儲存失敗時顯示後端的原因，修改還留著', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: { 'POST /setting/models': reply(500, { detail: '資料庫被鎖住，請稍後再試' }) },
    })
    await openPage(page, PAGES.settings)

    const gemini = providerCard(page, 'Gemini')
    await gemini.getByRole('textbox').last().fill('請保留說話者標記')
    await gemini.getByRole('button', { name: 'Save' }).click()

    await expect(page.getByText('後端保存失敗: 資料庫被鎖住，請稍後再試')).toBeVisible()
    await expect(gemini.getByText('Unsaved changes')).toBeVisible()
    await expect(gemini.getByRole('textbox').last()).toHaveValue('請保留說話者標記')
})

test('金鑰只有一個欄位：舊版存了多把時只顯示第一把，儲存時只送第一把', async ({ page, mockBackend }) => {
    const secondKey = 'AIza********9999'
    const backend = await mockBackend({
        routes: {
            'GET /setting/models/google': { ...GOOGLE_CONFIG, apiKeys: [MASKED_KEY, secondKey] },
            'POST /setting/models': { success: true },
        },
    })
    await openPage(page, PAGES.settings)

    const gemini = providerCard(page, 'Gemini')
    await expect(gemini.getByPlaceholder('API Key')).toHaveCount(1)
    await expect(gemini.getByPlaceholder('API Key')).toHaveValue(MASKED_KEY)
    await expect(gemini.getByRole('button', { name: /Add API Key/ })).toHaveCount(0)

    await gemini.getByRole('textbox').last().fill('請保留說話者標記')
    await gemini.getByRole('button', { name: 'Save' }).click()

    await expect(page.getByText('設定保存成功！')).toBeVisible()
    // 後端只用第一把（#19）；第二把以後從來沒被用過，存檔時拿掉
    expect(saveRequests(backend).map((r) => r.body.apiKeys)).toEqual([[MASKED_KEY]])
})

test('清空金鑰欄位後儲存，送出空清單，後端就刪掉金鑰', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: { 'POST /setting/models': { success: true } },
    })
    await openPage(page, PAGES.settings)

    const gemini = providerCard(page, 'Gemini')
    await gemini.getByPlaceholder('API Key').fill('')
    await gemini.getByRole('button', { name: 'Save' }).click()

    await expect(page.getByText('設定保存成功！')).toBeVisible()
    expect(saveRequests(backend).map((r) => r.body.apiKeys)).toEqual([[]])
})

test('設定頁沒有 Default Model 與 Notifications；本機的 Test Connection 測預設模型', async ({ page, mockBackend }) => {
    // 本機有兩個模型，資料庫裡舊版設定頁存的是第二個：測試照樣測預設的第一個
    const model = (id) => ({ ...PROVIDERS[1].models[0], model: id, label: id })
    const twoLocalModels = PROVIDERS.map((p) => p.provider !== 'local' ? p : {
        ...p, models: [model('moss-align'), model('vibevoice-qwen3-asr')],
    })
    const backend = await mockBackend({
        routes: {
            'GET /providers': twoLocalModels,
            'GET /setting/models/local': { provider: 'Local', apiKeys: [], model: 'vibevoice-qwen3-asr', prompt: null },
            'POST /setting/test': { success: true, message: '本機已就緒：顯卡 測試用顯卡，moss-align 的模型權重都已下載' },
        },
    })
    await openPage(page, PAGES.settings)

    await expect(providerCard(page, '本機')).toBeVisible()
    await expect(page.getByText('Default Model')).toHaveCount(0)
    await expect(page.getByText('Notifications')).toHaveCount(0)
    await expect(page.getByText('Weekly Usage Report')).toHaveCount(0)

    await providerCard(page, '本機').getByRole('button', { name: 'Test Connection' }).click()

    await expect(page.getByText('本機已就緒')).toBeVisible()
    expect(backend.requests.filter((r) => r.path === '/setting/test').map((r) => r.body))
        .toEqual([{ provider: 'local', apiKeys: [], model: 'moss-align' }])
})

test('About 顯示版本號與新版本的下載頁連結，app 自己不連到 GitHub', async ({ page, mockBackend }) => {
    const external = []
    page.on('request', (request) => {
        const { hostname } = new URL(request.url())
        if (hostname !== '127.0.0.1' && hostname !== 'localhost') external.push(request.url())
    })
    await mockBackend({ routes: { 'GET /version': { version: 'v0.1.0-beta.1' } } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    await expect(about.getByText('v0.1.0-beta.1')).toBeVisible()
    const releases = about.getByRole('link', { name: 'GitHub Releases' })
    await expect(releases).toHaveAttribute('href', 'https://github.com/Wade0325/AI_translate/releases')
    // 在新分頁開，不帶 referrer；點了才連外
    await expect(releases).toHaveAttribute('target', '_blank')
    await expect(releases).toHaveAttribute('rel', 'noopener noreferrer')
    // 沒有任何對 GitHub 的請求
    expect(external.filter((url) => new URL(url).hostname.endsWith('github.com'))).toEqual([])
})

test('About 有回報問題的入口：連到 Issue 範本選單，提醒 Issues 是公開的（#24）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /version': { version: 'v0.1.0-beta.1' } } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    const issues = about.getByRole('link', { name: 'GitHub Issues' })
    // 範本選單，不是空白 Issue：每份範本開頭都有隱私提醒（.github/ISSUE_TEMPLATE）
    await expect(issues).toHaveAttribute('href', 'https://github.com/Wade0325/AI_translate/issues/new/choose')
    await expect(issues).toHaveAttribute('target', '_blank')
    await expect(issues).toHaveAttribute('rel', 'noopener noreferrer')
    await expect(about.getByText(/Issues 是公開的/)).toContainText('不要貼轉錄結果的內容，也不要附私人錄音或 API 金鑰')
})

test('讀不到版本號時照樣顯示下載頁連結', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /version': reply(500, { detail: '壞掉了' }) } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    await expect(about.getByText('讀不到')).toBeVisible()
    await expect(about.getByRole('link', { name: 'GitHub Releases' })).toBeVisible()
})

/** GET /diagnostics 回的診斷資訊（後端的 app/services/diagnostics.py 產生）。 */
const DIAGNOSTICS = '診斷資訊\n- 版本：v0.1.0-beta.1\n- 執行模式：免安裝模式\n- 作業系統：Windows 11（10.0.26100，AMD64）\n'

/** 畫面送出的「讀診斷資訊」請求。 */
const diagnosticsRequests = (backend) => backend.requests.filter((r) => r.path === '/diagnostics')

test('複製診斷資訊：按下才問後端，放進剪貼簿，並顯示複製了什麼（#24）', async ({ page, mockBackend }) => {
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
    const backend = await mockBackend({ routes: { 'GET /diagnostics': { text: DIAGNOSTICS } } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    await expect(about.getByText('不含檔名、金鑰、路徑與轉錄內容', { exact: false })).toBeVisible()
    // 開設定頁時不問：後端要查顯卡、nvidia-smi 與 ffmpeg
    expect(diagnosticsRequests(backend)).toEqual([])

    await about.getByRole('button', { name: '複製診斷資訊' }).click()

    await expect(page.getByText('已複製診斷資訊，可以貼進 GitHub Issue')).toBeVisible()
    // Windows 的剪貼簿把換行存成 \r\n
    const copied = await page.evaluate(() => navigator.clipboard.readText())
    expect(copied.replaceAll('\r\n', '\n')).toBe(DIAGNOSTICS)
    await expect(about.getByText('已複製以下內容：')).toBeVisible()
    await expect(about.getByRole('textbox', { name: '診斷資訊' })).toHaveValue(DIAGNOSTICS)
    expect(diagnosticsRequests(backend)).toHaveLength(1)
})

test('瀏覽器不給剪貼簿時，顯示診斷資訊讓使用者自己複製', async ({ page, mockBackend }) => {
    // 用區網 IP 開 Docker 模式時沒有 navigator.clipboard；使用者拒絕權限時 writeText 失敗
    await page.addInitScript(() => {
        navigator.clipboard.writeText = () => Promise.reject(new DOMException('denied', 'NotAllowedError'))
    })
    await mockBackend({ routes: { 'GET /diagnostics': { text: DIAGNOSTICS } } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    await about.getByRole('button', { name: '複製診斷資訊' }).click()

    await expect(page.getByText('瀏覽器不允許自動複製，請選取下面的文字自己複製')).toBeVisible()
    await expect(about.getByText('請選取以下內容自己複製：')).toBeVisible()
    await expect(about.getByRole('textbox', { name: '診斷資訊' })).toHaveValue(DIAGNOSTICS)
})

test('讀不到診斷資訊時說明原因，不顯示空白的內容', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /diagnostics': reply(500, { detail: '壞掉了' }) } })
    await openPage(page, PAGES.settings)

    const about = providerCard(page, 'About')
    await about.getByRole('button', { name: '複製診斷資訊' }).click()

    await expect(page.getByText('讀不到診斷資訊：壞掉了')).toBeVisible()
    await expect(about.getByRole('textbox', { name: '診斷資訊' })).toHaveCount(0)
})

/** 「資料與隱私」卡片上的保留音檔：retained 蓋過假後端預設的那一份。 */
const localData = (retained, extra = {}) => ({
    ...LOCAL_DATA, ...extra, retained_audio: { ...LOCAL_DATA.retained_audio, ...retained },
})

/** 畫面送出的「刪除全部保留音檔」請求。 */
const deleteRequests = (backend) => backend.requests.filter((r) => r.method === 'DELETE')

test('資料與隱私：說明保留音檔留多久、放在哪，確認後立即刪除全部（#231 Q1）', async ({ page, mockBackend }) => {
    let current = localData({ file_count: 2, total_bytes: 3 * 1024 * 1024 })
    const backend = await mockBackend({
        routes: {
            'GET /local-data': () => current,
            'DELETE /local-data/retained-audio': () => {
                current = localData({ file_count: 0, total_bytes: 0 })
                return { deleted: 2, failed: 0 }
            },
        },
    })
    await openPage(page, PAGES.settings)

    const card = providerCard(page, '資料與隱私')
    await expect(card.getByText(/留 30 天：從上傳算起，校正或標過確認狀態的從最後一次算起，關閉 app 時沒做完的從記成失敗時算起。超過的在下次開啟 app 時刪除/)).toBeVisible()
    await expect(card.getByText('/app/audio_store')).toBeVisible()
    await expect(card.getByText('目前保留 2 個音檔，共 3.0 MB')).toBeVisible()
    // Docker 模式沒有單一的資料夾，不說明 data 資料夾
    await expect(card.getByText('資料放在哪')).toHaveCount(0)

    // 刪除不可逆：先確認才送出
    await card.getByRole('button', { name: '立即刪除全部保留音檔' }).click()
    await expect(page.getByText('刪除全部保留音檔？')).toBeVisible()
    expect(deleteRequests(backend)).toEqual([])
    await page.getByRole('button', { name: /^刪\s*除$/ }).click()

    await expect(page.getByText('已刪除 2 個保留音檔')).toBeVisible()
    await expect(card.getByText('目前保留 0 個音檔，共 0 MB')).toBeVisible()
    await expect(card.getByRole('button', { name: '立即刪除全部保留音檔' })).toBeDisabled()
    expect(deleteRequests(backend).map((r) => r.path)).toEqual(['/local-data/retained-audio'])
})

test('資料與隱私：取消確認就不刪；有刪不掉的照實說', async ({ page, mockBackend }) => {
    const backend = await mockBackend({
        routes: {
            'GET /local-data': localData({ file_count: 3, total_bytes: 10 }),
            'DELETE /local-data/retained-audio': { deleted: 2, failed: 1 },
        },
    })
    await openPage(page, PAGES.settings)

    const card = providerCard(page, '資料與隱私')
    await card.getByRole('button', { name: '立即刪除全部保留音檔' }).click()
    await page.getByRole('button', { name: /^取\s*消$/ }).click()
    expect(deleteRequests(backend)).toEqual([])

    await card.getByRole('button', { name: '立即刪除全部保留音檔' }).click()
    await page.getByRole('button', { name: /^刪\s*除$/ }).click()
    await expect(page.getByText('已刪除 2 個保留音檔；1 個正在使用中，沒刪掉，請稍後再試')).toBeVisible()
})

test('資料與隱私：免安裝版說明 data 資料夾裡哪些是個人資料，以及日誌檔（#231 Q5、Q7）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /local-data': localData({ retention_days: 0, folder: 'D:\\Mimiji\\data\\audio_store' },
                { data_folder: 'D:\\Mimiji\\data' }),
        },
    })
    await openPage(page, PAGES.settings)

    const card = providerCard(page, '資料與隱私')
    await expect(card.getByText(/不會自動刪除/)).toBeVisible()
    await expect(card.getByText('D:\\Mimiji\\data', { exact: true })).toBeVisible()
    await expect(card.getByText(/任務紀錄、轉錄結果、Gemini 任務送出的提示詞（不含使用者文稿）與 API 金鑰/)).toBeVisible()
    await expect(card.getByText(/日誌檔，回報問題時附上；不含原檔名、提示詞與轉錄內容/)).toBeVisible()
    await expect(card.getByText(/先關掉 app，再刪掉 models 以外的項目/)).toBeVisible()
})

test('Gemini 的卡片說明音檔會上傳到 Google，並連到條款原文；本機沒有（#231 Q6）', async ({ page, mockBackend }) => {
    await mockBackend()
    await openPage(page, PAGES.settings)

    const gemini = providerCard(page, 'Gemini')
    await expect(gemini.getByText(/音檔、提示詞與使用者文稿會上傳到 Google/)).toBeVisible()
    const terms = gemini.getByRole('link', { name: '條款原文' })
    await expect(terms).toHaveAttribute('href', GEMINI_UPLOAD_NOTICE.terms_url)
    await expect(terms).toHaveAttribute('rel', 'noopener noreferrer')
    await expect(providerCard(page, '本機').getByRole('link', { name: '條款原文' })).toHaveCount(0)
})

const MOSS_MODEL_CARD = 'https://huggingface.co/OpenMOSS-Team/MOSS-Transcribe-Diarize/blob/704aa4a9c304e8520be88901e0d1960158ef5b15/README.md'
const ALIGNER_MODEL_CARD = 'https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B-hf/blob/c07281df297b9905d24a508279258cccf987a064/README.md'
const VIBEVOICE_MODEL_CARD = 'https://huggingface.co/microsoft/VibeVoice-ASR-HF/blob/f22241c2062b3b25272bf117397e03d73381037a/README.md'

const RTX_4060 = {
    id: 'GPU-4060', kind: 'gpu', label: '顯卡｜NVIDIA GeForce RTX 4060（8 GB）', available: true,
    unavailable_reason: null, vram_notice: null,
}
const LAPTOP_CPU = {
    id: 'cpu', kind: 'cpu', label: 'CPU｜Intel Core i5-1135G7', available: true, unavailable_reason: null,
    vram_notice: null,
}

/**
 * 免安裝模式的本機模型權重狀態（GET /setting/local-models/status）：8 GB 的顯卡（預設的裝置）與 CPU，預設模型的
 * 權重都已下載。fields 蓋過其中的欄位。
 */
const localStatus = (fields) => ({
    standalone: true, devices: [RTX_4060, LAPTOP_CPU], default_device: RTX_4060.id, local_problem: null,
    hf_home: 'data/models/hf_cache', default_model: 'moss-align',
    required_size_gb: 3.7, optional_size_gb: 20.8,
    models: [
        {
            repo_id: 'OpenMOSS-Team/MOSS-Transcribe-Diarize', downloaded: true, required: true, used_by: ['moss-align', 'moss-qwen3-asr'],
            license: 'apache-2.0', model_card_url: MOSS_MODEL_CARD,
        },
        {
            repo_id: 'Qwen/Qwen3-ForcedAligner-0.6B-hf', downloaded: true, required: true, used_by: ['moss-align', 'moss-qwen3-asr', 'vibevoice-qwen3-asr'],
            license: 'apache-2.0', model_card_url: ALIGNER_MODEL_CARD,
        },
        {
            repo_id: 'microsoft/VibeVoice-ASR-HF', downloaded: true, required: false, used_by: ['vibevoice-qwen3-asr'],
            license: 'mit', model_card_url: VIBEVOICE_MODEL_CARD,
        },
    ],
    all_downloaded: true, optional_downloaded: true,
    download: { state: 'idle', target: null, repo_index: 0, repo_count: 2, current_repo: null, downloaded_bytes: null, total_bytes: null, error: null },
    ...fields,
})

test('本機卡片顯示預設的裝置；顯卡記憶體低於最低需求時提示（#11 Q2、#406）', async ({ page, mockBackend }) => {
    const notice = '顯卡記憶體 8 GB 沒有測過（建議 16 GB、至少 12 GB）。長音檔會切成約 26 分鐘一段，各段的說話者編號比較容易對不上'
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': localStatus({ devices: [{ ...RTX_4060, vram_notice: notice }, LAPTOP_CPU] }),
        },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('預設裝置：顯卡｜NVIDIA GeForce RTX 4060（8 GB）')).toBeVisible()
    await expect(local.getByText(notice)).toBeVisible()
})

test('本機卡片列出這台電腦的每個裝置與預設的那一個，停用的寫原因（#402 Q16、#407）', async ({ page, mockBackend }) => {
    const intel = {
        id: 'display-1', kind: 'gpu', label: '顯卡｜Intel UHD Graphics 770', available: false,
        unavailable_reason: '不支援：本機只能用 NVIDIA 顯卡', vram_notice: null,
    }
    await mockBackend({
        routes: { 'GET /setting/local-models/status': localStatus({ devices: [RTX_4060, LAPTOP_CPU, intel] }) },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models (本機模型)')
    await expect(local.getByText('預設裝置：顯卡｜NVIDIA GeForce RTX 4060（8 GB）')).toBeVisible()
    // 和轉錄頁的裝置選單同樣的文字與順序
    await expect(local.getByRole('list', { name: '這台電腦的裝置' }).getByRole('listitem')).toHaveText([
        '顯卡｜NVIDIA GeForce RTX 4060（8 GB）',
        'CPU｜Intel Core i5-1135G7',
        '顯卡｜Intel UHD Graphics 770（不支援：本機只能用 NVIDIA 顯卡）',
    ])
    // 卡片的標題不再只講顯卡：本機也能用 CPU 轉錄
    await expect(page.getByText(/GPU 模型/)).toHaveCount(0)
})

test('沒有可用的顯卡時，本機卡片寫用 CPU，可以下載模型權重（#406）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': localStatus({
                devices: [LAPTOP_CPU], default_device: 'cpu',
                models: localStatus({}).models.map((m) => ({ ...m, downloaded: false })),
                all_downloaded: false,
            }),
        },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('預設裝置：CPU｜Intel Core i5-1135G7')).toBeVisible()
    await expect(local.getByText(/不能用|不可用/)).toHaveCount(0)
    await expect(local.getByRole('button', { name: /下載模型權重/ })).toBeEnabled()
})

test('顯卡和 CPU 都用不了時，本機卡片寫原因，也不能下載模型權重（#11 Q4、#406）', async ({ page, mockBackend }) => {
    const problem = '目前的 PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980），記憶體也不夠用 CPU 轉錄（需要約 16 GB，Windows 看得到的只有 7.8 GB），本機轉錄不能用，可以改用 Gemini'
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': localStatus({
                devices: [{ ...LAPTOP_CPU, available: false, unavailable_reason: '記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB' }],
                default_device: null, local_problem: problem,
                models: localStatus({}).models.map((m) => ({ ...m, downloaded: false })),
                all_downloaded: false,
            }),
        },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText(problem)).toBeVisible()
    await expect(local.getByRole('button', { name: /下載模型權重/ })).toBeDisabled()
})

test('本機卡片照模型卡列出每份權重的授權，連到下載的那個版本的模型卡（#24）', async ({ page, mockBackend }) => {
    await mockBackend({ routes: { 'GET /setting/local-models/status': localStatus({}) } })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('授權：apache-2.0')).toHaveCount(2)
    const cards = local.getByRole('link', { name: 'Hugging Face 模型卡' })
    await expect(cards).toHaveCount(2)
    await expect(cards.first()).toHaveAttribute('href', MOSS_MODEL_CARD)
    await expect(cards.last()).toHaveAttribute('href', ALIGNER_MODEL_CARD)
    await expect(cards.first()).toHaveAttribute('target', '_blank')
    await expect(cards.first()).toHaveAttribute('rel', 'noopener noreferrer')
    await expect(local.getByText(/模型權重從 Hugging Face 下載，不隨本程式散布，使用時依各自模型卡上的授權/)).toBeVisible()
})

test('本機卡片只列本機轉錄要的權重，不提供選用模型的下載（#20）', async ({ page, mockBackend }) => {
    // 選用模型（MOSS + Qwen3-ASR、舊版 VibeVoice）不在選單上：沒下載的選用權重也不列、不提供下載
    const models = localStatus({}).models.map((m) => (m.required ? m : { ...m, downloaded: false }))
    await mockBackend({
        routes: { 'GET /setting/local-models/status': localStatus({ models, optional_downloaded: false }) },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('OpenMOSS-Team/MOSS-Transcribe-Diarize')).toBeVisible()
    await expect(local.getByText('microsoft/VibeVoice-ASR-HF')).toHaveCount(0)
    await expect(local.getByText('授權：mit')).toHaveCount(0)
    await expect(local.getByText(/選用/)).toHaveCount(0)
    await expect(local.getByRole('button', { name: /下載/ })).toHaveCount(0)
})

test('下載權重時，進度照已下載的位元組計算（#24）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': localStatus({
                all_downloaded: false,
                download: {
                    state: 'downloading', target: 'moss-align', repo_index: 1, repo_count: 2,
                    current_repo: 'OpenMOSS-Team/MOSS-Transcribe-Diarize',
                    downloaded_bytes: 1_400_000_000, total_bytes: 3_680_402_102, error: null,
                },
            }),
        },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('下載中 (1/2): OpenMOSS-Team/MOSS-Transcribe-Diarize')).toBeVisible()
    await expect(local.getByText('已下載 1.4 GB / 3.7 GB')).toBeVisible()
    await expect(local.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '38')
})

test('下載中斷時說明哪些會保留（#24）', async ({ page, mockBackend }) => {
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': localStatus({
                all_downloaded: false,
                download: {
                    state: 'failed', target: 'moss-align', repo_index: 1, repo_count: 2, current_repo: 'OpenMOSS-Team/MOSS-Transcribe-Diarize',
                    downloaded_bytes: 1_400_000_000, total_bytes: 3_680_402_102,
                    error: '請確認網路連線與磁碟空間，一直失敗的話請回報問題',
                },
            }),
        },
    })
    await openPage(page, PAGES.settings)

    const local = providerCard(page, 'Local Models')
    await expect(local.getByText('請確認網路連線與磁碟空間，一直失敗的話請回報問題。已下載完成的檔案會保留，重新下載只補沒下載完的檔案。')).toBeVisible()
    await expect(local.getByRole('button', { name: '重試下載' })).toBeVisible()
})

const MOSS_REPO = 'OpenMOSS-Team/MOSS-Transcribe-Diarize'

/** 還沒下載預設模型權重的電腦；download 蓋過下載狀態的欄位。 */
const notDownloaded = (download = {}) => localStatus({
    models: localStatus({}).models.map((m) => ({ ...m, downloaded: false })),
    all_downloaded: false,
    download: { ...localStatus({}).download, ...download },
})

/** 正在下載，已經下載了 bytes 個位元組。 */
const downloading = (bytes) => notDownloaded({
    state: 'downloading', target: 'moss-align', repo_index: 1, current_repo: MOSS_REPO,
    downloaded_bytes: bytes, total_bytes: 3_680_402_102,
})

test('按下載之後進度自己更新，下載完按鈕消失；中途離開再回來，看到的是現在的進度', async ({ page, mockBackend }) => {
    // 假的時鐘：不真的等兩次詢問之間的那幾秒
    await page.clock.install()
    const machine = { status: notDownloaded() }
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': () => machine.status,
            'POST /setting/local-models/download': () => {
                machine.status = downloading(0)
                return { started: true, repos: [MOSS_REPO] }
            },
        },
    })
    await openPage(page, PAGES.settings)
    const local = providerCard(page, 'Local Models')
    const downloadButton = local.getByRole('button', { name: /下載/ })

    await downloadButton.click()
    await expect(local.getByText('已下載 0 MB / 3.7 GB')).toBeVisible()
    await expect(downloadButton).toHaveCount(0)

    machine.status = downloading(1_400_000_000)
    await page.clock.runFor(2000)
    await expect(local.getByText('已下載 1.4 GB / 3.7 GB')).toBeVisible()

    await switchPage(page, PAGES.transcribe)
    await expect(page).toHaveURL(PAGES.transcribe.path)
    machine.status = downloading(2_000_000_000)
    await switchPage(page, PAGES.settings)
    await expect(local.getByText('已下載 2.0 GB / 3.7 GB')).toBeVisible()

    machine.status = localStatus({ download: { ...downloading(3_680_402_102).download, state: 'completed' } })
    await page.clock.runFor(2000)
    await expect(local.getByRole('progressbar')).toHaveCount(0)
    await expect(downloadButton).toHaveCount(0)
    await expect(local.getByText('未下載')).toHaveCount(0)
})

test('不能開始下載時（例如磁碟空間不足）寫原因，再按一次就清掉', async ({ page, mockBackend }) => {
    const reason = '磁碟空間不足：需要約 6 GB，目前剩餘 1.2 GB'
    const machine = { status: notDownloaded(), full: true }
    await mockBackend({
        routes: {
            'GET /setting/local-models/status': () => machine.status,
            'POST /setting/local-models/download': () => {
                if (machine.full) return reply(400, { detail: reason })
                machine.status = downloading(0)
                return { started: true, repos: [MOSS_REPO] }
            },
        },
    })
    await openPage(page, PAGES.settings)
    const local = providerCard(page, 'Local Models')

    await local.getByRole('button', { name: '下載模型權重 (~3.7 GB)' }).click()
    await expect(local.getByText(reason)).toBeVisible()

    machine.full = false
    await local.getByRole('button', { name: '下載模型權重 (~3.7 GB)' }).click()
    await expect(local.getByText('已下載 0 MB / 3.7 GB')).toBeVisible()
    await expect(local.getByText(reason)).toHaveCount(0)
})
