import { useCallback, useEffect, useMemo, useRef } from "react"
import { defaultRangeExtractor, useVirtualizer } from "@tanstack/react-virtual"
import { isTypingTarget } from "@/utils/segmentCorrections"
import { SegmentRow } from "./segment-row"

const SCROLL_KEYS = new Set(["PageUp", "PageDown", "Home", "End"])

function fullyVisible(container, index) {
    const row = container.querySelector(`[data-index="${index}"]`)
    if (!row) return false
    const box = container.getBoundingClientRect()
    const rect = row.getBoundingClientRect()
    return rect.top >= box.top && rect.bottom <= box.bottom
}

/**
 * @typedef {{ index: number, align?: 'auto' | 'center' }} Reveal
 * @param {{
 *   segments: any[],
 *   visible: number[],
 *   currentIndex: number,
 *   reveal: Reveal | null,
 *   emptyText: string,
 *   activeSet: Set<number>,
 *   activeWords: Map<number, number>,
 *   followIndex: number,
 *   following: boolean,
 *   canPlay: boolean,
 *   onUserScroll: () => void,
 *   onSeek: (seconds: number) => void,
 *   editing: import("@/utils/segmentCorrections").Editing | null,
 *   saves: import("@/utils/segmentCorrections").Saves,
 *   singleSpeaker: boolean,
 *   speakerInfo: import("./speaker-menu").SpeakerInfo,
 *   actions: import("./correction-view").RowActions,
 *   matches: Map<string, import("@/utils/segmentSearch").TextRange[]>,
 *   currentMatch: string | null,
 *   revealMatch: { index: number } | null,
 *   ref?: import("react").Ref<HTMLDivElement>,
 * }} props
 */
export function SegmentList({
    segments, visible, currentIndex, reveal, emptyText,
    activeSet, activeWords, followIndex, following, canPlay, onUserScroll, onSeek, editing, saves,
    singleSpeaker, speakerInfo, actions, matches, currentMatch, revealMatch, ref,
}) {
    const containerRef = useRef(/** @type {HTMLDivElement | null} */ (null))
    const setContainer = useCallback((element) => {
        containerRef.current = element
        if (typeof ref === "function") ref(element)
        else if (ref) ref.current = element
    }, [ref])
    const rowOf = useMemo(() => new Map(visible.map((index, row) => [index, row])), [visible])
    const editingIndex = useMemo(() => {
        if (!editing) return -1
        return rowOf.get(segments.findIndex((s) => s.seg_key === editing.segKey)) ?? -1
    }, [segments, editing, rowOf])
    const rangeExtractor = useCallback((range) => {
        const indexes = defaultRangeExtractor(range)
        if (editingIndex < 0 || indexes.includes(editingIndex)) return indexes
        return [...indexes, editingIndex].sort((a, b) => a - b)
    }, [editingIndex])
    // eslint-disable-next-line react-hooks/incompatible-library -- 列表自己決定哪幾列要重畫，這裡不需要 React Compiler 幫忙記住
    const virtualizer = useVirtualizer({
        count: visible.length,
        getScrollElement: () => containerRef.current,
        estimateSize: () => 43,
        overscan: 8,
        getItemKey: (row) => segments[visible[row]].seg_key,
        rangeExtractor,
    })

    useEffect(() => {
        const container = containerRef.current
        if (!container) return undefined
        const stopFollowing = () => onUserScroll()
        // 按在捲軸上：事件的對象是列表本身，不是裡面的某一列
        const onPointerDown = (event) => {
            if (event.target === container) stopFollowing()
        }
        const onKeyDown = (event) => {
            if (SCROLL_KEYS.has(event.key) && !isTypingTarget(event.target)) stopFollowing()
        }
        container.addEventListener("wheel", stopFollowing, { passive: true })
        container.addEventListener("touchmove", stopFollowing, { passive: true })
        container.addEventListener("pointerdown", onPointerDown)
        container.addEventListener("keydown", onKeyDown)
        return () => {
            container.removeEventListener("wheel", stopFollowing)
            container.removeEventListener("touchmove", stopFollowing)
            container.removeEventListener("pointerdown", onPointerDown)
            container.removeEventListener("keydown", onKeyDown)
        }
    }, [onUserScroll])

    const followRow = rowOf.get(followIndex) ?? -1
    useEffect(() => {
        const container = containerRef.current
        if (!following || followRow < 0 || !container) return
        if (!fullyVisible(container, followRow)) virtualizer.scrollToIndex(followRow, { align: "center" })
    }, [following, followRow, virtualizer])

    useEffect(() => {
        const container = containerRef.current
        const row = reveal ? rowOf.get(reveal.index) ?? -1 : -1
        if (row < 0 || !container || (following && reveal.index === followIndex)) return
        if (!fullyVisible(container, row)) virtualizer.scrollToIndex(row, { align: reveal.align ?? "auto" })
        // 只在換片段（reveal 換了一個新的）時捲；列表內容變了不再捲一次
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [reveal])

    useEffect(() => {
        const container = containerRef.current
        const row = revealMatch ? rowOf.get(revealMatch.index) ?? -1 : -1
        if (row < 0 || !container) return
        if (!fullyVisible(container, row)) virtualizer.scrollToIndex(row, { align: "center" })
        // 只在跳到下一個符合的片段（revealMatch 換了一個新的）時捲
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [revealMatch])

    return (
        <div
            ref={setContainer}
            tabIndex={0}
            aria-label="片段列表"
            style={{ position: "absolute", inset: 0, overflowY: "auto", outline: "none" }}
        >
            {!visible.length && (
                <div style={{ padding: "48px 16px", color: "#8888a8", fontSize: 13, textAlign: "center" }}>{emptyText}</div>
            )}
            <div style={{ position: "relative", width: "100%", height: virtualizer.getTotalSize() }}>
                {virtualizer.getVirtualItems().map((item) => {
                    const index = visible[item.index]
                    const segment = segments[index]
                    return (
                        <div
                            key={item.key}
                            data-index={item.index}
                            ref={virtualizer.measureElement}
                            style={{ position: "absolute", top: 0, left: 0, width: "100%", transform: `translateY(${item.start}px)` }}
                        >
                            <SegmentRow
                                segment={segment}
                                active={activeSet.has(index)}
                                current={index === currentIndex}
                                activeWord={activeWords.get(index) ?? -1}
                                canPlay={canPlay}
                                onSeek={onSeek}
                                editing={item.index === editingIndex ? editing : null}
                                save={saves[segment.seg_key]}
                                singleSpeaker={singleSpeaker}
                                speakerInfo={speakerInfo}
                                actions={actions}
                                matchRanges={matches.get(segment.seg_key)}
                                currentMatch={segment.seg_key === currentMatch}
                            />
                        </div>
                    )
                })}
            </div>
        </div>
    )
}
