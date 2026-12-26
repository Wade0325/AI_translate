import { useParams, useSearchParams } from "react-router-dom"
import { TaskCorrection } from "@/components/correction/task-correction"
import { PAGES } from "@/constants/pages"
import { positionFromQuery } from "@/utils/correctionPosition"

export default function CorrectionPage() {
    const { taskUuid } = useParams()
    const [query] = useSearchParams()
    return <TaskCorrection taskUuid={taskUuid} back={PAGES.history} startAt={positionFromQuery(query)} />
}
