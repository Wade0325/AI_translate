// @ts-nocheck
import { useEffect, useState, useRef } from "react"
import { Card, Typography, Button, Input, Modal, Pagination, Space, Dropdown, Popconfirm, message } from "antd"
import { ReasonText, ReasonTooltip } from "@/components/disabled-reason"
import { UploadNotice } from "@/components/UploadNotice"
import { LocalReadinessNotice } from "@/components/transcribe/local-readiness-notice"
import { CpuNotice } from "@/components/transcribe/cpu-notice"
import { UploadZone } from "@/components/transcribe/upload-zone"
import { GlobalDefaults } from "@/components/transcribe/global-defaults"
import { FileConfigCard } from "@/components/transcribe/file-config-card"
import { CostEstimator } from "@/components/transcribe/cost-estimator"
import VadTestModal from "@/components/transcribe/VadTestModal"
import { useTranscription } from "@/context/TranscriptionContext"
import { useModelManager } from "@/components/ModelManager"
import { PROVIDER_LIST_FAILED } from "@/hooks/useProviderList"
import { alternativeProvider, modelOptions, processingModeNote, providerOptions, providerPromptDisabledReason, requiresApiKey, uploadNotice } from "@/utils/providerList"
import { readinessView } from "@/utils/localReadiness"
import { deviceOptions } from "@/utils/localDevices"
import { filePrompt, followsGlobalPrompt, globalSettingsPatch, promptToSend } from "@/utils/transcribeRequest"
import { api } from "@/services/api"
import { DownloadOutlined } from "@ant-design/icons"
import { downloadFormatsLong } from "@/constants/downloadFormats"
import { randomId } from "@/utils/id"

const { Text } = Typography
const { TextArea } = Input

const PAGE_SIZE = 5

const selectStyle = {
    background: "#2a2a48",
    border: "1px solid #3a3a5c",
    borderRadius: 6,
    color: "#e8e8e8",
    padding: "4px 8px",
    fontSize: 12,
}

// 原生的選單照最長的選項撐寬：裝置選單停用的那幾列接著寫原因（例如 Intel 顯卡，#407），比顯卡的名稱長很多。所以寬度跟著
// 選著的那一項（field-sizing: content，#402）：沒有顯卡的筆電選著 CPU 時選單很窄，1280 寬時同一列放得下其他選單與按鈕；
// 打開時每一列照樣寫全。不支援的瀏覽器照最長的選項撐寬，最寬 360 px。視窗窄時跟著所在那一欄縮窄，不超出卡片（那一欄的
// minWidth）
const deviceSelectStyle = { ...selectStyle, maxWidth: 360, textOverflow: "ellipsis", fieldSizing: "content" }

