import { textLinks } from "@/utils/textLinks"

export function TextWithLinks({ text }) {
    return textLinks(text).map((part, index) => part.url
        ? <a key={index} href={part.url} target="_blank" rel="noopener noreferrer">{part.text}</a>
        : <span key={index}>{part.text}</span>)
}
