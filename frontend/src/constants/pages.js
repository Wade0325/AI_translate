export const PAGES = Object.freeze({
  transcribe: { path: '/transcribe', name: '加入檔案', tab: 'transcribe' },
  result: { path: '/result', name: '結果', tab: 'history' },
  tasks: { path: '/tasks', name: '轉錄中', tab: 'tasks' },
  history: { path: '/history', name: '已完成', tab: 'history' },
  billing: {
    path: '/billing',
    name: 'Usage & Billing',
    tab: null,
    description: 'Track the token consumption and costs of Gemini transcriptions',
  },
  settings: { path: '/settings', name: '設定', tab: 'settings' },
  correction: { path: '/correction/:taskUuid', name: '校正', tab: 'history' },
  meeting: { path: '/meetings/:meetingId', name: '會議', tab: null },
});

export const START_LABEL = 'Start';
