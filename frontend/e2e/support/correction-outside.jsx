import { StrictMode, createRef } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { TaskCorrection } from '@/components/correction/task-correction'
import '@/index.css'

const root = createRoot(document.getElementById('root'))
const correction = createRef()

window.outside = {
    open: ({ key, ...props }) => root.render(
        <StrictMode>
            <BrowserRouter>
                <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
                    <TaskCorrection key={key} ref={correction} taskUuid="task-1" {...props} />
                </div>
            </BrowserRouter>
        </StrictMode>,
    ),
    close: () => root.render(null),
    position: () => correction.current.position(),
    unsaved: () => correction.current.unsaved(),
}
