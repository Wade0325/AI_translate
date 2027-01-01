// @ts-nocheck
import { useState, useEffect } from "react"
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
import { useWeightsDownload } from "../hooks/useWeightsDownload"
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
                                <UploadNotice notice={uploadNotice(providerList, provider)} />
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

const RELEASES_URL = "https://github.com/Wade0325/AI_translate/releases"

const ISSUES_URL = "https://github.com/Wade0325/AI_translate/issues/new/choose"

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

function LocalModelsCard() {
    const { status, starting, startError, download } = useWeightsDownload()
    if (!status?.standalone) return null

    const dl = status.download
    const downloading = dl.state === 'downloading'
    const requiredWeights = status.models.filter(m => m.required)
    const devices = status.devices ?? []
    const defaultDevice = devices.find(d => d.id === status.default_device) ?? null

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
                            <Text style={{ color: '#8888a8', fontSize: 12 }}>這台電腦的裝置（轉錄時在「{PAGES.transcribe.name}」選）：</Text>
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
                            onClick={() => download()}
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
                Leave it empty to use the built-in template. To add a line such as speaker names or terms to keep as written, use the prompt on 「{PAGES.transcribe.name}」 instead.
            </Text>
            <ReasonText reason={disabledReason} style={{ display: 'block', fontSize: 12, marginTop: 4 }} />
        </div>
    )
}
