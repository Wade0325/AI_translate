import { Typography } from "antd"

const { Text } = Typography

export function UploadNotice({ notice }) {
    if (!notice) return null
    return (
        <Text style={{ fontSize: 12, color: "#d4a72d" }}>
            {notice.text}{" "}
            <a href={notice.termsUrl} target="_blank" rel="noopener noreferrer">條款原文</a>
        </Text>
    )
}
