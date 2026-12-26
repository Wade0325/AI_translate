import { useState } from "react"
import { useParams } from "react-router-dom"
import { Button, Result, Spin, message } from "antd"
import { Minutes } from "@/components/meeting/minutes"
import { useMeeting } from "@/hooks/useMeeting"
import { ApiError } from "@/services/api"
import { describeFailure } from "@/utils/failure"

/** 一場會議（#443）：標題、日期、長度、參加的人，和整理好的會議紀錄。先用網址打開，之後接到「會議」分頁（#454）。 */
export default function MeetingPage() {
    const { meetingId } = useParams()
    // 換到另一場時重新開始，上一場的內容不留在畫面上
    return <MeetingView key={meetingId} meetingId={meetingId} />
}

function MeetingView({ meetingId }) {
    const { meeting, error, organize } = useMeeting(meetingId)
    if (error) {
        const missing = error instanceof ApiError && (error.status === 404 || error.status === 422)
        const text = missing ? "找不到這場會議。" : "讀不到這場會議，請確認 Mimiji 還在執行，再重新整理一次。"
        return <Result status="info" title={<span style={{ fontSize: 16 }}>{text}</span>} />
    }
    if (!meeting) return <Spin style={{ marginTop: 64 }} />
    return (
        <article style={{ width: "100%", maxWidth: 860, margin: "0 auto", padding: "20px 24px 40px" }}>
            <h1 style={{ color: "#e8e8e8", fontSize: 22, lineHeight: 1.4, overflowWrap: "anywhere" }}>{meeting.title}</h1>
            <div style={{ color: "#a8a8c8" }}>{aboutMeeting(meeting)}</div>
            <MeetingStatus meeting={meeting} organize={organize} />
            {meeting.minutes && <Minutes minutes={meeting.minutes} files={meeting.files} />}
        </article>
    )
}

/** 日期、長度與參加的人，例如「2026 年 12 月 18 日・42 分鐘・王小明、S1」。 */
function aboutMeeting({ held_at, duration_seconds, participants }) {
    const held = new Date(held_at)
    return [
        `${held.getFullYear()} 年 ${held.getMonth() + 1} 月 ${held.getDate()} 日`,
        duration_seconds && `${Math.max(1, Math.round(duration_seconds / 60))} 分鐘`,
        participants.join("、"),
    ].filter(Boolean).join("・")
}

const STATUS_TEXT = {
    waiting: "等候整理",
    organizing: "整理中",
    failed: "整理失敗",
    language_model_not_open: "語言模型沒有開",
}

/** 還沒整理好時寫在等什麼；停下來的給「再試一次」。整理好的不寫。 */
function MeetingStatus({ meeting, organize }) {
    const [sending, setSending] = useState(false)
    const [messageApi, messageHolder] = message.useMessage()
    const text = STATUS_TEXT[meeting.status]
    if (!text) return null
    const stopped = meeting.status === "failed" || meeting.status === "language_model_not_open"
    const again = async () => {
        setSending(true)
        try {
            await organize()
        } catch {
            messageApi.error("沒有送出，請再試一次")
        } finally {
            setSending(false)
        }
    }
    return (
        <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 12, marginTop: 20 }}>
            {messageHolder}
            {!stopped && <Spin size="small" />}
            <span role="status">{text}</span>
            {meeting.status === "failed" && <span style={{ color: "#a8a8c8" }}>{failureReason(meeting.error_code)}</span>}
            {stopped && <Button size="small" loading={sending} onClick={again}>再試一次</Button>}
        </div>
    )
}

/** 為什麼失敗。只有語言模型的錯誤碼有會議用得上的說法，其他的說法講的是轉錄，只寫錯誤碼，回報問題時附得上。 */
function failureReason(code) {
    return code?.startsWith("LANGUAGE_MODEL_") ? describeFailure({ code }).reason : code
}
