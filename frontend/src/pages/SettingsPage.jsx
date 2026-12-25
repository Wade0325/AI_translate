// @ts-nocheck
import { useState, useEffect, useCallback } from "react"
import { Card, Button, Input, Typography, Row, Col, Spin, Divider, Progress, Alert } from "antd"
import { Key, Save, Cpu, Download, CheckCircle2, Info } from "lucide-react"
import { useModelManager } from "../components/ModelManager"
import { ReasonText } from "../components/disabled-reason"
import { TextWithLinks } from "../components/text-with-links"
import { DiagnosticsCopy } from "../components/DiagnosticsCopy"
import { LocalDataCard } from "../components/LocalDataCard"
import { UploadNotice } from "../components/UploadNotice"
import { PAGES } from "../constants/pages"
import { PROVIDER_LIST_FAILED, useProviderList } from "../hooks/useProviderList"
import { providerOptions, providerPromptDisabledReason, requiresApiKey, uploadNotice } from "../utils/providerList"
import { downloadProgress } from "../utils/weightsDownload"
import { deviceLabel } from "../utils/localDevices"
import { api } from "../services/api"

const { Text } = Typography
const { TextArea } = Input

export default function SettingsPage() {
    const { getProviderConfig, saveProviderConfig, handleTestProvider } = useModelManager()
    const { providerList, failed: providerListFailed, reload: reloadProviderList } = useProviderList()

    const [providerForms, setProviderForms] = useState({})
    const [loading, setLoading] = useState(true)

    useEffect(() => {
        if (!providerList) return
        const loadConfigs = async () => {
            setLoading(true)
            const entries = await Promise.all(
                providerOptions(providerList).map(async ({ value: provider }) => {
                    try {
                        const config = await getProviderConfig(provider)
                        return [provider, {
                            // 金鑰只有一個欄位（#19）：舊版存了多把時只顯示第一把，後端也只用第一把
                            apiKey: config?.apiKeys?.[0] ?? "",
                            prompt: config?.prompt || "",
                            isDirty: false
                        }]
                    } catch (err) {
                        console.error(`Failed to load config for ${provider}:`, err)
                        return [provider, {
                            apiKey: "",
                            prompt: "",
                            isDirty: false
                        }]
                    }
                })
            )
            setProviderForms(Object.fromEntries(entries))
            setLoading(false)
        }
        loadConfigs()
    }, [providerList, getProviderConfig])

    const updateForm = (provider, field, value) => {
        setProviderForms(prev => ({
            ...prev,
            [provider]: {
                ...prev[provider],
                [field]: value,
                isDirty: true
            }
        }))
    }

    const handleSave = async (provider) => {
        const form = providerForms[provider]

        const saved = await saveProviderConfig(provider, {
            apiKey: form.apiKey,
            prompt: form.prompt
        })

        if (saved) {
            // 表單改顯示後端回傳的遮罩值，剛輸入的明文金鑰不留在畫面狀態裡
            setProviderForms(prev => ({
                ...prev,
                [provider]: { ...form, isDirty: false, apiKey: saved.apiKeys?.[0] ?? "" }
            }))
        }
    }

    if (loading && !providerListFailed) {
        return (
            <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100%', minHeight: 400 }}>
                <Spin size="large" />
            </div>
        )
    }

    return (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 24, padding: 24 }}>
            {providerListFailed && (
                <Alert
                    type="error"
                    showIcon
                    message={PROVIDER_LIST_FAILED}
                    action={<Button size="small" onClick={reloadProviderList}>重試</Button>}
                />
            )}
            <Row gutter={[24, 24]}>
                {!providerListFailed && providerOptions(providerList).map(({ value: provider, label }) => (
                    <Col xs={24} lg={12} key={provider}>
                        <Card
                            title={
                                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                                        <Key size={16} color="#2dd4a8" />
                                        <span style={{ color: '#e8e8e8' }}>{label}</span>
                                    </div>
                                    {providerForms[provider].isDirty && (
                                        <Text style={{ fontSize: 12, color: '#d4a72d' }}>Unsaved changes</Text>
                                    )}
                                </div>
                            }
                            style={{
                                border: providerForms[provider].isDirty ? '1px solid rgba(212, 167, 45, 0.4)' : '1px solid #3a3a5c',
                                transition: 'border-color 0.3s'
                            }}
                        >
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                                {/* 音檔會送出本機的供應商（Gemini）先說會送到哪裡、對方怎麼用（#231 Q6） */}
                                <UploadNotice notice={uploadNotice(providerList, provider)} />
                                {/* 只有要使用者金鑰的供應商才有金鑰欄位（照供應商清單，本機不用）。
                                    只有一個欄位（#19）：清空後儲存就是刪掉金鑰 */}
                                {requiresApiKey(providerList, provider) && <div>
                                    <Text style={{ color: '#e8e8e8', fontSize: 13, display: 'block', marginBottom: 6 }}>API Key</Text>
                                    <Input.Password
                                        value={providerForms[provider].apiKey}
                                        onChange={(e) => updateForm(provider, 'apiKey', e.target.value)}
                                        placeholder="API Key"
                                        style={{ fontFamily: 'monospace' }}
                                    />
                                </div>}

                                <PromptTemplateField
                                    value={providerForms[provider].prompt}
                                    onChange={(value) => updateForm(provider, 'prompt', value)}
                                    disabledReason={providerPromptDisabledReason(providerList, provider)}
                                />

                                <Divider style={{ borderColor: '#3a3a5c', margin: '4px 0' }} />

                                <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                                    {/* 設定頁沒有模型選單（#19），測這個供應商的預設模型；本機查的是它的權重。
                                        要測別的模型，在轉錄頁選好再按「測試 API」 */}
                                    <Button onClick={() => handleTestProvider(provider, null)}>
                                        Test Connection
                                    </Button>
                                    <Button
                                        type={providerForms[provider].isDirty ? "primary" : "default"}
                                        icon={<Save size={16} />}
                                        onClick={() => handleSave(provider)}
                                        disabled={!providerForms[provider].isDirty}
                                    >
                                        Save
                                    </Button>
                                </div>
                            </div>
                        </Card>
                    </Col>
                ))}

                <LocalModelsCard />
                <LocalDataCard />
                <AboutCard />
            </Row>
        </div>
    )
}

