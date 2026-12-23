import { Typography } from "antd"
import { CardNotice } from "@/components/CardNotice"

const { Text } = Typography

/**
 * 處理中的提示（轉錄頁的檔案卡用）：伺服器在處理中的廣播另外帶的 progress_notice（utils/fileResult.js 記成
 * progressNotice），例如本機用 CPU、每段開始前可用的記憶體不夠時（#409、#402 Q20）。狀態標籤只顯示最新一則進度，
 * 提示寫在卡片下方才不會被蓋掉；任務照樣在跑，所以用提醒的顏色（CardNotice），不用失敗的紅色。卡片窄時換行。
 */
export function ProgressNotice({ text }) {
    if (!text) return null
    return (
        <CardNotice testId="progress-notice" style={{ overflowWrap: "anywhere" }}>
            <Text style={{ fontSize: 12, color: "#e0b84a" }}>{text}</Text>
        </CardNotice>
    )
}
