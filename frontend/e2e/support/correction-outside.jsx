import { StrictMode, createRef } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { TaskCorrection } from '@/components/correction/task-correction'
import '@/index.css'

/**
 * 假的外面（#425）：校正頁之後會放進「已完成」（#434）與會議頁（#448），現在的 app 還沒有那兩頁。這裡替它們打開、收掉
 * task-1 的校正頁，測試用 window.outside 操作（support/correction.js 的 openOutside）。
 *
 * 只有測試的 dev server 開得到；npm run build 只打包 index.html，不會帶到它。
 */
const root = createRoot(document.getElementById('root'))
const correction = createRef()

window.outside = {
    /** 打開校正頁；props 是 TaskCorrection 的 back 與 startAt，也可以帶 key。已經打開時換成新的 props。 */
    open: ({ key, ...props }) => root.render(
        <StrictMode>
            <BrowserRouter>
                <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
                    <TaskCorrection key={key} ref={correction} taskUuid="task-1" {...props} />
                </div>
            </BrowserRouter>
        </StrictMode>,
    ),
    /** 收掉校正頁，例如切到別的分頁。 */
    close: () => root.render(null),
    position: () => correction.current.position(),
    unsaved: () => correction.current.unsaved(),
}