/** 新版本的下載頁。app 不會自己檢查更新（#85），使用者點了才開。 */
const RELEASES_URL = "https://github.com/Wade0325/AI_translate/releases"

/**
 * 回報問題的入口：GitHub 的 Issue 範本選單（.github/ISSUE_TEMPLATE，#24）。app 不自動回報錯誤，
 * 回饋只走 Issues（ADR-0005）；Issues 是公開的，所以連結旁邊提醒不要附上哪些東西。
 */
const ISSUES_URL = "https://github.com/Wade0325/AI_translate/issues/new/choose"

/**
 * 版本號與新版本的下載頁連結（#85），以及回報問題的連結與「複製診斷資訊」（#24）。app 不會自己連到
 * GitHub 檢查更新：版本號問的是本機的後端，兩個連結都要使用者自己點。
 */
function AboutCard() {
    const [version, setVersion] = useState(null)
    const [failed, setFailed] = useState(false)

    useEffect(() => {
        api.version()
            .then((data) => setVersion(data.version))
            .catch(() => setFailed(true))
    }, [])

    return (
        <Col xs={24} lg={12}>
            <Card
                title={
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <Info size={16} color="#2dd4a8" />
                        <span style={{ color: '#e8e8e8' }}>About</span>
                    </div>
                }
                style={{ border: '1px solid #3a3a5c', height: '100%' }}
            >
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <Text style={{ color: '#e8e8e8', fontSize: 13 }}>
                        版本：<span style={{ fontFamily: 'monospace' }}>{failed ? '讀不到' : (version ?? '…')}</span>
                    </Text>
                    <Text style={{ color: '#8888a8', fontSize: 12 }}>
                        程式不會自己檢查或下載更新。新版本請到{' '}
                        <a href={RELEASES_URL} target="_blank" rel="noopener noreferrer">GitHub Releases</a>
                        {' '}下載，把舊版的 data 資料夾複製過去就能保留紀錄。想在新版發布時收到通知，可以在 GitHub 上對這個專案按 Watch，選 Custom 裡的 Releases。
                    </Text>
                    <Text style={{ color: '#8888a8', fontSize: 12 }}>
                        遇到問題或有建議，請到{' '}
                        <a href={ISSUES_URL} target="_blank" rel="noopener noreferrer">GitHub Issues</a>
                        {' '}選一個範本回報。Issues 是公開的，任何人都看得到：不要貼轉錄結果的內容，也不要附私人錄音或 API 金鑰。
                    </Text>
                    <DiagnosticsCopy />
                </div>
            </Card>
        </Col>
    )
}

