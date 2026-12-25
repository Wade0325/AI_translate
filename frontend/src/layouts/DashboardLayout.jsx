import { useState } from "react"
import { Outlet, matchPath, useLocation } from "react-router-dom"
import { Layout, Typography } from "antd"
import { AppSidebar } from "@/components/app-sidebar"
import { VersionNotice } from "@/components/VersionNotice"
import { PAGES } from "@/constants/pages"

const { Content, Header } = Layout
const { Title, Text } = Typography

/** 網址是哪一頁：校正頁的網址帶任務 id（/correction/<task_uuid>），其他頁的網址是固定的。沒有這一頁時是 undefined */
function pageAt(pathname) {
    return Object.values(PAGES).find((page) => page.path === pathname)
        ?? (matchPath(PAGES.correction.path, pathname) ? PAGES.correction : undefined)
}

export function DashboardLayout() {
    const { pathname } = useLocation()
    const config = pageAt(pathname) ?? { title: "Mimiji", description: "" }
    const [collapsed, setCollapsed] = useState(false)
    const [sidebarWidth, setSidebarWidth] = useState(240)

    return (
        <Layout style={{ minHeight: '100vh' }}>
            <AppSidebar
                collapsed={collapsed}
                onCollapse={setCollapsed}
                sidebarWidth={sidebarWidth}
                onSidebarResize={setSidebarWidth}
            />
            {/* clip 不是 hidden：hidden 會讓這一欄自成一個捲動的範圍，VersionNotice 就停不在視窗的最上面 */}
            <Layout style={{ background: '#1a1a2e', overflow: 'clip' }}>
                <Header style={{
                    background: '#1a1a2e',
                    borderBottom: '1px solid #3a3a5c',
                    padding: '16px 24px',
                    height: 'auto',
                    lineHeight: 1.4,
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: 16,
                    flexShrink: 0,
                }}>
                    <div>
                        <Title level={4} style={{ color: '#e8e8e8', margin: 0, fontSize: 18, lineHeight: 1.3 }}>
                            {config.title}
                        </Title>
                        {config.description && (
                            <Text style={{ color: '#8888a8', fontSize: 13 }}>
                                {config.description}
                            </Text>
                        )}
                    </div>
                </Header>
                <VersionNotice />
                <Content style={{
                    flex: 1,
                    height: 0,
                    overflow: 'auto',
                    background: '#1a1a2e',
                    display: 'flex',
                    flexDirection: 'column',
                }}>
                    <Outlet />
                </Content>
            </Layout>
        </Layout>
    )
}
