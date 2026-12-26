import { Typography } from "antd"
import { CardNotice } from "@/components/CardNotice"
import { speakerCountMismatch } from "@/utils/speakerCount"

const { Text } = Typography

export function SpeakerCountNotice({ selected, actual, paddingLeft }) {
    const text = speakerCountMismatch(selected, actual)
    if (!text) return null
    return (
        <CardNotice testId="speaker-count-notice" paddingLeft={paddingLeft}>
            <Text style={{ fontSize: 12, color: "#e0b84a" }}>{text}</Text>
        </CardNotice>
    )
}
