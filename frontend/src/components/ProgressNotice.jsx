import { Typography } from "antd"
import { CardNotice } from "@/components/CardNotice"

const { Text } = Typography

export function ProgressNotice({ text }) {
    if (!text) return null
    return (
        <CardNotice testId="progress-notice" style={{ overflowWrap: "anywhere" }}>
            <Text style={{ fontSize: 12, color: "#e0b84a" }}>{text}</Text>
        </CardNotice>
    )
}
