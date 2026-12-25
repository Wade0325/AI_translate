// @ts-nocheck
import { Button, Tag, Dropdown, Typography } from "antd"
import { Link } from "react-router-dom"
import {
    FileAudio,
    ChevronDown,
    Download,
    Clock,
    Coins,
    Languages,
    Users,
    PencilLine,
} from "lucide-react"
import { downloadFormatsDetailed } from "@/constants/downloadFormats"
import { formatDuration } from "@/utils/formatters"
import { TailLossNotice } from "@/components/TailLossNotice"
import { SpeakerCountNotice } from "@/components/SpeakerCountNotice"
import { correctionPath } from "@/utils/correction"

const { Text } = Typography

// Result 頁只會收到 completed 檔案（ResultPage 已過濾）
const COMPLETED_STYLE = {
    bg: 'rgba(45, 212, 168, 0.1)',
    iconColor: '#2dd4a8',
    borderColor: 'rgba(45, 212, 168, 0.3)',
    text: '#2dd4a8',
}

/** 「校正」做成連結而不是按鈕：在同一個 app 裡換頁，這一頁存在瀏覽器記憶體裡的結果才不會不見；樣式和旁邊的 Download 一樣 */
const CORRECTION_LINK_STYLE = {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    height: 24,
    padding: '0 8px',
    border: '1px solid #3a3a5c',
    borderRadius: 6,
    color: '#e8e8e8',
    fontSize: 14,
}

export function ResultFileCard({ file, onDownload }) {
    const fData = file._raw || file
    const sc = COMPLETED_STYLE

    const downloadMenuItems = [
        { key: 'header', type: 'group', label: <Text style={{ color: '#8888a8', fontSize: 12 }}>Choose format</Text> },
        { type: 'divider' },
        ...downloadFormatsDetailed.map((fmt) => ({
            key: fmt.key,
            label: (
                <div>
                    <div style={{ fontSize: 13, fontWeight: 500 }}>{fmt.label}</div>
                    <div style={{ fontSize: 11, color: '#8888a8' }}>{fmt.desc}</div>
                </div>
            ),
        })),
    ]

    return (
        <div style={{ borderRadius: 8, border: '1px solid #3a3a5c', background: '#1e1e3a', overflow: 'hidden' }}>
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, padding: 12 }}>
                <div style={{
                    marginTop: 2,
                    width: 36,
                    height: 36,
                    flexShrink: 0,
                    borderRadius: 8,
                    background: sc.bg,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                }}>
                    <FileAudio size={16} color={sc.iconColor} />
                </div>

                <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {/* Row 1: filename + status */}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <Text ellipsis style={{ fontSize: 13, fontWeight: 600, color: '#e8e8e8' }}>{fData.name || file.name}</Text>
                        <Tag
                            bordered
                            style={{ fontSize: 10, padding: '0 6px', height: 16, lineHeight: '16px', borderColor: sc.borderColor, color: sc.text, background: 'transparent' }}
                        >
                            {fData.status || "completed"}
                        </Tag>
                    </div>

                    {/* Row 2: stats */}
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 16px' }}>
                        <StatChip icon={Languages} label={file.language || "Unknown"} />
                        {/* 這份輸出裡有幾位說話者（後端照說話者標記的規則算，整份當成同一位說話者時是 1）；
                            不知道或沒有任何一行時不顯示 */}
                        {fData.resultSpeakerCount > 0 && <StatChip icon={Users} label={`${fData.resultSpeakerCount} speaker(s)`} />}
                        <StatChip icon={Clock} label={formatDuration(file.audioDurationSec || 0)} />
                        {fData.cost !== undefined && <StatChip icon={Coins} label={`$${fData.cost.toFixed(4)}`} highlight />}
                    </div>

                    {/* Row 3: token breakdown */}
                    <div style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 16,
                        borderRadius: 6,
                        background: 'rgba(42, 42, 72, 0.4)',
                        padding: '6px 10px',
                        width: 'fit-content',
                    }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                            <span style={{ fontSize: 10, color: '#8888a8', textTransform: 'uppercase', letterSpacing: 0.5 }}>Total</span>
                            <span style={{ fontFamily: 'monospace', fontSize: 12, fontWeight: 500, color: '#e8e8e8' }}>
                                {fData.tokens_used?.toLocaleString() || file.totalTokens?.toLocaleString() || 0}
                            </span>
                        </div>
                        <div style={{ height: 12, width: 1, background: '#3a3a5c' }} />
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                            <span style={{ fontSize: 10, color: '#8888a8', textTransform: 'uppercase', letterSpacing: 0.5 }}>Model</span>
                            <span style={{ fontSize: 12, fontWeight: 500, color: '#e8e8e8' }}>{file.model}</span>
                        </div>
                    </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
                    {/* 校正頁（#347）：這裡的檔案都是這次開 app 之後從轉錄頁送出、完成了的任務。轉錄頁不送目標語言
                        （沒有轉錄並翻譯的任務），轉錄結果是空的任務算失敗不算完成，所以都有片段、都能校正，不必再問後端。
                        沒收到任務 id 的（批次送出時連線斷了）沒有入口，到 History 校正 */}
                    {fData.task_uuid && (
                        <Link to={correctionPath(fData.task_uuid)} style={CORRECTION_LINK_STYLE}>
                            <PencilLine size={14} /> 校正
                        </Link>
                    )}
                    <Dropdown
                        menu={{
                            items: downloadMenuItems,
                            // 拿不到內容時（原因見 utils/transcriptDownload.js）由 onDownload 提示，不存出空檔
                            onClick: ({ key }) => onDownload?.(fData, key)
                        }}
                        placement="bottomRight"
                    >
                        <Button size="small" icon={<Download size={14} />}>
                            Download <ChevronDown size={12} />
                        </Button>
                    </Dropdown>
                </div>
            </div>
            {/* 選了 2 到 8 人、結果的人數不同（#351 第 4 點）；文字和檔名對齊（左邊距 12 + 圖示 36 + 間距 12） */}
            <SpeakerCountNotice selected={fData.selectedSpeakerCount} actual={fData.resultSpeakerCount} paddingLeft={60} />
            {/* 轉錄結果可能少了一段（#257） */}
            <TailLossNotice seconds={fData.tailLossFrom} paddingLeft={60} />
        </div>
    )
}

function StatChip({
    icon: Icon,
    label,
    highlight,
}) {
    return (
        <span style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 4,
            fontSize: 12,
            color: highlight ? '#2dd4a8' : '#8888a8',
            fontWeight: highlight ? 500 : 400,
        }}>
            <Icon size={12} />
            {label}
        </span>
    )
}
