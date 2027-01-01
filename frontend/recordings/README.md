# 錄影比對

把改前、改後兩個版本照同一份操作腳本各錄一次，照步驟對齊成一頁比對頁：兩支錄影並排同步播放，每一步結束時的截圖逐像素比對，標出哪一步的畫面不同、不同在哪裡。改到畫面的 PR 用它把改動給人看（[`docs/agents/merging.md`](../../docs/agents/merging.md) 第 3 步）。

## 一次比對做了什麼

照時間順序：

1. **取出兩個版本**：改前預設是 `HEAD` 與 `origin/main` 的分岔點，改後預設是這份工作目錄（含還沒 commit 的改動）。不是工作目錄的版本用 `git worktree` 取到暫存資料夾；`package-lock.json` 和工作目錄相同時直接借用 `frontend/node_modules`，不同時在那一份執行 `npm ci`。
2. **各自建置前端**（`vite build`），兩邊同時進行。
3. **各起一個免安裝模式的 app**（[`tools/recording_app.py`](../../tools/recording_app.py)）：後端與前端都是那一版的，供應商換成照劇本回固定片段的假供應商，資料寫在暫存資料夾。
4. **照操作腳本錄影**：Playwright 的 Chromium 兩邊同時做，每一步開始前與結束後各停一下，結束時截圖（動畫直接跳到結束）。點擊等動作在影片裡會標出游標與被點的元件。
5. **對齊與比對**：每一步的長度取兩邊較長的一邊，快的一邊停在最後一格等；只有一邊有的步驟，另一邊放說明卡。兩邊都做完的步驟比對截圖。
6. **寫出結果**：比對頁、貼進 PR 的摘要，有 ffmpeg 時再轉出 MP4 與並排影片。結束時停掉 app、拿掉 worktree、刪掉暫存資料夾（按 Ctrl+C 中斷也一樣）。

在雲端容器裡一次約 35～42 秒（實測：`transcribe` 35 秒、`correction` 42 秒、#388 的示範腳本 39 秒）；改前的 `package-lock.json` 和工作目錄不同、要另外 `npm ci` 時會更久。

## 準備（第一次）

- **Node 24** 與 `frontend/` 的 `npm ci`。
- **`backend/.venv`**：和跑測試的是同一個（見根目錄 README 的「開發者指南」）。在別處時用 `--python` 指定。
- **Playwright 的 Chromium**：和瀏覽器測試共用，在 `frontend/` 執行一次 `npx playwright install chromium`。
- **ffmpeg**（可以沒有）：沒有時少了 MP4 與並排影片，比對頁改播 WebM，比對結果一樣。

## 用法

在 `frontend/` 執行：

```
用法：node recordings/compare.js --flow <操作腳本> [選項]

把改前、改後兩個版本照同一份操作腳本各錄一次，照步驟對齊成一頁比對頁。

  --flow <名稱或路徑>  操作腳本：recordings/flows/ 裡的名稱（例如 transcribe），或 .flow.js 檔的路徑
  --base <git ref>     改前的版本；預設是 HEAD 與 origin/main 的分岔點
  --head <git ref>     改後的版本；預設是這份工作目錄（含還沒 commit 的改動）
  --out <資料夾>       輸出到這裡（要是不存在或空的資料夾）；預設是系統暫存資料夾底下的新資料夾
  --python <路徑>      跑後端的 Python；預設是 backend/.venv 裡的
  --keep               留下暫存的 worktree、建置結果與 app 的資料，除錯用
  -h, --help           顯示這段說明
```

例如：

```
node recordings/compare.js --flow correction                          # 分岔點 vs. 工作目錄
node recordings/compare.js --flow transcribe --base d061ef8 --head e2806de --out ../../ait-recordings/388
```

結束碼：`0` 錄完了（不管有沒有不同）；`1` 改後那一邊有步驟失敗，或操作腳本中途出錯；`2` 沒辦法錄（命令列寫錯、建置失敗、app 起不來等）。改前那一邊失敗不算錯：改前本來就可能沒有這次要錄的功能。

內建的操作腳本（`flows/`）：

| 名稱 | 做什麼 | 改到這些畫面時用 |
| --- | --- | --- |
| `transcribe` | 選假供應商、上傳測試音檔、轉錄並等任務完成、從檔案卡下載 SRT、打開結果頁 | 轉錄頁、任務進度、檔案卡的下載、結果頁 |
| `correction` | 從結果頁打開校正頁，改一句的文字、標成已確認、只看還沒看過的片段 | 校正頁 |
| `queue` | 一次送出三個檔案，第一個在轉、後面兩個在排隊時，看轉錄頁、任務頁與歷史頁 | 排隊中的任務、任務頁與歷史頁的清單 |
| `gemini-models` | 轉錄頁選 Gemini、展開模型選單，再打開 Billing 頁的計費表；不送出任務 | Gemini 的模型清單、價格表、轉錄頁的模型選單、Billing 頁 |
| `local-device` | 轉錄頁停在預設的本機（就緒提示與裝置選單）、改選 CPU，再打開設定頁的本機卡片；偵測的是跑錄影的那台電腦 | 本機的就緒提示、裝置選單、選 CPU 時的說明、設定頁的本機卡片 |
| `retained-audio` | 轉好兩個檔案，在歷史頁刪掉一筆，再到設定頁看還保留幾個、全部刪掉 | 歷史頁的刪除、設定頁的「資料與隱私」 |

## 輸出

