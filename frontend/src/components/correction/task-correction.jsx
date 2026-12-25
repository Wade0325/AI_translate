import { useEffect, useImperativeHandle, useRef, useState } from "react"
import { Link } from "react-router-dom"
import { Result, Spin } from "antd"
import { api } from "@/services/api"
import { unavailableMessage } from "@/utils/correction"
import { CorrectionView } from "./correction-view"

/**
 * 外面用 ref 問的（#425）。隨時可以問，答的是問的當下；沒有放校正頁時 ref.current 是 null。
 *
 * - position()：停在哪裡。離開前問、記下來，之後當成 startAt 原樣給回去，就回到離開時的地方，裡面每一項的意思外面不必
 *   管。要等字存完才離開的話，先問好再等，因為等的時候播放還在往下走。片段還沒讀到、開不起來時，回的是給它的 startAt。
 * - unsaved()：還沒存好的字，包括一個片段的文字與說話者、說話者名稱；都存好了是 null。其他動作（全部取代、說話者全部換成
 *   另一位、復原、確認狀態等）不算在內，沒做成時會跳訊息，離開了也看得到。同時有好幾種時回最要緊的：
 *   1. 'failed'：沒存進去。現在離開，那些字就不見了，先問使用者。
 *   2. 'typing'：打了還沒送出，也一樣。文字框打開了但沒有改的不算。
 *   3. 'saving'：正在存，通常一下子就好。**等它存完再離開**，也就是再問一次，直到不是 'saving'：先離開的話，那一次如果
 *      沒有存成功，沒有人會知道，字就不見了。
 *
 * @typedef {{
 *   position: () => import("@/utils/correctionPosition").CorrectionPosition | null,
 *   unsaved: () => import("@/utils/segmentCorrections").Unsaved | null,
 * }} CorrectionHandle
 */

/**
 * 一個任務的校正：讀它的片段，打開校正的內容（CorrectionView）；不能校正的任務（不存在、還沒完成、沒有片段、轉錄並翻譯
 * 的任務）寫一句說明，不出錯。校正頁（pages/CorrectionPage.jsx）放的就是它，別的頁面也可以直接放：
 *
 * - back：返回的連結連到哪、寫什麼；開不起來時的「回到 …」也用它。null 是不顯示。
 * - startAt：從哪裡開始，不會自己開始播。沒有給，或這個任務沒有那個片段時，從第一個片段、錄音的開頭開始。**只在打開時看
 *   一次**，之後換了也不動，校正頁的網址也是；要換到別的位置，換 key 重新打開。
 * - ref：見 CorrectionHandle。
 * - 外面要放在直向的 flex 容器裡，而且有固定的高度：片段列表填滿剩下的高度、自己捲動，只畫看得到的那幾列。
 *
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
        // 片段還沒讀到、開不起來時，停的地方就是給它的地方，也沒有字要存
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

    // 換到另一個任務時，上一個任務的內容不留在畫面上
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
                extra={back && <Link to={back.path}>回到 {back.name}</Link>}
            />
        )
    }
    return <CorrectionView key={taskUuid} ref={view} transcript={state.transcript} back={back} startAt={startAt} />
}
