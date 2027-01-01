import { useEffect, useImperativeHandle, useRef, useState } from "react"
import { Link } from "react-router-dom"
import { Result, Spin } from "antd"
import { api } from "@/services/api"
import { unavailableMessage } from "@/utils/correction"
import { CorrectionView } from "./correction-view"

/**
 * 外面用 ref 問的（#425）。
 *
 * - position()：離開前問、記下來，之後當成 startAt 原樣給回去，就回到離開時的地方。
 * - unsaved()：還沒存好的字；都存好了是 null。其他動作（全部取代、說話者全部換成另一位、復原、確認狀態等）
 *   不算在內。
 *   'saving'：**等它存完再離開**，也就是再問一次，直到不是 'saving'：先離開的話，那一次如果沒有存成功，
 *   沒有人會知道，字就不見了。
 *
 * @typedef {{
 *   position: () => import("@/utils/correctionPosition").CorrectionPosition | null,
 *   unsaved: () => import("@/utils/segmentCorrections").Unsaved | null,
 * }} CorrectionHandle
 */

/**
 * @param {{
 *   ref?: import("react").Ref<CorrectionHandle>,
 *   taskUuid: string,
 *   back: import("./correction-view").Back,
 *   startAt?: import("@/utils/correctionPosition").CorrectionPosition | null,
 * }} props
 */
export function TaskCorrection({ ref, taskUuid, back, startAt = null }) {
    const [state, setState] = useState(
        /** @type {{ uuid: string | null, transcript: import("@/services/api").Transcript | null, error: unknown }} */ (
            { uuid: null, transcript: null, error: null }
        ))
    const view = useRef(/** @type {CorrectionHandle | null} */ (null))
    useImperativeHandle(ref, () => ({
        position: () => view.current?.position() ?? startAt,
        unsaved: () => view.current?.unsaved() ?? null,
    }), [startAt])

    useEffect(() => {
        let current = true
        api.transcripts.get(taskUuid)
            .then((transcript) => current && setState({ uuid: taskUuid, transcript, error: null }))
            .catch((error) => current && setState({ uuid: taskUuid, transcript: null, error }))
        return () => {
            current = false
        }
    }, [taskUuid])

    if (state.uuid !== taskUuid) {
        return <Spin style={{ marginTop: 64 }} />
    }
    if (state.error || !state.transcript.correctable) {
        return (
            <Result
                status="info"
                title={<span style={{ fontSize: 16 }}>{unavailableMessage({
                    error: state.error, reason: state.transcript?.uncorrectable_reason,
                })}</span>}
                extra={back && <Link to={back.path}>回到「{back.name}」</Link>}
            />
        )
    }
    return <CorrectionView key={taskUuid} ref={view} transcript={state.transcript} back={back} startAt={startAt} />
}
