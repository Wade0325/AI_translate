import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react"
import { Link } from "react-router-dom"
import { Button, Progress, Segmented } from "antd"
import { ArrowLeft, Download, LocateFixed, Search } from "lucide-react"
import { api } from "@/services/api"
import { useAudioPlayer } from "@/hooks/useAudioPlayer"
import { useCorrectionShortcuts } from "@/hooks/useCorrectionShortcuts"
import { useReviewStates } from "@/hooks/useReviewStates"
import { useSegmentCorrections } from "@/hooks/useSegmentCorrections"
import { useSegmentSearch } from "@/hooks/useSegmentSearch"
import { useSingleSpeaker } from "@/hooks/useSingleSpeaker"
import { startingPoint } from "@/utils/correctionPosition"
import { lastStarted, segmentSpans, segmentsAt, wordAt } from "@/utils/playhead"
import {
    FLAGGED, VERIFIED, cursorAfterSeek, filterCounts, hasSpeakerConfidence, keysWithoutReviewState, matchesFilter,
    nearestVisible, reviewProgress, stepVisible, visibleIndexes,
} from "@/utils/reviewStates"
import { REWIND_SECONDS, keepEditorFocus, unsavedState } from "@/utils/segmentCorrections"
import { isFindShortcut } from "@/utils/segmentSearch"
import { speakerCounts } from "@/utils/speakers"
import { speakersInVersion } from "@/utils/speakerCount"
import { SpeakerCountNotice } from "@/components/SpeakerCountNotice"
import { TranscriptDownloadMenu } from "@/components/transcript-download-menu"
import { FindBar } from "./find-bar"
import { PlayerBar } from "./player-bar"
import { ReviewToolbar } from "./review-toolbar"
import { SegmentList } from "./segment-list"
import { SpeakerNameDialog } from "./speaker-name-dialog"

export const AUDIO_GONE = "保留音檔已經不在，無法播放；文字照樣可以校正"
export const AUDIO_FAILED = "保留音檔無法播放；文字照樣可以校正"

const SPEAKER_MODES = [
    { value: "single", label: "整份當成同一位" },
    { value: "model", label: "照模型分出的說話者顯示" },
]

/**
 * @typedef {ReturnType<typeof useSegmentCorrections>["actions"] & {
 *   playback: (action: import("@/utils/segmentCorrections").PlaybackAction) => void,
 *   select: (segKey: string) => void,
 *   toggleReviewState: (segment: import("@/utils/reviewStates").ReviewedSegment,
 *                       state: import("@/utils/reviewStates").ReviewState) => void,
 *   startRenaming: (speaker: string) => void,
 * }} RowActions
 */

const EMPTY_TEXT = {
    all: "沒有片段",
    flagged: "沒有待查的片段",
    unseen: "沒有還沒看過的片段",
    unsure: "沒有說話者不確定、還沒看過的片段",
}

const NO_FILTER = { kind: /** @type {import("@/utils/reviewStates").ReviewFilter} */ ("all"), kept: new Set() }

function releaseFocus() {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
}

function selectedSearchText() {
    const active = document.activeElement
    let text = ""
    if (active instanceof HTMLTextAreaElement) text = active.value.slice(active.selectionStart, active.selectionEnd)
    else if (!(active instanceof HTMLInputElement)) text = window.getSelection()?.toString() ?? ""
    return text && !/[\r\n]/.test(text) && text.length <= 100 ? text : ""
}

/** @type {import("react").CSSProperties} */
const TOAST_STYLE = {
    display: "flex",
    alignItems: "center",
    gap: 4,
    padding: "4px 6px 4px 14px",
    borderRadius: 6,
    background: "#2a2a48",
    border: "1px solid #3a3a5c",
    color: "#e8e8e8",
    fontSize: 13,
    boxShadow: "0 4px 12px rgba(0, 0, 0, 0.4)",
}

/**
 * @typedef {{ path: string, name: string } | null} Back
 * @param {{
 *   ref?: import("react").Ref<import("./task-correction").CorrectionHandle>,
 *   transcript: import("@/services/api").Transcript,
 *   back: Back,
 *   startAt?: import("@/utils/correctionPosition").CorrectionPosition | null,
 * }} props
 */
