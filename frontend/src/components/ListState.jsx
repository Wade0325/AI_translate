import { Button, Empty } from "antd"
import { useNavigate } from "react-router-dom"
import { PAGES } from "@/constants/pages"

export function EmptyList({ text }) {
    const navigate = useNavigate()
    return (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={<span style={{ color: "#8888a8" }}>{text}</span>}>
            <Button onClick={() => navigate(PAGES.transcribe.path)}>{PAGES.transcribe.name}</Button>
        </Empty>
    )
}

export function UnreadableList() {
    return <div style={{ padding: 24, color: "#e0b84a", textAlign: "center" }}>讀不到清單</div>
}