export default function TranscribePage() {
    const {
        fileList,
        setFileList,
        sourceLang,
        setSourceLang,
        providerList,
        providerListFailed,
        reloadProviderList,
        provider,
        selectProvider,
        model,
        setModel,
        localReadiness,
        checkLocalReadiness,
        device,
        chooseDevice,
        supports,
        estimatesCost,
        disabledReasons,
        userTextNote,
        isProcessing,
        processingMode,
        setProcessingMode,
        speakerCount,
        setSpeakerCount,
        globalPrompt,
        setGlobalPrompt,
        handleStartTranscription,
        downloadFile,
        downloadAllFiles,
        clearAllFiles,
        handleReprocess,
        cancelTranscription,
        isPreviewModalVisible,
        previewContent,
        previewTitle,
        handleOpenPreview,
        handleClosePreview,
    } = useTranscription()

    const { handleEditProvider, handleEditProviderParams, handleTestProvider } = useModelManager()
    const modeNote = processingModeNote(supports)
    // 選本機時先問這台電腦能不能轉錄：不能就寫出原因、停用 Start，由使用者自己改用 Gemini（#11）。
    // 能轉錄時列出裝置選單（#406），顯卡記憶體的提示跟著所選的那張顯卡
    const readiness = readinessView(localReadiness, device)
    const devices = deviceOptions(localReadiness)
    // 每次進到轉錄頁、換模型時重問：在設定頁下載完模型權重，回來就看得到（答案留在 context，重問的期間照舊顯示）。
    // 開發模式的 StrictMode 把掛載時的 effect 跑兩次，同一次進頁只問一次
    const checkedWith = useRef(null)
    useEffect(() => {
        if (checkedWith.current === checkLocalReadiness) return
        checkedWith.current = checkLocalReadiness
        checkLocalReadiness()
    }, [checkLocalReadiness])

    const [currentPage, setCurrentPage] = useState(1)
    const [isTextModalVisible, setIsTextModalVisible] = useState(false)
    const [textModalContent, setTextModalContent] = useState("")
    const [textModalFileUid, setTextModalFileUid] = useState(null)
    const [vadTestingUid, setVadTestingUid] = useState(null)
    const [vadModalOpen, setVadModalOpen] = useState(false)
    const [vadResult, setVadResult] = useState(null)
    // 去靜音與切點預覽是開發者工具（#13 Q6）：後端設定 DEV_TOOLS 開了才顯示；問不到時當成沒開
    const [vadPreviewEnabled, setVadPreviewEnabled] = useState(false)
    const fileInputRef = useRef(null)

    useEffect(() => {
        api.vad.enabled()
            .then(({ enabled }) => setVadPreviewEnabled(enabled === true))
            .catch((err) => console.error("查詢開發者工具是否開啟失敗:", err))
    }, [])

    // 「編輯參數」改的是供應商的提示詞範本，和設定頁同一條規則：供應商的模型都不吃提示詞才停用
    const promptTemplateDisabledReason = providerPromptDisabledReason(providerList, provider)

    const [globalConfig, setGlobalConfig] = useState({
        language: sourceLang,
        speakerCount,
        prompt: globalPrompt,
    })

    const handleGlobalConfigChange = (newConfig) => {
        setGlobalConfig(newConfig)
        if (newConfig.language !== sourceLang) setSourceLang(newConfig.language)
        if (newConfig.speakerCount !== speakerCount) setSpeakerCount(newConfig.speakerCount)
        if (newConfig.prompt !== globalPrompt) setGlobalPrompt(newConfig.prompt)
    }

    const handleFilesAdded = (files) => {
        const newFiles = files.map((file) => ({
            uid: randomId("file"),
            name: file.name,
            size: file.size,
            originFileObj: file,
            status: "waiting",
            percent: 0,
            statusText: "等待處理",
        }))
        setFileList((prev) => [...prev, ...newFiles])
    }

    const handleAttachText = (fileUid) => {
        const file = fileList.find((f) => f.uid === fileUid)
        setTextModalFileUid(fileUid)
        setTextModalContent(file?.userSuppliedText || "")
        setIsTextModalVisible(true)
    }

    const handleSaveText = () => {
        setFileList((prev) =>
            prev.map((f) =>
                f.uid === textModalFileUid ? { ...f, userSuppliedText: textModalContent } : f
            )
        )
        setIsTextModalVisible(false)
        message.success("已附加使用者文稿")
    }

    const handleAttachTextFromFile = (fileUid) => {
        setTextModalFileUid(fileUid)
        fileInputRef.current?.click()
    }

    const handleTextFileChange = async (e) => {
        const file = e.target.files?.[0]
        if (!file) return
        try {
            const text = await file.text()
            setFileList((prev) =>
                prev.map((f) =>
                    f.uid === textModalFileUid ? { ...f, userSuppliedText: text } : f
                )
            )
            message.success(`已從 "${file.name}" 載入文本`)
        } catch {
            message.error("讀取文本檔案失敗")
        }
        e.target.value = ""
    }

    const handleRemoveFile = (fileUid) => {
        setFileList((prev) => prev.filter((f) => f.uid !== fileUid))
    }

    const handleFileConfigUpdate = (fileId, updates) => {
        setFileList((prev) =>
            prev.map((f) => (f.uid === fileId ? { ...f, ...updates } : f))
        )
    }

    const handleApplyAll = () => {
        setFileList((prev) => prev.map((f) => ({ ...f, ...globalSettingsPatch(globalConfig) })))
    }

    const handleVadTest = async (fileUid) => {
        const file = fileList.find((f) => f.uid === fileUid)
        if (!file?.originFileObj) {
            message.error("預覽只支援這台電腦上的音檔")
            return
        }
        if (isProcessing || vadTestingUid) return

        setVadTestingUid(fileUid)
        setFileList((prev) =>
            prev.map((f) =>
                f.uid === fileUid
                    ? { ...f, status: "processing", statusText: "預覽去靜音與切點中...", percent: 0 }
                    : f
            )
        )

        try {
            const formData = new FormData()
            formData.append("file", file.originFileObj)
            const { filename } = await api.upload(formData)
            const result = await api.vad.test({
                filename,
                originalFilename: file.name,
            })
            setVadResult(result)
            setVadModalOpen(true)
            if (result.success) {
                message.success("預覽完成，請查看結果與保存路徑")
            } else {
                message.warning(result.error || "預覽有部分步驟失敗")
            }
        } catch (err) {
            message.error(`預覽失敗: ${err.message}`)
        } finally {
            setVadTestingUid(null)
            setFileList((prev) =>
                prev.map((f) =>
                    f.uid === fileUid
                        ? { ...f, status: "waiting", statusText: "等待處理", percent: 0 }
                        : f
                )
            )
        }
    }

    const paginatedFiles = fileList.slice(
        (currentPage - 1) * PAGE_SIZE,
        currentPage * PAGE_SIZE
    )

    const totalSizeMB = fileList.reduce((sum, f) => sum + (f.size || 0), 0) / (1024 * 1024)

    const completedFiles = fileList.filter((f) => f.status === "completed")
    const totalTokens = completedFiles.reduce((sum, f) => sum + (f.tokens_used || 0), 0)
    const totalCost = completedFiles.reduce((sum, f) => sum + (f.cost || 0), 0)

    return (
        <div style={{ display: "flex", flexDirection: "column", gap: 16, padding: 24 }}>
            <Card
                size="small"
                style={{ border: "1px solid #3a3a5c" }}
                styles={{ body: { padding: "12px 16px" } }}
            >
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 16 }}>
                    {/* 先選供應商，模型選單只列這個供應商的模型 */}
                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <Text style={{ fontSize: 11, color: "#8888a8" }}>供應商</Text>
                        <select
                            aria-label="供應商"
                            value={provider ?? ""}
                            onChange={(e) => selectProvider(e.target.value)}
                            disabled={!provider}
                            style={selectStyle}
                        >
                            {!provider && (
                                <option value="">{providerListFailed ? "讀取失敗" : "載入中…"}</option>
                            )}
                            {providerOptions(providerList).map((option) => (
                                <option key={option.value} value={option.value}>
                                    {option.label}
                                </option>
                            ))}
                        </select>
                    </div>
                    <div style={{ height: 32, width: 1, background: "#3a3a5c" }} />
                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <Text style={{ fontSize: 11, color: "#8888a8" }}>模型</Text>
                        <select
                            aria-label="模型"
                            value={model ?? ""}
                            onChange={(e) => setModel(e.target.value)}
                            disabled={!provider}
                            style={selectStyle}
                        >
                            {modelOptions(providerList, provider).map((option) => (
                                <option key={option.value} value={option.value}>
                                    {option.label}
                                </option>
                            ))}
                        </select>
                        {providerListFailed && (
                            <Space size={6}>
                                <ReasonText reason={PROVIDER_LIST_FAILED} />
                                <Button size="small" type="link" onClick={reloadProviderList} style={{ padding: 0, fontSize: 11 }}>
                                    重試
                                </Button>
                            </Space>
                        )}
                    </div>
                    {/* 本機的裝置（#406）：這台電腦的顯卡與 CPU，用不了的停用並寫原因；Docker 模式不列（#402 Q14） */}
                    {devices.length > 0 && (
                        <>
                            <div style={{ height: 32, width: 1, background: "#3a3a5c" }} />
                            {/* minWidth 0：視窗窄時這一欄可以比選單本來的寬度窄，選單跟著這一欄縮窄，不超出卡片 */}
                            <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
                                <Text style={{ fontSize: 11, color: "#8888a8" }}>裝置</Text>
                                <select
                                    aria-label="裝置"
                                    value={device ?? ""}
                                    onChange={(e) => chooseDevice(e.target.value)}
                                    style={deviceSelectStyle}
                                >
                                    {device === null && <option value="">沒有能用的裝置</option>}
                                    {devices.map((option) => (
                                        <option key={option.value} value={option.value} disabled={option.disabled}>
                                            {option.label}
                                        </option>
                                    ))}
                                </select>
                            </div>
                        </>
                    )}
                    <div style={{ height: 32, width: 1, background: "#3a3a5c" }} />
                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                        <Text style={{ fontSize: 11, color: "#8888a8" }}>處理模式</Text>
                        <select
                            aria-label="處理模式"
                            value={processingMode}
                            onChange={(e) => setProcessingMode(e.target.value)}
                            style={{
                                ...selectStyle,
                                color: processingMode === "standard" ? "#e8e8e8" : "#2dd4a8",
                            }}
                        >
                            <option value="standard">標準（即時）</option>
                            <option value="flex" disabled={!supports.flex}>
                                Flex（50% 費用．分鐘級延遲）
                            </option>
                            <option value="batch" disabled={!supports.batch}>
                                批次（50% 費用．非同步）
                            </option>
                        </select>
                        {modeNote ? (
                            <ReasonText reason={modeNote} />
                        ) : (
                            <Text style={{ fontSize: 10, color: "#8888a8" }}>
                                {processingMode === "flex"
                                    ? "失敗時自動降級為標準層級"
                                    : processingMode === "batch"
                                        ? "提交後可離線等待結果"
                                        : "標準同步推論"}
                            </Text>
                        )}
                    </div>
                    <div style={{ flex: 1 }} />
                    <Space size={6}>
                        {/* 和設定頁的金鑰欄位一樣，只有要金鑰的供應商才有（照供應商清單，本機不用） */}
                        {requiresApiKey(providerList, provider) && (
                            <Button size="small" onClick={() => handleEditProvider(provider)}>
                                編輯 API
                            </Button>
                        )}
                        <ReasonTooltip title={promptTemplateDisabledReason}>
                            <Button
                                size="small"
                                disabled={!provider || Boolean(promptTemplateDisabledReason)}
                                onClick={() => handleEditProviderParams(provider)}
                            >
                                編輯參數
                            </Button>
                        </ReasonTooltip>
                        {/* 測模型選單上選的模型：本機要查的是這個模型的權重與選的裝置 */}
                        <Button size="small" disabled={!provider} onClick={() => handleTestProvider(provider, model, device)}>
                            測試 API
                        </Button>
                    </Space>
                </div>
                {(readiness.blockedReason || readiness.warning) && (
                    <div style={{ marginTop: 8 }}>
                        <LocalReadinessNotice
                            view={readiness}
                            alternative={alternativeProvider(providerList)}
                            onSwitch={selectProvider}
                        />
                    </div>
                )}
                {/* 選 CPU 時說明比顯卡慢很多，正在用電池時建議接上電源（#410） */}
                <CpuNotice readiness={localReadiness} device={device} />
                {/* 選了會把音檔送出本機的供應商（Gemini）時，送出前就看得到（#231 Q6） */}
                {uploadNotice(providerList, provider) && (
                    <div style={{ marginTop: 8 }}>
                        <UploadNotice notice={uploadNotice(providerList, provider)} />
                    </div>
                )}
            </Card>

            <GlobalDefaults
                config={globalConfig}
                onChange={handleGlobalConfigChange}
                onApplyAll={handleApplyAll}
                fileCount={fileList.length}
                promptDisabledReason={disabledReasons.prompt}
            />

            <UploadZone hasFiles={fileList.length > 0} onFilesAdded={handleFilesAdded} />

            {fileList.length > 0 && (
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <Text style={{ fontSize: 13, color: "#8888a8" }}>
                        {fileList.length} 個檔案
                        {completedFiles.length > 0 && (
                            <span style={{ color: "#2dd4a8", marginLeft: 8 }}>
                                ✓ {completedFiles.length} 完成 · {totalTokens.toLocaleString()} tokens · ${totalCost.toFixed(4)}
                            </span>
                        )}
                    </Text>
                    <Space size={6}>
                        {completedFiles.length > 0 && (
                            <Dropdown
                                menu={{
                                    items: downloadFormatsLong,
                                    onClick: ({ key }) => downloadAllFiles(key),
                                }}
                            >
                                <Button size="small" icon={<DownloadOutlined />}>
                                    下載全部
                                </Button>
                            </Dropdown>
                        )}
                        <Popconfirm
                            title="確定清除所有檔案？"
                            onConfirm={clearAllFiles}
                            okText="確定"
                            cancelText="取消"
                        >
                            <Button size="small" danger>
                                清除全部
                            </Button>
                        </Popconfirm>
                    </Space>
                </div>
            )}

            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {paginatedFiles.map((file) => (
                    <FileConfigCard
                        key={file.uid}
                        config={{
                            id: file.uid,
                            // 按「下載」時照它向下載端點拿轉錄結果（utils/transcriptDownload.js）；批次模式完成的檔案可能沒有
                            task_uuid: file.task_uuid,
                            name: file.name,
                            size: file.size ? `${(file.size / (1024 * 1024)).toFixed(1)} MB` : "",
                            language: file.language || globalConfig.language,
                            speakerCount: file.speakerCount ?? globalConfig.speakerCount,
                            // 這個檔案自己的提示詞（每檔設定裡編輯的就是它）；清空就回到跟著全域
                            prompt: file.prompt ?? "",
                            followsGlobalPrompt: followsGlobalPrompt(file),
                            // 這個檔案用的提示詞：自己的，沒有就是全域的
                            filePrompt: filePrompt(file, globalConfig.prompt),
                            // 檔案卡顯示的補充說明：還沒送出的照送出時的規則算，已送出的顯示當初送出的；
                            // 提示詞範本每次都送，不顯示在卡片上（utils/transcribeRequest.js）
                            promptToSend: promptToSend(file, globalConfig.prompt, supports),
                            sentPrompt: file.sentPrompt ?? null,
                            hasOverride: file.hasOverride || false,
                            status: file.status,
                            statusText: file.statusText,
                            percent: file.percent,
                            tokens_used: file.tokens_used,
                            cost: file.cost,
                            result: file.result,
                            failure: file.failure,
                            // 可能掉尾的起點（utils/tailLoss.js）；沒有掉尾時是 null
                            tailLossFrom: file.tailLossFrom ?? null,
                            // 送出之後連線斷了時的狀況（utils/connectionLoss.js），接回之後清掉
                            connection: file.connection ?? null,
                            // 處理中的提示（utils/fileResult.js，例如可用的記憶體不夠時，#409）；沒有時是 null
                            progressNotice: file.progressNotice ?? null,
                            userSuppliedText: file.userSuppliedText,
                        }}
                        globalConfig={globalConfig}
                        onUpdate={handleFileConfigUpdate}
                        onRemove={handleRemoveFile}
                        onPreview={handleOpenPreview}
                        onDownload={downloadFile}
                        onReprocess={handleReprocess}
                        // 會送出使用者文稿時才有入口（#13 Q4）：所選的模型吃使用者文稿，而且不是批次（#66）
                        onAttachText={disabledReasons.userText ? undefined : handleAttachText}
                        onAttachTextFromFile={handleAttachTextFromFile}
                        onVadTest={vadPreviewEnabled && file.originFileObj ? handleVadTest : undefined}
                        onCancel={file.transcribeMode === 'single' ? cancelTranscription : undefined}
                        vadTesting={vadTestingUid === file.uid}
                        disabledReasons={disabledReasons}
                    />
                ))}
            </div>

            {fileList.length > PAGE_SIZE && (
                <div style={{ display: "flex", justifyContent: "center" }}>
                    <Pagination
                        current={currentPage}
                        total={fileList.length}
                        pageSize={PAGE_SIZE}
                        onChange={setCurrentPage}
                        size="small"
                        showSizeChanger={false}
                    />
                </div>
            )}

            {fileList.length > 0 && (
                <Card size="small" style={{ border: "1px solid #3a3a5c" }} styles={{ body: { padding: "12px 16px" } }}>
                    <CostEstimator
                        fileCount={fileList.filter((f) => ["waiting", "error", "cancelled"].includes(f.status)).length}
                        totalSizeMB={totalSizeMB}
                        model={model}
                        estimatesCost={estimatesCost}
                        isSubmitting={isProcessing}
                        blockedReason={readiness.blockedReason}
                        onSubmit={handleStartTranscription}
                    />
                </Card>
            )}

            <Modal
                title={previewTitle}
                open={isPreviewModalVisible}
                onCancel={handleClosePreview}
                footer={null}
                width={700}
                destroyOnHidden
            >
                <pre style={{
                    maxHeight: 500,
                    overflow: "auto",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-all",
                    fontSize: 13,
                    lineHeight: 1.6,
                    padding: 16,
                    background: "rgba(42, 42, 72, 0.3)",
                    borderRadius: 8,
                }}>
                    {previewContent}
                </pre>
            </Modal>

            <Modal
                title="附加使用者文稿"
                open={isTextModalVisible}
                onOk={handleSaveText}
                onCancel={() => setIsTextModalVisible(false)}
                okText="保存"
                cancelText="取消"
                destroyOnHidden
            >
                <Text type="secondary" style={{ display: "block", fontSize: 12, marginBottom: 8 }}>
                    {userTextNote}
                </Text>
                <TextArea
                    rows={8}
                    value={textModalContent}
                    onChange={(e) => setTextModalContent(e.target.value)}
                    placeholder="貼上完整的文字稿，模型只替它補上時間戳..."
                />
            </Modal>

            <VadTestModal
                open={vadModalOpen}
                result={vadResult}
                removesSilence={supports.removeSilence}
                onClose={() => setVadModalOpen(false)}
            />

            <input
                ref={fileInputRef}
                type="file"
                accept=".txt,.srt,.vtt,.lrc"
                style={{ display: "none" }}
                onChange={handleTextFileChange}
            />
        </div>
    )
}
