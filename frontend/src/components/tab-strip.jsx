import { useEffect, useRef } from "react"
import { Link, NavigationType, useLocation, useNavigationType } from "react-router-dom"
import { PAGES } from "@/constants/pages"
import "./tab-strip.css"

function switchByArrow(event) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key]
    if (!step || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return
    event.preventDefault()
    const tabs = [...event.currentTarget.children]
    const next = tabs[(tabs.indexOf(event.target) + step + tabs.length) % tabs.length]
    next.focus()
    next.click()
}

function Tab({ page, lit, className = "" }) {
    return (
        <Link to={page.path} className={`tab ${className}`} aria-current={page === lit ? "page" : undefined}>
            {page.name}
        </Link>
    )
}

export function TabStrip({ lit }) {
    const strip = useRef(null)
    const { key } = useLocation()
    const wentBack = useNavigationType() === NavigationType.Pop

    useEffect(() => {
        const focused = document.activeElement
        if (wentBack && focused instanceof HTMLElement && strip.current.contains(focused)) focused.blur()
    }, [key, wentBack])

    return (
        <nav ref={strip} className="tab-strip" aria-label="分頁">
            <span className="tab-strip-brand">Mimiji</span>
            <div className="tab-strip-tabs" onKeyDown={switchByArrow}>
                <Tab page={PAGES.transcribe} lit={lit} />
                <Tab page={PAGES.tasks} lit={lit} className="tab-tasks" />
                <Tab page={PAGES.history} lit={lit} />
            </div>
            <Tab page={PAGES.settings} lit={lit} className="tab-settings" />
        </nav>
    )
}
