import { Typography } from "antd"

const { Text } = Typography

export function TopNotice({ text, children = null }) {
    return (
        <>
            {/* 頁面捲到下面時才出現：瀏覽器本來會多捲一段，讓內容留在原位（scroll anchoring），最上面的就被這一條蓋住 */}
            <style>{"html { overflow-anchor: none }"}</style>
            <div
                role="status"
                style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 12,
                    padding: "8px 24px",
                    borderBottom: "1px solid rgba(212, 167, 45, 0.2)",
                    background: "#25222e",
                }}
            >
                <Text style={{ fontSize: 13, color: "#e0b84a" }}>{text}</Text>
                {children}
            </div>
        </>
    )
}
