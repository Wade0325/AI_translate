import { useEffect, useRef } from "react"
import { Link, NavigationType, useLocation, useNavigationType } from "react-router-dom"
import { TopNotice } from "@/components/TopNotice"
import { PAGES } from "@/constants/pages"
import { useShown } from "@/hooks/useCurrentTasks"
import { usePageTitle } from "@/hooks/usePageTitle"
import { useTabNumbers } from "@/hooks/useTabNumbers"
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

function Tab({ page, lit, className = "", children = page.name }) {
    return (
        <Link to={page.path} className={`tab ${className}`} aria-current={page === lit ? "page" : undefined}>
            {children}
        </Link>
    )
}

export function TabStrip({ page }) {
    const lit = PAGES[page?.tab]
    const strip = useRef(null)
    const { key } = useLocation()
    const wentBack = useNavigationType() === NavigationType.Pop
    const { numbers, unreachable } = useTabNumbers()
    const { adding, running, queued, failed } = numbers
    const unseen = useShown() && page === PAGES.history ? 0 : numbers.unseen
    usePageTitle({ ...numbers, unseen }, unreachable)

    useEffect(() => {
        const focused = document.activeElement
        if (wentBack && focused instanceof HTMLElement && strip.current.contains(focused)) focused.blur()
    }, [key, wentBack])

    return (<>
        <nav ref={strip} className="tab-strip" aria-label="分頁">
            <span className="tab-strip-brand">Mimiji</span>
            <div className="tab-strip-tabs" onKeyDown={switchByArrow}>
                <Tab page={PAGES.transcribe} lit={lit}>
                    <span>{PAGES.transcribe.name}</span>
                    {adding > 0 && <b> {adding}</b>}
                </Tab>
                <Tab page={PAGES.tasks} lit={lit} className="tab-tasks">
                    <span>轉錄<span className="tab-long">中</span></span>
                    {running > 0 && <b> {running}</b>}
                    {queued > 0 && <span><span className="tab-dot">・</span>排隊<span className="tab-long">中</span></span>}
                    {queued > 0 && <b> {queued}</b>}
                    {failed > 0 && <span className="tab-badge tab-badge-failed"> <span className="tab-word">失敗 </span>{failed}</span>}
                </Tab>
                <Tab page={PAGES.history} lit={lit}>
                    <span>{PAGES.history.name}</span>
                    {unseen > 0 && <span className="tab-badge"> {unseen}<span className="tab-spoken"> 個新的</span></span>}
                </Tab>
            </div>
            <Tab page={PAGES.settings} lit={lit} className="tab-settings" />
        </nav>
        {unreachable && <TopNotice text="連不上 Mimiji，請重新開啟它；開了會自動接上" />}
    </>)
}
