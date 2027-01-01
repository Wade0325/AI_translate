import { Button } from "antd"
import { TopNotice } from "@/components/TopNotice"
import { useVersionChanged } from "@/hooks/useVersionChanged"

export function VersionNotice() {
    if (!useVersionChanged()) return null
    return (
        <TopNotice text="版本已變更">
            <Button size="small" onClick={() => window.location.reload()}>重新整理</Button>
        </TopNotice>
    )
}