/**
 * 免安裝模式（standalone）的本機模型權重管理卡片。
 * Docker 模式下 status.standalone 為 false，整張卡不渲染。
 */
function LocalModelsCard() {
    const [status, setStatus] = useState(null)
    const [starting, setStarting] = useState(false)
    const [startError, setStartError] = useState(null)

    const refresh = useCallback(async () => {
        try {
            setStatus(await api.localModels.status())
        } catch {
            /* 後端未支援此端點（舊版）時整卡隱藏 */
        }
    }, [])

    useEffect(() => { refresh() }, [refresh])

    // 下載進行中每 2 秒輪詢進度
    const downloading = status?.download?.state === 'downloading'
    useEffect(() => {
        if (!downloading) return
        const timer = setInterval(refresh, 2000)
        return () => clearInterval(timer)
    }, [downloading, refresh])

    if (!status?.standalone) return null

    const dl = status.download
    // 只列、只下載預設模型（MOSS）所需的權重：選用模型（MOSS + Qwen3-ASR、舊版 VibeVoice）不在
    // 選單上，權重也不在這裡下載（#20）
    const requiredWeights = status.models.filter(m => m.required)
    // 這台電腦的裝置與預設用哪一個（#402 Q16、#406、#407）：沒有可用的顯卡時預設是 CPU；顯卡和 CPU 都用不了時寫原因，
    // 也不必下載模型權重。用哪一個由使用者在轉錄頁選，這裡只列出來
    const devices = status.devices ?? []
    const defaultDevice = devices.find(d => d.id === status.default_device) ?? null
    const handleDownload = async () => {
        setStarting(true)
        setStartError(null)
        try {
            await api.localModels.download()
            await refresh()
        } catch (err) {
            setStartError(err.message)
        } finally {
            setStarting(false)
        }
    }

    return (
        <Col xs={24} lg={12}>
            <Card
                title={
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <Cpu size={16} color="#2dd4a8" />
                        <span style={{ color: '#e8e8e8' }}>Local Models (本機模型)</span>
                    </div>
                }
                style={{ border: '1px solid #3a3a5c', height: '100%' }}
            >
                <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    {/* 顯卡和 CPU 都用不了時照後端給的原因；顯卡記憶體低於最低需求只提示（#11） */}
                    <Text style={{ color: defaultDevice ? '#2dd4a8' : '#d46a2d', fontSize: 13 }}>
                        {defaultDevice
                            ? `預設裝置：${defaultDevice.label}`
                            : <TextWithLinks text={status.local_problem ?? '這台電腦現在不能用本機轉錄（Gemini 不受影響）'} />}
                    </Text>
                    {defaultDevice?.vram_notice && (
                        <Text style={{ color: '#d4a72d', fontSize: 12 }}>{defaultDevice.vram_notice}</Text>
                    )}
                    {devices.length > 0 && (
                        <div>
                            <Text style={{ color: '#8888a8', fontSize: 12 }}>這台電腦的裝置（轉錄時在{PAGES.transcribe.zhName}頁選）：</Text>
                            {/* 和轉錄頁的裝置選單同樣的文字與順序：能用的顯卡 → CPU → 停用的（寫原因） */}
                            <ul aria-label="這台電腦的裝置" style={{ margin: '4px 0 0', paddingLeft: 20 }}>
                                {devices.map(d => (
                                    <li key={d.id} style={{ color: d.available ? '#e8e8e8' : '#8888a8', fontSize: 12 }}>
                                        {deviceLabel(d)}
                                    </li>
                                ))}
                            </ul>
                        </div>
                    )}

                    {requiredWeights.map(m => (
                        <div key={m.repo_id}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <Text style={{ color: '#8888a8', fontSize: 12, fontFamily: 'monospace' }}>
                                    {m.repo_id}
                                </Text>
                                {m.downloaded
                                    ? <CheckCircle2 size={14} color="#2dd4a8" />
                                    : <Text style={{ color: '#d4a72d', fontSize: 12 }}>未下載</Text>}
                            </div>
                            {/* 授權照模型卡 license 欄位的原文，連到釘住版本的模型卡 */}
                            <Text style={{ color: '#8888a8', fontSize: 12, display: 'block' }}>
                                授權：<span style={{ fontFamily: 'monospace' }}>{m.license}</span>
                                （<a href={m.model_card_url} target="_blank" rel="noopener noreferrer">Hugging Face 模型卡</a>）
                            </Text>
                        </div>
                    ))}

                    {downloading && <WeightsDownloadProgress download={dl} />}

                    {dl.state === 'failed' && (
                        <Alert
                            type="error"
                            showIcon
                            message="下載中斷"
                            description={`${dl.error || '未知錯誤'}。已下載完成的檔案會保留，重新下載只補沒下載完的檔案。`}
                        />
                    )}
                    {startError && (
                        <Alert type="error" showIcon message={startError} />
                    )}

                    {!status.all_downloaded && !downloading && (
                        <Button
                            type="primary"
                            icon={<Download size={16} />}
                            loading={starting}
                            onClick={() => handleDownload()}
                            disabled={!defaultDevice}
                        >
                            {dl.state === 'failed' ? '重試下載' : `下載模型權重 (~${status.required_size_gb} GB)`}
                        </Button>
                    )}

                    <Text style={{ color: '#8888a8', fontSize: 12 }}>
                        權重存放於 {status.hf_home}；首次使用 Local provider 前需完成下載。
                        本機轉錄要上面這三項（含分段轉錄時對齊說話者編號用的 CAM++）。
                        模型權重從 Hugging Face 下載，不隨本程式散布，使用時依各自模型卡上的授權。
                    </Text>
                </div>
            </Card>
        </Col>
    )
}

