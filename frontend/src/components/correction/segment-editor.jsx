import { useLayoutEffect, useRef, useState } from "react"
import { editingKeyAction } from "@/utils/segmentCorrections"

function fitHeight(textarea) {
    textarea.style.height = "auto"
    textarea.style.height = `${textarea.scrollHeight}px`
}

/** @type {import("react").CSSProperties} */
const EDITOR_STYLE = {
    display: "block",
    width: "100%",
    margin: "-1px 0",
    padding: "0 6px",
    border: "1px solid #2dd4a8",
    borderRadius: 4,
    background: "#14142a",
    color: "#e8e8e8",
    font: "inherit",
    fontSize: 14,
    lineHeight: "24px",
    resize: "none",
    overflow: "hidden",
    outline: "none",
}

/**
 * @param {{
 *   initialText: string,
 *   selection: import("@/utils/segmentCorrections").TextSelection | null,
 *   onType: (draft: string) => void,
 *   onSave: (draft: string) => void,
 *   onCancel: () => void,
 *   onPlayback: (action: import("@/utils/segmentCorrections").PlaybackAction) => void,
 * }} props
 */
export function SegmentEditor({ initialText, selection, onType, onSave, onCancel, onPlayback }) {
    const [draft, setDraft] = useState(initialText)
    const [initialSelection] = useState(selection)
    const ref = useRef(/** @type {HTMLTextAreaElement | null} */ (null))
    const finished = useRef(false)

    useLayoutEffect(() => {
        const textarea = ref.current
        if (!textarea) return
        fitHeight(textarea)
        textarea.focus({ preventScroll: true })
        const length = textarea.value.length
        const start = Math.min(initialSelection?.start ?? length, length)
        const end = Math.min(initialSelection?.end ?? start, length)
        textarea.setSelectionRange(start, end)
    }, [initialSelection])

    const finish = (done) => {
        if (finished.current) return
        finished.current = true
        done()
    }

    const onKeyDown = (event) => {
        const action = editingKeyAction({
            key: event.key,
            shiftKey: event.shiftKey,
            ctrlKey: event.ctrlKey,
            altKey: event.altKey,
            metaKey: event.metaKey,
            isComposing: event.nativeEvent.isComposing,
            keyCode: event.keyCode,
        })
        if (!action) return
        event.preventDefault()
        if (action === "save") finish(() => onSave(draft))
        else if (action === "cancel") finish(onCancel)
        else onPlayback(action)
    }

    const onBlur = () => {
        // 切到別的視窗或分頁時文字框也會 blur，這時不存：回來時焦點回到文字框，照樣在改
        if (!document.hasFocus()) return
        finish(() => onSave(draft))
    }

    return (
        <textarea
            ref={ref}
            aria-label="片段的文字"
            className="correction-editor"
            rows={1}
            value={draft}
            spellCheck={false}
            onChange={(event) => {
                setDraft(event.target.value)
                onType(event.target.value)
                fitHeight(event.target)
            }}
            onKeyDown={onKeyDown}
            onBlur={onBlur}
            style={EDITOR_STYLE}
        />
    )
}