```
<輸出的資料夾>/
├── index.html          比對頁：直接用瀏覽器打開（file:// 也可以）
├── summary.md          步驟摘要：貼進 PR 內文的「畫面」
├── report.json         比對頁的資料：每一步的判定、時間、不同的區塊
├── before.webm / after.webm（＋ .mp4）   兩邊的錄影
├── side-by-side.mp4    並排影片：兩邊照步驟對齊、上面是版本、下面是步驟與判定
├── steps/              每一步結束時的截圖（NN-before.png、NN-after.png）；畫面不同的步驟另有 NN-diff.png
└── logs/               建置與 app 的輸出：出錯時從這裡查
```

`logs/` 裡有本機的路徑，不要貼上 GitHub 或分享出去。比對頁與摘要裡，操作腳本只寫 repo 裡的相對路徑（repo 外的只寫檔名）；步驟失敗時的錯誤訊息照原樣記下，分享前看一下有沒有本機路徑。

## 比對頁怎麼看

每一步一個判定：

| 判定 | 意思 |
| --- | --- |
| 相同 | 兩邊都做完，截圖沒有不同 |
| 不同（比例） | 兩邊都做完，截圖有不同；比例是不同的像素佔整張的多少 |
| 只有改前／只有改後 | 操作腳本把這一步標成只有一邊有（`only`） |
| 改前失敗／改後失敗 | 這一步的動作或檢查沒過，附上錯誤 |
| 沒有執行 | 前面有一步失敗，之後的步驟不做（畫面已經不是腳本預期的樣子） |

截圖的任一色版（含透明度）差超過 24 的像素算不同；不同的像素照 16×16 的格子分群，相鄰的併成一處，用紅框標出。每一步都「相同」時，結論才是「畫面都相同」，`docs/agents/merging.md` 照這個結論決定能不能直接合併。

點表格的一列或時間軸的一段會跳到那一步，`←`／`→` 換步，空白鍵播放或暫停。下面是那一步做完時兩邊的截圖，紅框圈出不同的地方；畫面不同的步驟另有差異圖（紅色是不同的像素），以及疊在同一處、按一下就切換改前與改後的大圖。

## 寫操作腳本

```js
// 重複的步驟用共用的。這份檔案放在 repo 外面時，路徑寫成 'file:///C:/…/frontend/recordings/flows/steps.js'
import { openPage, providerMenu } from './steps.js'

/** 檔案開頭寫這份腳本在做什麼、改到哪些畫面時用。 */

export const title = '從結果頁打開校正頁，改一句、標成已確認'   // 比對頁的標題

// 可以省略：假供應商回的轉錄結果，格式和 tools/recording_app.py 的 --transcript 相同
export const transcript = {
    lines: [[0.5, 2.8, 0, '大家早安。'], [3.0, 5.2, 1, '好，我先報告。']],   // [起, 迄, 說話者編號, 文字]
    speaker_probs: { S1: { S1: 0.62, S0: 0.38 } },                         // 說話者機率（#388），可以省略
    seconds: 12,                                                           // 每次轉錄花幾秒，可以省略（馬上轉完）
}

export default async function (context) {
    const { page, step, files, side, expect } = context
    await step('打開轉錄頁', async () => {
        await openPage(context, 'transcribe')
        await expect(providerMenu(context)).toBeVisible()
    })
    await step('新的篩選按鈕', async () => { /* … */ }, { only: 'after' })
}
```

- `page` 是 Playwright 的分頁，`baseURL` 指向那一邊的 app，所以網址只寫路徑。`files.audio` 是測試音檔（合成的正弦波，長度蓋過轉錄結果），`side` 是 `'before'` 或 `'after'`，`expect` 是 Playwright 的 `expect`。
- 每一步用 `step(標題, async () => { … }, 選項)` 包起來，結尾用 `expect` 等到畫面就緒：截圖在動作做完後拍，沒等到的話兩邊會拍到不同的瞬間。
- 兩邊要走一樣的步驟（標題與數量都相同），才對得起來。不要用 `side` 分岔；只有一邊有的步驟用 `only`。
- 重複的步驟（打開某一頁、選供應商、放測試音檔、按開始、等轉好、打開結果）用 [`flows/steps.js`](flows/steps.js) 的。新舊名稱都列在它的 `NAMES`，畫面上是哪一個都認得，所以改名的 PR 兩邊都跑得完。
- 選項：
  - `only: 'before' | 'after'`：只有這一邊有這一步，另一邊跳過、比對頁放說明卡。用 `only` 的腳本只對這一次改動有意義：合併之後兩邊都有這個功能，`only` 就錯了。這種腳本放在 repo 外面，用路徑指定；`flows/` 只放在任何兩個版本上都能跑的腳本。
  - `mask: (page) => [locator, …]`：截圖時蓋掉每次都不一樣的地方（例如現在時間），兩邊蓋成同樣的顏色。
- 一個動作（點擊、填字）或檢查（`expect`）最多等 15 秒；等轉錄完成這類較久的，在那個動作或檢查上另外給 `timeout`。

## 資料與隱私

- app 用假供應商與合成的測試音檔：不用任何人的錄音，不呼叫雲端供應商，也不需要 API 金鑰。
- app 的資料只寫進暫存資料夾：`tools/recording_app.py` 只接受不存在或空的資料夾，並拿掉環境變數 `DATABASE_URL`，不會碰到免安裝版的 `data/` 或 Docker 的 Postgres。
- 結束時刪掉暫存資料夾（`--keep` 時留下）。

## 限制

- 轉錄的內容是操作腳本寫死的：錄得到畫面，測不到真的模型輸出。本機轉錄的改動照 `docs/agents/merging.md` 的「需要本機 GPU 的 PR」驗證。
- 只錄 Chromium、1280×800、淺色主題。
- 在無頭的瀏覽器裡打開比對頁時，影片只會顯示第一格；要看播放用一般的瀏覽器。