/** 權重下載中：正在下載哪一份，以及這次要下載的權重合計已經下載了多少位元組。 */
function WeightsDownloadProgress({ download }) {
    const { percent, text } = downloadProgress(download)
    return (
        <div>
            <Text style={{ color: '#e8e8e8', fontSize: 12, display: 'block', marginBottom: 4 }}>
                {download.current_repo
                    ? `下載中 (${download.repo_index}/${download.repo_count}): ${download.current_repo}`
                    : '準備下載…'}
            </Text>
            <Progress percent={percent} status="active" strokeColor="#2dd4a8" />
            <Text style={{ color: '#8888a8', fontSize: 12, display: 'block' }}>{text}</Text>
        </div>
    )
}

/**
 * 供應商的提示詞範本；這個供應商的模型都不支援提示詞時停用並顯示原因。範本整份取代系統內建的，
 * 打了字就看不到 placeholder，所以欄位下方的說明一直顯示（#196）。
 */
function PromptTemplateField({ value, onChange, disabledReason }) {
    return (
        <div>
            <Text style={{ color: '#e8e8e8', fontSize: 13, display: 'block', marginBottom: 6 }}>Prompt Template</Text>
            <TextArea
                value={value}
                onChange={(e) => onChange(e.target.value)}
                disabled={Boolean(disabledReason)}
                placeholder="Empty: the built-in template is used. Anything saved here replaces the whole prompt sent for every file, so keep the instructions that ask for LRC format and timestamps..."
                rows={4}
            />
            <Text style={{ display: 'block', color: '#8888a8', fontSize: 12, marginTop: 4 }}>
                The whole prompt sent for every file with this provider. Keep the instructions that ask for LRC format and timestamps, or transcription fails.
                Leave it empty to use the built-in template. To add a line such as speaker names or terms to keep as written, use the prompt on {PAGES.transcribe.name} instead.
            </Text>
            <ReasonText reason={disabledReason} style={{ display: 'block', fontSize: 12, marginTop: 4 }} />
        </div>
    )
}
