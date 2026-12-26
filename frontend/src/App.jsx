import { lazy } from 'react'
import { Navigate, Routes, Route } from 'react-router-dom'
import { DashboardLayout } from './layouts/DashboardLayout'
import TranscribePage from './pages/TranscribePage'
import ResultPage from './pages/ResultPage'
import TaskPage from './pages/TaskPage'
import HistoryPage from './pages/HistoryPage'
import SettingsPage from './pages/SettingsPage'
import CorrectionPage from './pages/CorrectionPage'
import MeetingPage from './pages/MeetingPage'
import { PAGES } from './constants/pages'
import ModelManagerProvider from './components/ModelManager'
import { TranscriptionProvider } from './context/TranscriptionContext'

// 刻意不包 <Suspense>：包了的話，React 會先畫出頁首與空的內容區，而且載入中的畫面一出現就至少維持
// 0.3 秒才換成頁面（react-dom 的 FALLBACK_THROTTLE_MS），開這一頁反而慢約 0.2 秒。
// 這要從這條路由往上都沒有 <Suspense> 才成立，由 e2e/navigation.spec.js 守住。
const BillingPage = lazy(() => import('./pages/BillingPage'))

export default function App() {
    return (
        <ModelManagerProvider>
            <TranscriptionProvider>
                <Routes>
                    <Route element={<DashboardLayout />}>
                        <Route path="/" element={<Navigate to={PAGES.transcribe.path} replace />} />
                        <Route path={PAGES.transcribe.path} element={<TranscribePage />} />
                        <Route path={PAGES.result.path} element={<ResultPage />} />
                        <Route path={PAGES.tasks.path} element={<TaskPage />} />
                        <Route path={PAGES.history.path} element={<HistoryPage />} />
                        <Route path={PAGES.correction.path} element={<CorrectionPage />} />
                        <Route path={PAGES.meeting.path} element={<MeetingPage />} />
                        <Route path={PAGES.billing.path} element={<BillingPage />} />
                        <Route path={PAGES.settings.path} element={<SettingsPage />} />
                        <Route path="*" element={<Navigate to={PAGES.transcribe.path} replace />} />
                    </Route>
                </Routes>
            </TranscriptionProvider>
        </ModelManagerProvider>
    )
}
