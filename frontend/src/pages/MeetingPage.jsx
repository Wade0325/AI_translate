import { useState } from "react"
import { useParams } from "react-router-dom"
import { Button, Result, Spin, message } from "antd"
import { Minutes } from "@/components/meeting/minutes"
import { isMissing, isUnfinished, useMeeting } from "@/hooks/useMeeting"
import { describeFailure } from "@/utils/failure"

export default function MeetingPage() {
    const { meetingId } = useParams()
    return <MeetingView key={meetingId} meetingId={meetingId} />
}

function MeetingView({ meetingId }) {
    const { meeting, error, organize } = useMeeting(meetingId)
    if (error) {
        const text = isMissing(error) ? "找不到這場會議。" : "讀不到這場會議，請確認 Mimiji 還在執行，再重新整理一次。"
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

function MeetingStatus({ meeting, organize }) {
    const [sending, setSending] = useState(false)
    const [messageApi, messageHolder] = message.useMessage()
    const text = STATUS_TEXT[meeting.status]
    if (!text) return null
    const stopped = !isUnfinished(meeting)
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

function failureReason(code) {
    return code?.startsWith("LANGUAGE_MODEL_") ? describeFailure({ code }).reason : code
}
