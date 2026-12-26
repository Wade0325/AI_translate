import { Button, Typography } from "antd"
import { useVersionChanged } from "@/hooks/useVersionChanged"

const { Text } = Typography

export function VersionNotice() {
    if (!useVersionChanged()) return null
    return (
        <>
            {/* 頁面捲到下面時才出現：瀏覽器本來會多捲一段，讓內容留在原位（scroll anchoring），最上面的就被這一條蓋住 */}
            <style>{"html { overflow-anchor: none }"}</style>
            <div
                role="status"
                style={{
                    position: "sticky",
                    top: 0,
                    zIndex: 50, // 高過表格裡固定的欄，低過選單與對話框（antd：1000 起）
                    display: "flex",
                    alignItems: "center",
                    gap: 12,
                    padding: "8px 24px",
                    borderBottom: "1px solid rgba(212, 167, 45, 0.2)",
                    background: "#25222e",
                }}
            >
                <Text style={{ fontSize: 13, color: "#e0b84a" }}>版本已變更</Text>
                <Button size="small" onClick={() => window.location.reload()}>重新整理</Button>
            </div>
        </>
    )
}
