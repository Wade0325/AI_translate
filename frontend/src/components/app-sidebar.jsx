import { useRef, useCallback, useEffect } from "react"
import { Link, useLocation } from "react-router-dom"
import {
    Upload,
    FileText,
    History,
    Settings,
    AudioWaveform,
    ListTodo,
} from "lucide-react"
import { Layout, Menu, Typography } from "antd"
import {
    MenuFoldOutlined,
    MenuUnfoldOutlined,
} from "@ant-design/icons"
import { PAGES } from "@/constants/pages"

const { Sider } = Layout
const { Text } = Typography

// 沒有 Dashboard 與 Usage & Billing：這兩頁的數字只對 Gemini 有意義，本機下一直是 0（#18）
const mainNav = [
    { title: PAGES.transcribe.name, icon: Upload, href: PAGES.transcribe.path },
    { title: PAGES.result.name, icon: FileText, href: PAGES.result.path },
    { title: PAGES.tasks.name, icon: ListTodo, href: PAGES.tasks.path },
    { title: PAGES.history.name, icon: History, href: PAGES.history.path },
]

const systemNav = [
    { title: PAGES.settings.name, icon: Settings, href: PAGES.settings.path },
]

export function AppSidebar({ collapsed, onCollapse, sidebarWidth = 240, onSidebarResize }) {
    const { pathname } = useLocation()
    const isResizing = useRef(false)
    const handleRef = useRef(null)

    const handleMouseDown = useCallback((e) => {
        e.preventDefault()
        isResizing.current = true
        document.body.classList.add('sidebar-resizing')
        if (handleRef.current) handleRef.current.classList.add('active')
    }, [])

    useEffect(() => {
        const handleMouseMove = (e) => {
            if (!isResizing.current) return
            const newWidth = Math.min(480, Math.max(180, e.clientX))
            onSidebarResize?.(newWidth)
        }
        const handleMouseUp = () => {
            if (!isResizing.current) return
            isResizing.current = false
            document.body.classList.remove('sidebar-resizing')
            if (handleRef.current) handleRef.current.classList.remove('active')
        }
        document.addEventListener('mousemove', handleMouseMove)
        document.addEventListener('mouseup', handleMouseUp)
        return () => {
            document.removeEventListener('mousemove', handleMouseMove)
            document.removeEventListener('mouseup', handleMouseUp)
        }
    }, [onSidebarResize])

    const mainItems = mainNav.map((item) => ({
        key: item.href,
        icon: <item.icon size={16} />,
        label: <Link to={item.href}>{item.title}</Link>,
    }))

    const systemItems = systemNav.map((item) => ({
        key: item.href,
        icon: <item.icon size={16} />,
        label: <Link to={item.href}>{item.title}</Link>,
    }))

    return (
        <Sider
            collapsible
            collapsed={collapsed}
            onCollapse={onCollapse}
            width={sidebarWidth}
            collapsedWidth={64}
            trigger={null}
            style={{
                background: '#141428',
                borderRight: '1px solid #2a2a48',
                display: 'flex',
                flexDirection: 'column',
                height: '100vh',
                position: 'sticky',
                top: 0,
                left: 0,
            }}
        >
            {/* Resize handle */}
            {!collapsed && (
                <div
                    ref={handleRef}
                    className="sidebar-resize-handle"
                    onMouseDown={handleMouseDown}
                />
            )}
            {/* Logo area */}
            <div style={{
                padding: collapsed ? '16px 12px' : '16px 20px',
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                borderBottom: '1px solid #2a2a48',
                minHeight: 56,
            }}>
                <div style={{
                    width: 32,
                    height: 32,
                    borderRadius: 8,
                    background: '#2dd4a8',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    flexShrink: 0,
                }}>
                    <AudioWaveform size={16} color="#141428" />
                </div>
                {!collapsed && (
                    // 產品名稱與副標（#26）：副標和 README、分頁標題（index.html）是同一句。側欄拉到最窄時副標換行
                    <div style={{ display: 'flex', flexDirection: 'column', lineHeight: 1.2, minWidth: 0 }}>
                        <Text strong style={{ color: '#e8e8e8', fontSize: 14 }}>Mimiji</Text>
                        <Text style={{ color: '#8888a8', fontSize: 11 }}>日文、中文語音轉錄與字幕</Text>
                    </div>
                )}
            </div>

            {/* Main nav */}
            <div style={{ flex: 1, overflow: 'auto', paddingTop: 8 }}>
                <div style={{ padding: collapsed ? '4px 0' : '4px 12px 4px 20px' }}>
                    {!collapsed && (
                        <Text style={{ color: '#686888', fontSize: 10, textTransform: 'uppercase', letterSpacing: 1 }}>
                            Main
                        </Text>
                    )}
                </div>
                <Menu
                    mode="inline"
                    theme="dark"
                    selectedKeys={[pathname]}
                    items={mainItems}
                    style={{ background: 'transparent', borderRight: 0 }}
                />

                <div style={{ padding: collapsed ? '12px 0 4px' : '12px 12px 4px 20px' }}>
                    {!collapsed && (
                        <Text style={{ color: '#686888', fontSize: 10, textTransform: 'uppercase', letterSpacing: 1 }}>
                            System
                        </Text>
                    )}
                </div>
                <Menu
                    mode="inline"
                    theme="dark"
                    selectedKeys={[pathname]}
                    items={systemItems}
                    style={{ background: 'transparent', borderRight: 0 }}
                />
            </div>

            {/* 沒有帳號與付費方案（單機 app），底部不放使用者資訊（#18） */}
            {/* Collapse trigger */}
            <div
                style={{
                    borderTop: '1px solid #2a2a48',
                    padding: '8px 0',
                    textAlign: 'center',
                    cursor: 'pointer',
                    color: '#8888a8',
                }}
                onClick={() => onCollapse(!collapsed)}
            >
                {collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
            </div>
        </Sider>
    )
}
