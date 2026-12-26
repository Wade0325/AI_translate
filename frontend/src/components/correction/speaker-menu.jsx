import { Dropdown } from "antd"
import { ChevronDown } from "lucide-react"
import { choiceLabel, sentence, speakerChoices, speakerText } from "@/utils/speakers"

const SPEAKER_COLORS = ["#2dd4a8", "#d4a72d", "#47b8d4", "#e07a9f", "#8b5cf6", "#e0884f", "#7fc97f", "#c9c95c"]

function speakerColor(speaker) {
    const n = Number(/\d+/.exec(speaker)?.[0] ?? 0)
    return SPEAKER_COLORS[n % SPEAKER_COLORS.length]
}

/** @type {import("react").CSSProperties} */
const BUTTON_STYLE = {
    display: "inline-flex",
    alignItems: "center",
    gap: 2,
    flexShrink: 0,
    minWidth: 28,
    padding: 0,
    border: 0,
    background: "none",
    fontSize: 12,
    fontWeight: 600,
    lineHeight: "26px",
    whiteSpace: "nowrap",
}

/**
 * @param {string | null} speaker
 * @param {import("@/utils/speakers").SpeakerNames} names
 */
function buttonTitle(speaker, names) {
    if (!speaker) return "改說話者"
    return names[speaker] ? `${speaker}：改說話者或名字` : "改說話者或取名字"
}

/**
 * @typedef {{ speakers: string[], counts: Map<string | null, number>, nextSpeaker: string,
 *   names: import("@/utils/speakers").SpeakerNames }} SpeakerInfo
 */

/**
 * @param {{
 *   segKey: string,
 *   speaker: string | null,
 *   info: SpeakerInfo,
 *   disabled: boolean,
 *   actions: { setSpeaker: (segKey: string, speaker: string) => void,
 *              reassignSpeaker: (from: string | null, to: string) => void,
 *              startRenaming: (speaker: string) => void },
 * }} props
 */
export function SpeakerMenu({ segKey, speaker, info, disabled, actions }) {
    const choices = speakerChoices(info.speakers, speaker, info.nextSpeaker)
    const count = info.counts.get(speaker) ?? 0
    const choiceItems = (scope) => choices.map((choice) => ({
        key: `${scope}:${choice.speaker}`, label: choiceLabel(choice, info.names),
    }))
    /** @type {NonNullable<import("antd").MenuProps["items"]>} */
    const items = []
    if (speaker) {
        const renameLabel = info.names[speaker] ? `改 ${speaker} 的名字…` : `替 ${speaker} 取名字…`
        items.push({ key: "rename", label: renameLabel }, { type: "divider" })
    }
    items.push({ type: "group", label: "這個片段改成", children: choiceItems("one") })
    if (count > 1) {
        const label = sentence(speakerText(speaker, info.names), "的", count, "個片段全部換成")
        items.push({ type: "divider" }, { type: "group", label, children: choiceItems("all") })
    }
    const onClick = ({ key }) => {
        if (key === "rename") {
            if (speaker) actions.startRenaming(speaker)
            return
        }
        const [scope, to] = key.split(":")
        if (scope === "one") actions.setSpeaker(segKey, to)
        else actions.reassignSpeaker(speaker, to)
    }

    return (
        <Dropdown menu={{ items, onClick }} trigger={["click"]} disabled={disabled}>
            <button
                type="button"
                className="correction-speaker"
                title={disabled ? undefined : buttonTitle(speaker, info.names)}
                style={{
                    ...BUTTON_STYLE,
                    color: speaker ? speakerColor(speaker) : "#686888",
                    cursor: disabled ? "default" : "pointer",
                }}
            >
                {speakerText(speaker, info.names)}
                {!disabled && <ChevronDown size={11} />}
            </button>
        </Dropdown>
    )
}