export function CorrectionView({ ref, transcript, back, startAt = null }) {
    const [start] = useState(() => startingPoint(transcript.segments, startAt, transcript.audio_duration_seconds))
    const { audioRef, audioProps, playing, time, duration, rate, failed, toggle, seek, skip, setRate } =
        useAudioPlayer(start.seconds)
    const {
        segments, saves, editing, lastOperation, nextSpeaker, speakerNames, actions, setReviewStates, unsavedText,
    } = useSegmentCorrections(transcript.task_uuid, transcript.segments, transcript.next_speaker, transcript.speaker_names)
    const review = useReviewStates(transcript.task_uuid, setReviewStates)
    // 對話框放在這裡，不放在片段那一列，那一列被捲走時才不會跟著不見
    const [renaming, setRenaming] = useState(/** @type {string | null} */ (null))
    const nameDialog = useRef(/** @type {import("./speaker-name-dialog").NameDialogHandle | null} */ (null))
    const { singleSpeaker, speakerCount, switching, switchTo } = useSingleSpeaker(
        transcript.task_uuid, Boolean(transcript.single_speaker), transcript.speaker_count ?? null,
    )
    const total = duration ?? transcript.audio_duration_seconds ?? 0
    const canPlay = transcript.audio_available && !failed

    const spans = useMemo(() => segmentSpans(segments, total), [segments, total])
    const active = useMemo(() => (canPlay ? segmentsAt(spans, time) : []), [canPlay, spans, time])
    const activeSet = useMemo(() => new Set(active), [active])
    const activeWords = useMemo(
        () => new Map(active.map((i) => [i, wordAt(segments[i].words, time, spans[i].end)])),
        [active, segments, spans, time],
    )
    const followIndex = canPlay ? lastStarted(spans, time) : -1
    const [following, setFollowing] = useState(Boolean(start.follow))

    const [filter, setFilter] = useState(NO_FILTER)
    const offersUnsure = useMemo(() => !singleSpeaker && hasSpeakerConfidence(segments), [singleSpeaker, segments])
    const filterKind = filter.kind === "unsure" && !offersUnsure ? "all" : filter.kind
    const visible = useMemo(() => visibleIndexes(segments, filterKind, filter.kept), [segments, filterKind, filter.kept])
    const visibleSet = useMemo(() => new Set(visible), [visible])
    const counts = useMemo(() => filterCounts(segments), [segments])
    const progress = useMemo(() => reviewProgress(segments), [segments])
    const withoutReviewState = useMemo(() => keysWithoutReviewState(segments).length, [segments])
    const [confirmOpen, setConfirmOpen] = useState(false)

    const [currentKey, setCurrentKey] = useState(/** @type {string | null} */ (start.segKey))
    const indexOf = useMemo(() => new Map(segments.map((s, i) => [s.seg_key, i])), [segments])
    const current = indexOf.get(currentKey) ?? -1
    const [reveal, setReveal] = useState(/** @type {import("./segment-list").Reveal | null} */ (
        start.shown === null ? null : { index: start.shown, align: "center" }
    ))

    const onSeek = useCallback((seconds) => {
        setFollowing(true)
        seek(seconds, { andPlay: true })
    }, [seek])
    const onUserScroll = useCallback(() => setFollowing(false), [])

    // 內容沒變時保持同一個物件，片段列表的每一列才不會在每次存檔時都重畫
    const speakerCountsJson = useMemo(() => JSON.stringify(speakerCounts(segments)), [segments])
    /** @type {import("./speaker-menu").SpeakerInfo} */
    const speakerInfo = useMemo(() => {
        const counts = /** @type {[string | null, number][]} */ (JSON.parse(speakerCountsJson))
        return {
            speakers: counts.map(([speaker]) => speaker).filter((speaker) => speaker !== null),
            counts: new Map(counts),
            nextSpeaker,
            names: speakerNames,
        }
    }, [speakerCountsJson, nextSpeaker, speakerNames])

    /** @type {RowActions} */
    const rowActions = useMemo(() => ({
        ...actions,
        playback: (action) => (action === "rewind" ? skip(-REWIND_SECONDS) : toggle()),
        select: setCurrentKey,
        toggleReviewState: review.actions.toggle,
        startRenaming: setRenaming,
    }), [actions, skip, toggle, review.actions])

    const onSliderSeek = (seconds) => {
        seek(seconds)
        const next = cursorAfterSeek(spans, seconds, current, (i) => visibleSet.has(i))
        if (next !== current) setCurrentKey(segments[next].seg_key)
    }

    const goTo = (index) => {
        if (index < 0 || index === current) return
        setCurrentKey(segments[index].seg_key)
        setReveal({ index })
        if (canPlay) {
            setFollowing(true)
            seek(segments[index].start)
        }
    }

    useCorrectionShortcuts((action) => {
        const segment = visibleSet.has(current) ? segments[current] : null
        switch (action) {
            case "toggle-playback":
                if (canPlay) toggle()
                break
            case "rewind":
            case "forward":
                if (canPlay) skip(action === "rewind" ? -REWIND_SECONDS : REWIND_SECONDS)
                break
            case "previous":
            case "next":
                goTo(stepVisible(visible, current, action === "next" ? 1 : -1))
                break
            case "replay":
                if (canPlay && segment) {
                    setFollowing(true)
                    seek(segment.start, { andPlay: true })
                }
                break
            case "edit":
                if (segment) {
                    setReveal({ index: current })
                    actions.startEditing(segment.seg_key)
                }
                break
            case "verify":
            case "flag": {
                if (!segment) break
                const advance = review.actions.toggle(segment, action === "verify" ? VERIFIED : FLAGGED)
                if (advance) goTo(stepVisible(visible, current, 1))
                break
            }
            default:
                break
        }
    }, !confirmOpen && renaming === null)

    const applyFilter = (kind) => {
        const kept = new Set(segments.filter((s) => matchesFilter(s, kind)).map((s) => s.seg_key))
        setFilter({ kind, kept })
        const nextVisible = visibleIndexes(segments, kind, kept)
        if (current >= 0 && !nextVisible.includes(current)) {
            const nearest = nearestVisible(nextVisible, current)
            if (nearest >= 0) {
                setCurrentKey(segments[nearest].seg_key)
                setReveal({ index: nearest })
            }
        }
    }

    const changeFilter = (kind) => {
        applyFilter(kind)
        releaseFocus()
    }

    const onFindReveal = (index) => {
        setFollowing(false)
        if (!visibleSet.has(index)) applyFilter("all")
    }
    const search = useSegmentSearch(segments, { onReveal: onFindReveal })
    const { openFind, close: closeFind } = search.actions
    const listRef = useRef(/** @type {HTMLDivElement | null} */ (null))
    const onCloseFind = useCallback(() => {
        closeFind()
        listRef.current?.focus({ preventScroll: true })
    }, [closeFind])

    // 片段列表只畫看得到的那幾列，瀏覽器內建的尋找找不到其他片段
    useEffect(() => {
        const onKeyDown = (event) => {
            if (!isFindShortcut(event)) return
            event.preventDefault()
            openFind(selectedSearchText())
        }
        window.addEventListener("keydown", onKeyDown)
        return () => window.removeEventListener("keydown", onKeyDown)
    }, [openFind])

    const position = useRef(/** @type {import("@/utils/correctionPosition").CorrectionPosition | null} */ (null))
    const heldAt = useRef(start.follow === "next" ? followIndex : null)
    useLayoutEffect(() => {
        if (editing) heldAt.current = followIndex
        else if (heldAt.current !== followIndex) heldAt.current = null
        const filteredOut = followIndex >= 0 && !visibleSet.has(followIndex)
        /** @type {import("@/utils/correctionPosition").Follow | undefined} */
        let follow = heldAt.current !== null || filteredOut ? "next" : "now"
        if (!canPlay) follow = currentKey === start.segKey ? start.follow : "next"
        position.current = { segKey: currentKey, seconds: time, follow: following ? follow : undefined }
    })
    useImperativeHandle(ref, () => ({
        position: () => position.current,
        unsaved: () => unsavedState([unsavedText(), nameDialog.current?.unsaved() ?? null]),
    }), [unsavedText])

    let notice = null
    if (!transcript.audio_available) notice = AUDIO_GONE
    else if (failed) notice = AUDIO_FAILED

    return (
        <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
            {transcript.audio_available && (
                <audio
                    ref={audioRef}
                    src={api.transcripts.audioUrl(transcript.task_uuid)}
                    preload="metadata"
                    {...audioProps}
                />
            )}
            <div style={{ display: "flex", alignItems: "center", gap: 12, padding: "12px 16px", flexShrink: 0 }}>
                {back && (
                    <Link to={back.path} style={{ display: "inline-flex", alignItems: "center", gap: 4, color: "#8888a8", fontSize: 13 }}>
                        <ArrowLeft size={14} /> {back.name}
                    </Link>
                )}
                <span style={{ color: "#e8e8e8", fontSize: 15, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {transcript.original_filename || "—"}
                </span>
                <span
                    className="correction-progress"
                    title="已確認或校正過的片段數／全部的片段數"
                    style={{ display: "inline-flex", alignItems: "center", gap: 8, color: "#8888a8", fontSize: 12, whiteSpace: "nowrap" }}
                >
                    已確認或校正過
                    <span style={{ color: "#e8e8e8" }}>{progress.done} / {progress.total}</span>
                    <Progress
                        percent={progress.total ? (progress.done / progress.total) * 100 : 0}
                        showInfo={false}
                        size={[72, 6]}
                        strokeColor="#2dd4a8"
                        railColor="#2a2a48"
                    />
                </span>
                <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                    <span id="speaker-mode-label" style={{ color: "#8888a8", fontSize: 12, whiteSpace: "nowrap" }}>說話者</span>
                    <Segmented
                        size="small"
                        aria-labelledby="speaker-mode-label"
                        options={SPEAKER_MODES}
                        value={singleSpeaker ? "single" : "model"}
                        disabled={switching}
                        onChange={(value) => {
                            actions.dismissUndo()
                            switchTo(value === "single")
                            releaseFocus()
                        }}
                    />
                </div>
                <div style={{ flexShrink: 0, display: "flex", gap: 8 }}>
                    <Button
                        size="small"
                        icon={<Search size={14} />}
                        title="尋找與取代（Ctrl+F）"
                        autoInsertSpace={false}
                        onClick={() => openFind()}
                    >
                        尋找
                    </Button>
                    <TranscriptDownloadMenu
                        taskUuid={transcript.task_uuid}
                        fileName={transcript.original_filename}
                        withOriginal
                        trigger={["click"]}
                    >
                        <Button size="small" icon={<Download size={14} />}>下載</Button>
                    </TranscriptDownloadMenu>
                </div>
            </div>
            {!singleSpeaker && (
                <SpeakerCountNotice selected={speakerCount} actual={speakersInVersion(segments)} paddingLeft={16} />
            )}
            {search.open && <FindBar search={search} onReplaceAll={actions.replaceAll} onClose={onCloseFind} />}
            {renaming && (
                <SpeakerNameDialog
                    ref={nameDialog}
                    speaker={renaming}
                    name={speakerNames[renaming] ?? null}
                    onSave={actions.renameSpeaker}
                    onClose={() => setRenaming(null)}
                />
            )}
            <PlayerBar
                playing={playing}
                time={time}
                total={total}
                rate={rate}
                notice={notice}
                onToggle={toggle}
                onSeek={onSliderSeek}
                onRate={(value) => {
                    setRate(value)
                    releaseFocus()
                }}
            />
            <ReviewToolbar
                filter={filterKind}
                counts={counts}
                onFilter={changeFilter}
                offersUnsure={offersUnsure}
                withoutReviewState={withoutReviewState}
                bulkPending={review.bulkPending}
                confirmOpen={confirmOpen}
                onConfirmOpen={setConfirmOpen}
                onMarkRestVerified={() => {
                    review.actions.markRestVerified()
                    releaseFocus()
                }}
            />
            <div style={{ position: "relative", flex: 1, minHeight: 0 }}>
                <SegmentList
                    ref={listRef}
                    segments={segments}
                    visible={visible}
                    currentIndex={current}
                    reveal={reveal}
                    emptyText={EMPTY_TEXT[filterKind]}
                    activeSet={activeSet}
                    activeWords={activeWords}
                    followIndex={followIndex}
                    following={following && !editing}
                    canPlay={canPlay}
                    onUserScroll={onUserScroll}
                    onSeek={onSeek}
                    editing={editing}
                    saves={saves}
                    singleSpeaker={singleSpeaker}
                    speakerInfo={speakerInfo}
                    actions={rowActions}
                    matches={search.ranges}
                    currentMatch={search.currentKey}
                    revealMatch={search.reveal}
                />
                <div style={{ position: "absolute", left: "50%", bottom: 16, transform: "translateX(-50%)", display: "flex", flexDirection: "column", alignItems: "center", gap: 8 }}>
                    {!following && followIndex >= 0 && (
                        <Button
                            type="primary"
                            icon={<LocateFixed size={14} />}
                            onClick={() => setFollowing(true)}
                            style={{ boxShadow: "0 4px 12px rgba(0, 0, 0, 0.4)" }}
                        >
                            回到正在播放的片段
                        </Button>
                    )}
                    {review.lastBulk && (
                        <div role="status" style={TOAST_STYLE}>
                            已把 {review.lastBulk.length} 個片段標成已確認
                            <Button type="link" size="small" onMouseDown={keepEditorFocus} onClick={review.actions.undoMarkRestVerified}>
                                復原
                            </Button>
                        </div>
                    )}
                    {lastOperation && (
                        <div role="status" style={TOAST_STYLE}>
                            {lastOperation.label}
                            <Button type="link" size="small" onMouseDown={keepEditorFocus} onClick={actions.undo}>
                                復原
                            </Button>
                        </div>
                    )}
                </div>
            </div>
        </div>
    )
}
