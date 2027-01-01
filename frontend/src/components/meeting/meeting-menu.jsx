import { useNavigate } from "react-router-dom"
import { Button, Dropdown, Modal, message } from "antd"
import { Ellipsis } from "lucide-react"
import { PAGES } from "@/constants/pages"
import { ApiError, api } from "@/services/api"
import { deletionNote } from "@/utils/deletion"

/**
 * @param {{ meeting: import("@/services/api").Meeting, deleteAudio: () => Promise<void>, releaseAudio: () => void }} props
 */
export function MeetingMenu({ meeting, deleteAudio, releaseAudio }) {
    const navigate = useNavigate()
    const [modal, modalHolder] = Modal.useModal()
    const [messageApi, messageHolder] = message.useMessage()
    const hasAudio = meeting.files.some((file) => file.audio_available)

    const leave = () => navigate(PAGES.history.path, { replace: true })
    const explain = (error) => {
        const refused = error instanceof ApiError && [404, 409].includes(error.status)
        messageApi.error(refused ? error.message : "沒有送出，請再試一次")
    }
    const ask = ({ send, ...texts }) => modal.confirm({
        icon: null,
        cancelText: "取消",
        focusable: { autoFocusButton: "cancel" },
        onOk: () => send().catch(explain),
        ...texts,
    })
    const askToDelete = (title, content, send) => ask({
        title,
        content,
        okText: "刪除",
        okButtonProps: { danger: true },
        send: () => {
            releaseAudio()
            return send()
        },
    })

    const actions = {
        unmark: async () => {
            const days = hasAudio ? (await api.localData.get()).retained_audio.retention_days : 0
            const minutes = meeting.minutes ? "會議紀錄會刪掉。" : ""
            const audio = days > 0 ? `，錄音再留 ${days} 天` : ""
            ask({
                title: "不再當成會議？",
                content: `${minutes}檔案和逐字稿都留著${audio}。`,
                okText: "確定",
                send: () => api.meetings.unmark(meeting.id).then(leave),
            })
        },
        deleteAudio: async () => askToDelete("只刪掉錄音？", "文字都留著，之後不能再播放。", deleteAudio),
        delete: async () => askToDelete(
            "刪除這場會議？",
            deletionNote(await api.meetings.deletion(meeting.id)),
            () => api.meetings.delete(meeting.id).then(leave),
        ),
    }

    /** @type {import("antd").MenuProps["items"]} */
    const items = [
        { key: "unmark", label: "不再當成會議" },
        { key: "deleteAudio", label: "只刪錄音", disabled: !hasAudio },
        { key: "delete", label: "刪除會議", danger: true },
    ]
    return (
        <>
            {modalHolder}
            {messageHolder}
            <Dropdown
                trigger={["click"]}
                placement="bottomRight"
                menu={{ items, onClick: ({ key }) => actions[key]().catch(explain) }}
            >
                <Button type="text" aria-label="更多" icon={<Ellipsis size={18} />} />
            </Dropdown>
        </>
    )
}
