import { Button, Typography } from "antd"
import { useVersionChanged } from "@/hooks/useVersionChanged"

const { Text } = Typography

/**
 * 伺服器換了版本，這一頁還是原本那一版的畫面時，頁首底下的一條提示（#379）。
 *
 * 不自己重新整理：頁面上可能有選好還沒開始的檔案、還沒存的字。升級與降版都會出現，所以不說是新版。切回分頁時頁面可能正捲在
 * 下面，所以停在視窗的最上面。
 */
export function VersionNotice() {
    if (!useVersionChanged()) return null
    return (
        <div
            role="status"
            style={{
                position: "sticky",
                top: 0,
                zIndex: 1,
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
    )
}
