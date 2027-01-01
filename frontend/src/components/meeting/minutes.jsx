import { useId, useState } from "react"
import { Link } from "react-router-dom"
import { Button } from "antd"
import { Pause, Play } from "lucide-react"
import { correctionPath } from "@/utils/correction"
import { formatClock } from "@/utils/formatters"
import "./minutes.css"

/**
 * @typedef {import("@/services/api").MinutesItem} Item
 * @typedef {import("@/services/api").MinutesCitation} Quote
 * @typedef {ReturnType<typeof import("@/hooks/useQuotePlayer").useQuotePlayer>} QuotePlayer
 * @typedef {Omit<QuotePlayer, "audioProps"> & { audible: Set<string> }} Player
 */

/** @param {{ minutes: import("@/services/api").Minutes, files: import("@/services/api").MeetingFile[], quotePlayer: QuotePlayer }} props */
export function Minutes({ minutes, files, quotePlayer }) {
    const { audioProps, ...playback } = quotePlayer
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

/** @param {{ title: string, items: Item[], player: Player, quoted?: boolean, byMatter?: boolean }} props */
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

/** @param {Item[]} items */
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

/** @param {Quote} quote */
const formatStart = (quote) => (quote.start === null ? "" : formatClock(quote.start))
