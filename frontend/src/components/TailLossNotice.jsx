import { Tooltip, Typography } from "antd"
import { CardNotice } from "@/components/CardNotice"
import { describeTailLoss } from "@/utils/tailLoss"

const { Text } = Typography

export function TailLossNotice({ seconds, paddingLeft }) {
    const shown = describeTailLoss(seconds)
    if (!shown) return null
    return (
        <CardNotice
            testId="tail-loss-notice"
            paddingLeft={paddingLeft}
            style={{ display: "flex", flexDirection: "column", gap: 4 }}
        >
            <Text style={{ fontSize: 12, fontWeight: 500, color: "#e0b84a" }}>{shown.reason}</Text>
            <Text style={{ fontSize: 12, color: "#c8c8d8" }}>{shown.nextStep}</Text>
        </CardNotice>
    )
}

export function TailLossSummary({ seconds, style }) {
    const shown = describeTailLoss(seconds)
    if (!shown) return null
    return (
        <Tooltip title={shown.nextStep}>
            <Text ellipsis style={{ fontSize: 11, color: "#e0b84a", ...style }}>
                {shown.reason}
            </Text>
        </Tooltip>
    )
}
