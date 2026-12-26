/**
 * 前端每一頁的名稱與網址只寫在這裡：選單、路由、頁首、說明文字與連結都從這裡拿，瀏覽器測試（e2e/support/steps.js）與
 * 錄影的操作腳本（recordings/flows/steps.js）也是。改頁面的名稱、把頁面搬到別的網址，前端只改這個檔案；後端的錯誤訊息、
 * README 與免安裝版的說明自己寫著頁面的名稱（例如「請至 Settings 頁面下載」），改名時要另外找。
 *
 *   - path：網址，react-router 的路徑
 *   - name：選單上的名稱；說明文字與連結也用它
 *   - zhName：中文的說明文字與連結裡的另一種叫法，有用到的頁面才有。不帶「頁」字，由句子自己接，例如「到設定頁下載」
 *   - title、description：頁首的標題與說明
 *
 * 瀏覽器測試與操作腳本在 Node 裡直接載入這個檔案，所以這裡不 import 別的檔案。
 */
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
  // 選單沒有入口（#18），直接開網址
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
  // 從任務的「校正」進來，網址帶任務 id（utils/correction.js 的 correctionPath）；頁面的文字用中文（#347）
  correction: {
    path: '/correction/:taskUuid',
    title: '校正',
    description: '邊聽保留音檔，邊改每個片段的文字',
  },
  // 選單還沒有入口，直接開網址（#443）；沒有設定語言模型時打開只寫找不到
  meeting: {
    path: '/meetings/:meetingId',
    title: '會議',
    description: '',
  },
});

/** 轉錄頁上「開始轉錄」那顆按鈕的字；說明文字提到它時也用這個。 */
export const START_LABEL = 'Start';
