import { useParams, useSearchParams } from "react-router-dom"
import { TaskCorrection } from "@/components/correction/task-correction"
import { PAGES } from "@/constants/pages"
import { positionFromQuery } from "@/utils/correctionPosition"

/**
 * 校正頁（#347）：網址帶任務 id，從 History 或 Result 頁的「校正」進來，重新整理或之後再回來都開得到。網址也可以帶位置
 * （utils/correction.js 的 correctionPath），從那個片段、那一秒開始（#425）。
 */
export default function CorrectionPage() {
    const { taskUuid } = useParams()
    const [query] = useSearchParams()
    return <TaskCorrection taskUuid={taskUuid} back={PAGES.history} startAt={positionFromQuery(query)} />
}
