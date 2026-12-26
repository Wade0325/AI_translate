import { Space, Typography } from "antd"
import { useOnBattery } from "@/hooks/useOnBattery"
import { cpuNotice, usesCpu } from "@/utils/localDevices"

const { Text } = Typography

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
