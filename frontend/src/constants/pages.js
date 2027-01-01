export const PAGES = Object.freeze({
  transcribe: {
    path: '/transcribe',
    name: '加入檔案',
    title: 'New Transcription',
    description: 'Configure global settings, upload files, and start transcription',
  },
  result: {
    path: '/result',
    name: '結果',
    title: 'Transcription Results',
    description: 'Browse and download your transcription results grouped by date.',
  },
  tasks: {
    path: '/tasks',
    name: '轉錄中',
    title: 'Tasks',
    description: 'Track your transcription tasks status, retrieve completed results',
  },
  history: {
    path: '/history',
    name: '已完成',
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
    name: '設定',
    title: 'Settings',
    description: 'Manage providers, models and application preferences',
  },
  correction: {
    path: '/correction/:taskUuid',
    name: '校正',
    title: '校正',
    description: '邊聽保留音檔，邊改每個片段的文字',
  },
  meeting: {
    path: '/meetings/:meetingId',
    name: '會議',
    title: '會議',
    description: '',
  },
});

export const START_LABEL = 'Start';
