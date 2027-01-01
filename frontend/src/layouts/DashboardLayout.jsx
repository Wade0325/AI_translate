import { Outlet, matchPath, useLocation } from "react-router-dom"
import { Layout, Typography } from "antd"
import { TabStrip } from "@/components/tab-strip"
import { VersionNotice } from "@/components/VersionNotice"
import { PAGES } from "@/constants/pages"

const { Content, Header } = Layout
const { Title, Text } = Typography

function pageAt(pathname) {
    return Object.values(PAGES).find((page) => matchPath(page.path, pathname))
}

export function DashboardLayout() {
    const { pathname } = useLocation()
    const page = pageAt(pathname)

    return (
        <Layout style={{ minHeight: '100vh' }}>
            {/* 50 高過表格裡固定的欄，低過選單與對話框（antd：1000 起） */}
            <div style={{ position: 'sticky', top: 0, zIndex: 50 }}>
                <TabStrip lit={PAGES[page?.tab]} />
                <VersionNotice />
            </div>
            {page && !page.tab && (
                <Header style={{
                    background: '#1a1a2e',
                    borderBottom: '1px solid #3a3a5c',
                    padding: '16px 24px',
                    height: 'auto',
                    lineHeight: 1.4,
                    flexShrink: 0,
                }}>
                    <Title level={4} style={{ color: '#e8e8e8', margin: 0, fontSize: 18, lineHeight: 1.3 }}>
                        {page.name}
                    </Title>
                    {"description" in page && (
                        <Text style={{ color: '#8888a8', fontSize: 13 }}>
                            {page.description}
                        </Text>
                    )}
                </Header>
            )}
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
    )
}
