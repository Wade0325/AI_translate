import { useId, useState } from "react"
import { Link } from "react-router-dom"
import { Button } from "antd"
import { Pause, Play } from "lucide-react"
import { useQuotePlayer } from "@/hooks/useQuotePlayer"
import { correctionPath } from "@/utils/correction"
import { formatClock } from "@/utils/formatters"
import "./minutes.css"

/**
 * @typedef {import("@/services/api").MinutesItem} Item
 * @typedef {import("@/services/api").MinutesCitation} Quote
 * @typedef {Omit<ReturnType<typeof useQuotePlayer>, "audioProps"> & { audible: Set<string> }} Player audible 是還有錄音的任務
 */

/**
 * 整理好的會議紀錄（#443）：五段都列，沒有的寫「沒有」。決議和待辦事項的原話直接顯示，其他點了才展開。
 *
 * @param {{ minutes: import("@/services/api").Minutes, files: import("@/services/api").MeetingFile[] }} props
 */
export function Minutes({ minutes, files }) {
    const { audioProps, ...playback } = useQuotePlayer()
    const player = { ...playback, audible: new Set(files.filter((f) => f.audio_available).map((f) => f.task_uuid)) }
    return (
        <>
            <audio {...audioProps} />
            <Section title="摘要" items={minutes.summary} player={player} />
            <Section title="決議" items={minutes.decisions} player={player} quoted />
            <Section title="待辦事項" items={minutes.action_items} player={player} quoted />
            <Section title="還沒決定的事" items={minutes.open_items} player={player} />
            <Section title="討論重點" items={minutes.discussion_points} player={player} byMatter />
        </>
    )
}

/**
 * @param {{ title: string, items: Item[], player: Player, quoted?: boolean, byMatter?: boolean }} props
 *   quoted 是原話直接顯示；byMatter 是照說的是哪件事分開列
 */
function Section({ title, items, player, quoted = false, byMatter = false }) {
    const id = useId()
    const groups = byMatter ? mattersOf(items) : [{ matter: null, items }]
    return (
        <section className="minutes-section" aria-labelledby={id}>
            <h2 id={id}>{title}</h2>
            {items.length === 0 && <p className="minutes-none">沒有</p>}
            {items.length > 0 && groups.map(({ matter, items: group }) => (
                <div key={matter ?? ""}>
                    {matter && <h3>{matter}</h3>}
                    <ul>
                        {group.map((item) => (
                            <li key={item.id}>
                                {quoted ? <QuotedPoint item={item} player={player} /> : <FoldedPoint item={item} player={player} />}
                            </li>
                        ))}
                    </ul>
                </div>
            ))}
        </section>
    )
}

/** 說同一件事的放在一起，照第一次提到的先後。 @param {Item[]} items */
function mattersOf(items) {
    const matters = [...new Set(items.map((item) => item.matter))]
    return matters.map((matter) => ({ matter, items: items.filter((item) => item.matter === matter) }))
}

/** @param {{ item: Item, player: Player }} props */
function QuotedPoint({ item, player }) {
    return (
        <>
            <div className="minutes-point">
                {item.assignee && <span className="minutes-assignee">{item.assignee}</span>}
                <span className="minutes-text">{item.text}</span>
                {item.due && <span className="minutes-due">{item.due}</span>}
            </div>
            <Quotes item={item} player={player} />
        </>
    )
}

/** @param {{ item: Item, player: Player }} props */
function FoldedPoint({ item, player }) {
    const [open, setOpen] = useState(false)
    return (
        <>
            <button type="button" className="minutes-point" aria-expanded={open} onClick={() => setOpen(!open)}>
                <span className="minutes-text">{item.text}</span>
                <span className="minutes-time">{formatStart(item.citations[0])}</span>
            </button>
            {open && <Quotes item={item} player={player} />}
        </>
    )
}

/** @param {{ item: Item, player: Player }} props */
function Quotes({ item, player }) {
    return (
        <div className="minutes-quotes">
            {item.citations.map((quote) => (
                <QuoteLine
                    key={`${quote.task_uuid} ${quote.seg_key}`}
                    id={`${item.id} ${quote.task_uuid} ${quote.seg_key}`}
                    quote={quote}
                    player={player}
                />
            ))}
        </div>
    )
}

/** @param {{ id: string, quote: Quote, player: Player }} props */
function QuoteLine({ id, quote, player }) {
    const time = formatStart(quote)
    const playing = player.playing === id
    return (
        <div className="minutes-quote">
            {quote.start !== null && player.audible.has(quote.task_uuid) && (
                <Button
                    type="text"
                    shape="circle"
                    size="small"
                    icon={playing ? <Pause size={14} /> : <Play size={14} />}
                    aria-label={`${playing ? "停止" : "播放"} ${time}`}
                    onClick={() => (playing ? player.stop() : player.play(id, quote))}
                />
            )}
            <span className="minutes-time">{time}</span>
            {quote.speaker && <span className="minutes-speaker">{quote.speaker}</span>}
            <span className="minutes-text">{quote.text}</span>
            {quote.start !== null && (
                <Link to={correctionPath(quote.task_uuid, { segKey: quote.seg_key, seconds: quote.start })}>看前後文</Link>
            )}
        </div>
    )
}

/** 那一句從幾分幾秒開始；找不到那個片段了是空的。 @param {Quote} quote */
const formatStart = (quote) => (quote.start === null ? "" : formatClock(quote.start))
