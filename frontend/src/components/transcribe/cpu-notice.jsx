import { Space, Typography } from "antd"
import { useOnBattery } from "@/hooks/useOnBattery"
import { cpuNotice, usesCpu } from "@/utils/localDevices"

const { Text } = Typography

/**
 * 轉錄頁選 CPU 時的說明（#410、#402 Q11）：比顯卡慢很多、大約要多久；正在用電池時加一句建議接上電源，接上之後自己消失。
 * 選顯卡、沒有裝置選單時不顯示，也不問電源狀態。readiness 是就緒檢查的回應（context 的 localReadiness），device 是選單上
 * 實際用的裝置。
 *
 * 不放「改用 Gemini」：本機能用時不引導使用者上傳（隱私優先，#11 Q1），供應商選單照樣可以換。
 */
export function CpuNotice({ readiness, device }) {
    const onBattery = useOnBattery(usesCpu(readiness, device))
    const sentences = cpuNotice(readiness, device, onBattery)
    if (!sentences) return null
    return (
        <div style={{ marginTop: 8 }}>
            <Space direction="vertical" size={4}>
                {sentences.map((sentence) => (
                    <Text key={sentence} style={{ fontSize: 12, color: "#d4a72d" }}>{sentence}</Text>
                ))}
            </Space>
        </div>
    )
}
