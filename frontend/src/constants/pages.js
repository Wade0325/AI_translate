export const PAGES = Object.freeze({
  transcribe: {
    path: '/transcribe',
    name: 'New Transcription',
    zhName: '轉錄',
    title: 'New Transcription',
    description: 'Configure global settings, upload files, and start transcription',
  },
  result: {
    path: '/result',
    name: 'Result Viewer',
    title: 'Transcription Results',
    description: 'Browse and download your transcription results grouped by date.',
  },
  tasks: {
    path: '/tasks',
    name: 'Tasks',
    zhName: '任務',
    title: 'Tasks',
    description: 'Track your transcription tasks status, retrieve completed results',
  },
  history: {
    path: '/history',
    name: 'History',
    zhName: '歷史紀錄',
    title: 'Transcription History',
    description: 'Browse and manage all your past transcription jobs',
  },
  billing: {
    path: '/billing',
    title: 'Usage & Billing',
    description: 'Track the token consumption and costs of Gemini transcriptions',
  },
  settings: {
    path: '/settings',
    name: 'Settings',
    zhName: '設定',
    title: 'Settings',
    description: 'Manage providers, models and application preferences',
  },
  correction: {
    path: '/correction/:taskUuid',
    title: '校正',
    description: '邊聽保留音檔，邊改每個片段的文字',
  },
  meeting: {
    path: '/meetings/:meetingId',
    title: '會議',
    description: '',
  },
});

export const START_LABEL = 'Start';
