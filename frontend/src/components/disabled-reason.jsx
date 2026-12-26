import { Tooltip, Typography } from "antd"

const { Text } = Typography

export function ReasonText({ reason, style }) {
    if (!reason) return null
    return <Text style={{ fontSize: 10, color: "#d4a72d", ...style }}>{reason}</Text>
}

/** 停用的按鈕收不到滑鼠事件，外面包一層 span 才顯示得出原因。 */
export function ReasonTooltip({ title, children }) {
    return (
        <Tooltip title={title}>
            <span style={{ display: "inline-flex" }}>{children}</span>
        </Tooltip>
    )
}
