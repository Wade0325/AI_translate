<div align="center">
  <h1>🎙️ Mimiji</h1>
  <p><strong>日文、中文語音轉錄與字幕</strong></p>
  <p>給 Windows 個人使用者的語音轉錄工具：把日文與中文音檔轉成帶說話者標記與時間戳的字幕和逐字稿，預設在自己的電腦上執行（有 NVIDIA 顯卡就用顯卡，沒有就用 CPU），也可以改用 Gemini。</p>
  <p><sub>Mimiji 寫作「耳字」：用耳朵聽，變成字。</sub></p>

  ![Windows x64](https://img.shields.io/badge/Windows-x64-0078D4)
  ![License](https://img.shields.io/badge/License-Apache_2.0-blue)
</div>

---

## 📖 目錄

- [✨ 功能特色](#-功能特色)
- [💻 系統需求](#-系統需求)
- [🚀 安裝](#-安裝)
- [📘 使用教學](#-使用教學)
- [🔒 資料與隱私](#-資料與隱私)
- [🐛 回報問題](#-回報問題)
- [🚧 已知限制](#-已知限制)
- [🔧 開發者指南](#-開發者指南)
- [📝 授權](#-授權)

---

## ✨ 功能特色

### 🎯 核心能力

- **🖥️ 本機轉錄（預設）**：在自己的電腦上轉錄，音檔不離開這台電腦，也沒有 API 費用。有 NVIDIA 顯卡就用顯卡；沒有的話用 CPU，比較慢。用哪一個在轉錄頁的「裝置」選。預設的 MOSS-Transcribe-Diarize 一次完成說話者分離與轉錄，再由 Qwen3-ForcedAligner 做強制對齊並斷行。
- **👥 說話者分離**：轉錄前選說話者人數（預設照模型判斷）。結果有兩位以上的說話者時，四種輸出格式的每一行都標上說話者標記，寫成 `[S0] 文字`、`[S1] 文字`；只有一位時不標。選 1 人時整份當成同一位說話者，一律不標。本機與 Gemini 相同。在校正頁替說話者取名字之後，下載的校正後版本寫名稱，例如 `[王小明] 文字`。
- **🌏 日文與中文**：官方支援日文與中文。中文照引擎寫的字形輸出：本機轉錄寫簡體，Gemini 寫繁體；轉成台灣繁體的後處理還在開發中。
- **⏱️ 逐行時間戳**：LRC、SRT、VTT 每一行都帶時間戳（LRC 為 `[mm:ss.xx]`），TXT 只有文字；單檔任務與批次相同。
- **📦 多格式匯出**：LRC、SRT、VTT、TXT 一鍵下載，多個檔案可以打包成 ZIP。字幕照實際說話的時間顯示，並依說話者上色。
- **🗣️ 長音檔分段轉錄**：超過模型單次能處理的長度時，切在靜音處分段轉錄再接回。本機的模型不去靜音，因為剪掉靜音會讓說話者分離變差；Gemini 轉錄前剪掉長段靜音以節省 Token。本機的模型切在靜音的正中間，Gemini 切在剪掉靜音的位置；語音佔比不低於 90% 的音檔兩者都改用 Silero VAD 找，都找不到時切在正中間。
- **🕘 歷史紀錄**：轉錄結果存在你電腦上的 `data\app.db`，可以隨時回查與重新下載。

### ☁️ 選用：Gemini

也可以改用 Google Gemini 轉錄（預設 `gemini-4-hydrogen`，另有 `gemini-3.8-flash`、`gemini-3.5-flash-lite`），例如顯卡和 CPU 都用不了、本機不能用時。要自備 [Gemini API 金鑰](https://aistudio.google.com/apikey)，音檔會上傳到 Google（見[資料與隱私](#-資料與隱私)）。下面這些功能只有 Gemini 有：

| 功能 | 說明 |
|------|------|
| 📚 **批次** | 採用 Gemini Batch API，**費用為標準 API 的 50%**，適合大量檔案非同步處理 |
| 🔄 **批次恢復** | 應用程式重啟或網路中斷後，停住或失敗的批次在任務頁按「恢復」，就接著等 Gemini 的結果（無需重新上傳） |
| 📝 **提示詞** | 補充說話者是誰、要照寫的人名與專有名詞、ASMR 聲響描述等；本機的模型不支援提示詞 |
| 📄 **使用者文稿** | 已經有完整的文字稿時貼上去，Gemini 不重新轉錄，只替它補上時間戳 |
| 🔁 **暫時錯誤重試** | Gemini 回應 429／503 時只重試出錯的那一段，已經轉好的段不重送；批次只重做出錯的那一步（上傳、送出或查詢狀態），查詢狀態時斷線、沒有回應或回應其他 5xx 也重試。照回應建議的秒數等待（沒有建議時 10、20、40 秒），等待時畫面寫出幾秒後重試、第幾次；是哪一段或哪一步、Gemini 回了什麼寫在日誌。轉錄或批次送出後等到時限（15 到 20 分鐘）還沒有回應，任務標成「失敗」，不自動重送：可能已經計費 |
| 💰 **成本追蹤** | 自動計算每次任務的 Token 用量與費用（包含失敗後被重試取代的那次呼叫；任務失敗或取消時，供應商已經回應的部分照樣收費，也照記），可在計費頁（`/billing`）查詢 |

---

## 💻 系統需求

| 項目 | 需求 |
|------|------|
| 作業系統 | Windows（64 位元） |
| 本機轉錄 | 用 NVIDIA 顯卡或 CPU，在轉錄頁的「裝置」選；沒改過時，有可用的 NVIDIA 顯卡就預選顯卡，沒有就預選 CPU。沒有 NVIDIA 顯卡（例如只有 Intel 或 AMD 顯卡的筆電）也能用本機，用 CPU 轉錄 |
| 顯卡（用顯卡轉錄時） | NVIDIA 顯卡，顯卡記憶體 12 GB 以上，建議 16 GB。8–12 GB 沒有測過；低於 8 GB 可能很慢，長音檔的說話者編號也比較容易對不上，畫面會提示，但照樣能用。GTX 900 系列（Maxwell）以前的顯卡不支援；GTX 10 系列（Pascal）沒有測過。Intel 與 AMD 顯卡不支援 |
| 顯卡驅動（用顯卡轉錄時） | NVIDIA 驅動 572.61 以上：免安裝版的 PyTorch 帶的是 CUDA 12.8 Update 1，版本照 [NVIDIA 的對照表](https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/)。驅動太舊時，「裝置」選單裡的顯卡會停用，並寫出目前的版本與需要的版本 |
| 記憶體（用 CPU 轉錄時） | 約 16 GB 以上。用 CPU 轉錄比顯卡慢很多。看的是 Windows 看得到的記憶體（扣掉內顯等硬體保留的部分），不到 13 GB 時（例如 12 GB 的電腦，或內顯保留了很多記憶體的 16 GB 電腦），「裝置」選單裡的 CPU 會停用，並寫出需要多少、Windows 看得到多少。轉錄途中其他程式佔用了很多記憶體時，檔案卡下方會提示關掉一些程式，照樣轉 |
| Microsoft Visual C++ 可轉散發套件（本機轉錄） | 要裝 x64 的[最新版](https://aka.ms/vc14/vc_redist.x64.exe)（14.38 以上，[Microsoft 的說明](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)），安裝要系統管理員權限。用顯卡和用 CPU 轉錄都要；沒裝或太舊時，黑色視窗在下載執行環境之前會提醒，轉錄頁也會寫出下載網址。只用 Gemini 的話可以不裝 |
| 顯卡（Gemini） | 不需要，但要自備 Gemini API 金鑰 |
| 磁碟空間 | 首次啟動下載約 3.5 GB 的執行環境，全部放在解壓資料夾裡，不另外佔用 C 槽。安裝時最多約佔 11.7 GB（其中約 3.5 GB 是暫存在 `runtime\downloads\` 的 PyTorch 安裝檔），裝好後自動刪掉安裝檔、執行時用不到的 PyTorch 靜態庫（約 2.8 GB）與 uv 的下載快取（`runtime\uv-cache\`），剩約 5.4 GB。下載快取和裝好的套件共用同一份檔案、不另外佔空間；解壓資料夾所在的磁碟不支援硬連結時（例如 exFAT 格式的隨身碟），安裝期間會另外多佔約 8 GB，裝好後一樣刪掉。本機的模型權重約 3.7 GB |
| 網路 | 首次啟動與下載模型權重時需要；用 Gemini 轉錄時也需要 |

---

## 🚀 安裝

Mimiji 只發布 Windows 免安裝版：下載 zip、解壓縮就能用。本機轉錄另外需要 Microsoft Visual C++ 可轉散發套件（見[系統需求](#-系統需求)）。

1. 到 [**Releases**](https://github.com/Wade0325/AI_translate/releases) 下載標 **Latest** 的正式版裡的 `Mimiji-v<版本號>-win64.zip`，例如 `Mimiji-v0.2.1.315-win64.zip`。標 **Pre-release** 的是還在測試中的版本（標題寫「測試中」），想幫忙測試再下載；還沒有正式版時，下載最新的 Pre-release。標題寫「未通過，請勿使用」的不要下載。
2. 解壓到任意位置（建議路徑不含中文與空白）。
3. 雙擊 **`Mimiji.exe`**，會開一個黑色視窗。
   - 首次啟動會自動下載執行環境（約 3.5 GB，含 PyTorch），視網速需要數分鐘到數十分鐘；中斷後重新執行，會從中斷的地方接著下載。沒有 NVIDIA 顯卡的電腦也一樣會下載這些（用 CPU 轉錄也要用），只用 Gemini 時其中大部分用不到。
   - 沒裝 Microsoft Visual C++ 可轉散發套件（或版本太舊）時，下載執行環境之前會先提醒並給下載網址；用顯卡和用 CPU 轉錄都要裝，只用 Gemini 的話可以不裝。趁下載時裝好就不必重新開啟；下載完還沒裝，會再提醒一次。
   - 就緒後自動開啟瀏覽器。網址以黑色視窗顯示的為準，後面帶著版本號，例如 `http://127.0.0.1:8000/?v=v0.2.1.315`；8000 埠被占用時會改用其他埠。
   - 關閉黑色視窗就停止程式。再雙擊一次 `Mimiji.exe` 不會啟動第二個，而是打開已經在跑的那個網址。
   - 出錯時黑色視窗會停住，寫出原因、下一步與日誌檔所在的資料夾，按任意鍵才關。
4. 到 **Settings** 頁的 **Local Models (本機模型)** 卡片按「下載模型權重」（預設模型約 3.7 GB）；沒有 NVIDIA 顯卡也能下載，用 CPU 轉錄。下載完成後，就能在 **New Transcription** 頁用本機轉錄。
5. 轉錄頁選本機時，模型旁邊的「裝置」列出這台電腦的顯卡與 CPU。用不了的也列出來，但停用並寫出原因與怎麼修：NVIDIA 顯卡驅動太舊、CUDA 初始化失敗、目前的 PyTorch 不支援這張顯卡、Intel 或 AMD 顯卡（本機只能用 NVIDIA 顯卡），或記憶體不夠用 CPU。沒有能用的顯卡時預選 CPU。
   - 照著更新驅動、安裝缺少的套件之後，關掉黑色視窗、重新開啟 `Mimiji.exe` 才會重新偵測；沒改過「裝置」的話，顯卡修好之後會自動回到顯卡。
   - 顯卡和 CPU 都用不了時（例如 PyTorch 載入失敗：沒裝 Microsoft Visual C++ 可轉散發套件，或版本太舊；或沒有可用的 NVIDIA 顯卡、記憶體也不夠用 CPU），本機不能用：轉錄頁與 Settings 頁的本機卡片會寫出原因與下一步，要下載的網址可以直接點。也可以按「改用 Gemini」，再到 Settings 頁的 Gemini 卡片填入 [Gemini API 金鑰](https://aistudio.google.com/apikey)。Gemini 會把音檔上傳到 Google。

> 所有資料（資料庫、模型權重）都在解壓資料夾的 `data\` 內；升級新版時把舊版 `data\` 複製過來即可保留紀錄。哪些是個人資料、怎麼清掉，見[資料與隱私](#-資料與隱私)。
>
> 從舊版升級：先關掉瀏覽器裡還開著的 Mimiji 分頁，再啟動新版。
>
> 程式不會自己檢查或下載更新。目前的版本號在 Settings 頁的 About 卡片，新版本請到 [Releases](https://github.com/Wade0325/AI_translate/releases) 下載；想在新版發布時收到通知，可以在 GitHub 上對這個專案按 **Watch**，選 **Custom** 裡的 **Releases**。

---

## 📘 使用教學

### 步驟 1️⃣ — 準備供應商

供應商分**本機**與 **Gemini** 兩個，預設用本機。設定都在左側選單的 **Settings** 頁。

- **本機（預設）**：
  1. **Local Models (本機模型)** 卡片列出這台電腦的裝置（顯卡與 CPU）、預設用哪一個，以及模型權重的狀態。按「下載模型權重」下載本機轉錄所需的三項（MOSS、強制對齊器，以及分段轉錄時對齊說話者編號、照所選人數收斂說話者用的 CAM++）。下載中斷時已下載的部分會保留，重新下載會接著下載。沒有 NVIDIA 顯卡也能下載、用 CPU 轉錄；顯卡和 CPU 都用不了時，下載按鈕會停用。
  2. 本機不需要 API 金鑰，卡片上沒有金鑰欄位。本機卡片的 **Test Connection** 會檢查預設的裝置與模型權重是否就緒，並寫出會用哪個裝置。
- **Gemini（選用）**：
  1. 在 **Gemini** 卡片貼上你的 [Gemini API 金鑰](https://aistudio.google.com/apikey) 並按 **Save**。只有一個金鑰欄位，清空後儲存就是刪掉金鑰。
  2. Gemini 的卡片與轉錄頁選 Gemini 時，會說明音檔會上傳到 Google、Google 怎麼使用，並連到條款原文，見[資料與隱私](#-資料與隱私)。

模型在轉錄頁選，設定頁沒有預設模型的欄位；轉錄頁會記住你上次選的供應商與模型。

### 步驟 2️⃣ — 上傳並設定轉錄參數

進入 **New Transcription** 頁面：

1. **選擇供應商與模型**：先選供應商（本機／Gemini），模型選單只列這個供應商的模型。下次開頁會沿用這次的選擇（記在瀏覽器裡，只有供應商與模型的名稱）。「測試 API」測的是這裡選的模型（本機連同選的裝置）；「編輯 API」只在選 Gemini 時出現，本機不需要金鑰。
   - **裝置（本機）**：選本機時，模型旁邊的「裝置」選這個任務用哪張顯卡或 CPU，用不了的停用並寫出原因。沒改過時照這台電腦偵測的結果預選：有可用的 NVIDIA 顯卡就選顯卡記憶體最大的那張，沒有就選 CPU。改選過才記住（記在瀏覽器裡）；記住的裝置用不了時（例如換了顯卡），改回偵測的結果。選 CPU 時畫面會寫出比顯卡慢很多；正在用電池時另外建議接上電源，接上之後這句自己消失。
2. **上傳檔案**：拖曳或點擊上傳音檔或影片。音檔支援 MP3、WAV、M4A、FLAC、AAC、AMR、3GA、OGG、OPUS、QTA；後面六種是手機錄音常見的格式，上傳時先在這台電腦轉成 FLAC，之後的轉錄、校正與保留音檔都用這份 FLAC，上傳的原檔不保留。影片支援 MP4、MOV、MKV、WebM、AVI、WMV、M4V、3GP、MPG、MPEG，上傳時先在這台電腦抽出聲音，之後只轉錄聲音，影片本身不保留、也不會送到 Gemini。單檔最大 2 GB，放得下 2 小時的 WAV。可以一次加入多個檔案，每個檔案各是一個任務。
3. **選擇來源語言**：預設是 Auto Detect，由模型自己判斷音檔的語言；下次開頁會沿用上次的選擇（記在瀏覽器裡），個別檔案也可以在每檔設定裡另外選。選單最上面是 Auto Detect，下面分兩組。「官方支援」是日文與中文（繁體）；「未驗證」的語言（英文、韓文等）可以選，但轉錄品質沒有經過驗證，選了之後選單與檔案卡都會標「（未驗證）」。中文的轉錄結果一律是台灣繁體的字形與用詞：講者說「軟件」也寫成「軟體」。用詞是照字典自動換的，偶爾會換錯（例如「我支持你」寫成「我支援你」），校正時請留意；結果看得出是日文時，選了中文或 Auto Detect 也不轉，日文漢字不會被改。
4. **（選填）Speakers（說話者人數）**：選音檔裡有幾位說話者，預設 Auto（照模型判斷），也可以選 1 到 8 人；超過 8 人請選 Auto。下次開頁會沿用上次的選擇（記在瀏覽器裡），個別檔案也可以在每檔設定裡另外選。人數是轉錄時用的：轉錄完只能在校正頁切換「整份當成同一位說話者」（見步驟 5 的「校正」），要讓模型照別的人數分請重新轉錄。
   - **Auto 與 2 到 8 人**：結果有兩位以上的說話者時，LRC、SRT、VTT、TXT 每一行都帶說話者標記（`[S0]`、`[S1]`）；結果只有一位時不帶。Gemini 選 Auto 時會被要求有多位說話者才標，選 2 到 8 人時提示詞寫明整份音檔有幾位。本機的模型不能指定人數，照樣自己分；選 2 到 8 人、分出的說話者比所選多時，轉錄完再照聲音收斂到所選人數：說話合計不到 10 秒的先併進說最多話的那位，再把聲音最像的兩位併成一位，直到剩下所選人數。兩位聲音不夠像、或同時說過話時不併，結果可能仍比所選多；分出的比所選少時也不會拆開。選了 2 到 8 人、結果的人數卻不同時，結果頁的檔案卡會多一行提醒（例如「選了 2 人，結果有 3 位說話者」），轉錄照樣完成。
   - **1 人**：整份音檔當成同一位說話者，四種輸出格式都不帶說話者標記，適合 ASMR、朗讀這類只有一個人說話的音檔。本機照樣分離說話者並存下說話者編號，只是輸出不標；Gemini 不會被要求標出說話者，自己標了也不輸出。
   - 字幕沒有標記時，所有行都算同一位說話者，不會重疊，也不上色。模型可能把一個人誤分成兩位，這時選 Auto 的單人音檔也會出現說話者標記；確定只有一個人說話時請選 1 人。v0.1 轉錄的任務照當時的 Multi-Speaker 開關，下載結果不變：開著的一律帶說話者標記，關著的不帶。
5. **（選填）提示詞**：只有 Gemini 支援，選本機的模型時提示詞欄位會停用並註明原因。轉錄頁填的提示詞是補充說明，例如說話者是誰、人名照寫，送出時空一行接在提示詞範本後面；範本裡要求 LRC 格式與時間戳的指示一定會送出。全域的提示詞會送給每個沒有個別設定提示詞的檔案，不必按 Apply to All；個別檔案可以在每檔設定改用自己的，清空就回到跟著全域。都沒填時只送提示詞範本。提示詞範本是設定頁各供應商的 Prompt Template 欄位存的（轉錄頁的「編輯參數」也能改，會帶出目前的範本，沒存過就是系統內建的），想整份改寫就改那裡，並保留要求 LRC 格式與時間戳的指示，否則轉錄會失敗。範本裡的 `{source_lang}` 送出時換成語言名稱（例如「日文」）；選 Auto Detect 時換成空白，不寫語言，由模型自己判斷，所以自己寫範本時，`{source_lang}` 拿掉之後句子也要通順（例如「請將以下{source_lang}音檔」）。
6. **（選填）使用者文稿**：已經有這個音檔的完整文字稿（例如台本、講稿）時，按檔案卡的「附加使用者文稿」圖示貼上，Gemini 就不重新轉錄，只替文稿補上時間戳，文字照文稿寫出。只有 Gemini 的標準與 Flex 支援；選本機的模型或批次時沒有這個圖示，已經附加的會標成不會帶上。附了使用者文稿時不用提示詞範本，補充說明照樣送出，說話者人數一樣寫進提示詞（選 1 人時不要求標出說話者）。音檔整段一次送出、不分段轉錄，去掉靜音之後要在 15 分鐘以內；更長的任務會失敗並寫明原因，音檔不會上傳，請先把音檔和文稿切短。文稿和音檔一起送到 Google，不存進資料庫。

### 步驟 3️⃣ — 開始轉錄

- 按 **Start** 開始轉錄，畫面即時顯示每個檔案的進度。
- 任務送出之後和伺服器的連線中斷時（例如關掉了免安裝版的黑色視窗），檔案卡會寫「重新連線中」，畫面自動接回任務：任務還在跑就接著顯示進度，斷線期間做完的照樣顯示結果。連不上伺服器時，重新開啟應用程式，畫面會自己接回；應用程式關閉時還在排隊或轉錄到一半的任務沒有做完，檔案卡標成失敗，**History** 也留著這一筆，重新轉錄即可。
- **處理模式**預設是「標準」，結果直接回到轉錄頁。只有 Gemini 的模型支援 Flex 與批次，選本機的模型時這兩個選項會停用並註明原因，已經選了的會退回標準。
- **批次（Gemini）**：改選「批次（50% 費用．非同步）」後送出，可關閉視窗稍後在 **Tasks** 頁面查看。批次還在等 Gemini 的結果時關掉應用程式（例如關掉免安裝版的黑色視窗），重新開啟後任務頁會把它標成「已中斷」；等結果時網路斷了、Gemini 沒有回應或暫時出錯，重試幾次還是不行，批次會標成「失敗」。兩種都按「恢復」接著等，不必重新上傳（要先在 Settings 設定 Gemini 的 API 金鑰）。還在上傳時就關掉的批次沒有送出給 Gemini，重新開啟後標成「失敗」，要重新送出。批次還在前處理與上傳、還沒送出給 Gemini 時和伺服器的連線中斷，檔案卡一樣寫「重新連線中」並自動接回這一批：還在上傳就接著顯示進度，已經送出給 Gemini 就改成等待批次結果，到 **Tasks** 頁面查看；伺服器上沒有這個批次時（送出時連線就斷了，或應用程式關了），檔案卡標成「任務沒有送出」，要重新送出。失敗的批次在任務頁留 24 小時。

> 💡 **省錢技巧**：用 Gemini 轉錄不急的大量檔案時，請選「批次」，費用直接 5 折。

### 步驟 4️⃣ — 檢視與下載結果

到 **Result Viewer** 頁面：

- 預覽逐字稿與時間戳。
- 下載 `.lrc` / `.srt` / `.vtt` / `.txt`（多個檔案可以用 **Download All** 打包成 ZIP）。
  - 檔名沿用音檔的檔名：`interview.mp3` 的 SRT 是 `interview.srt`。ZIP 裡主檔名相同的音檔保留原本的副檔名來區分（`a.mp3.srt`、`a.wav.srt`），同一個檔名上傳兩次時加編號（`a.srt`、`a (2).srt`），解壓縮時不會互相覆蓋。
  - 以批次模式完成的檔案，在 **Tasks** 頁面取回結果之後也能在這裡下載。送出時連線中斷過的檔案可能不行，批次裡轉錄失敗的檔案也沒有結果可以下載：按下載會提示到 **History** 頁面，打包時也不放進 ZIP，訊息會列出沒打包的檔案。
  - 下載的內容每次都向 Mimiji 拿校正後版本：任務在校正頁改過之後，從這裡下載的就是改好的內容，不是剛轉錄完時的結果。任務已經在 **History** 刪掉時，下載會說明原因。
- SRT／VTT 的字幕照實際說話的時間顯示：帶說話者標記時，另一位說話者插話，兩行字幕會同時出現，靠行首的說話者標記分辨；同一位說話者的字幕不重疊。每一行至少顯示 0.8 秒，同一位說話者緊接著說下一句時例外。部分字幕編輯器會把重疊的字幕標成錯誤，原因見 [ADR-0008](docs/adr/0008-subtitles-follow-speech-and-may-overlap.md)。
- SRT／VTT 的字幕依說話者上色：S0 白色、S1 黃、S2 青、S3 綠，第 5 位說話者起從白色重新輪；沒有說話者標記的行不上色。取了名字的說話者照他的說話者編號上色，字幕的重疊也照編號算，和沒取名字時一樣。SRT 的顏色調柔過，在 VLC、mpv 與 PotPlayer 看得到。VTT 用 WebVTT 規格內建的顏色名（yellow、cyan、lime），是純色：VLC 與 PotPlayer 看得到；Chrome 與 mpv 不認得這些顏色名，照樣顯示白字（實測 VLC 3.0.20、PotPlayer 26.10.21、Chromium 153 與 mpv 0.37）。VTT 不在檔頭寫 STYLE 區塊，因為用 ffmpeg 7.0 之前版本解碼的播放器遇到它，整份字幕都不顯示。LRC、TXT 不上色。
- 一則字幕超過兩行的量（日文 26 個、其他語言 32 個全形字寬，半形字算半個）時，SRT／VTT 照逐字時間拆成數則，優先切在「、」「，」之後；只有本機的轉錄有逐字時間，Gemini 的結果不拆。LRC、TXT 保持一句一行。
- 檔案卡或結果卡寫著「從 mm:ss 起可能沒有轉錄到」時，轉錄結果在那之後可能少了一段：最後一句之後扣掉靜音還有一分鐘以上的聲音，模型卻沒有輸出，例如模型提早停止了輸出。本機的模型知道自己的輸出被截斷時（例如說話很密，用完了一次能輸出的量），之後只要還有聲音就算，不等到一分鐘。任務照樣完成，已經轉出的部分照樣可以下載；**Tasks** 與 **History** 頁面也寫在檔名下面，批次取回的結果也一樣。長音檔分段轉錄時，某一段整段都沒有轉出內容（例如錄影開頭的測試音），起點就是那一段的開頭，後面的段照樣轉錄；只有靜音的段沒有內容，不會提示。只看音量判斷有沒有聲音，片尾音樂、測試音與環境音也算，所以請先聽一下那一段：只是音樂或環境音就不必理會，有說話的話，可以把那一段剪成另一個檔案再轉錄。

### 步驟 5️⃣ — 追蹤紀錄與費用

- **History**：列出所有完成的任務，可重新下載轉錄結果。還在排隊或處理中的任務也列在這裡，單檔任務結束之後才能刪除。成功率是「完成 ÷（完成＋失敗）」，還沒結束與已取消的任務不算在內。下載預設給校正後版本；有校正的任務，下載選單另外有一組「原始轉錄」，檔名多一段 `.original`（例如 `會議.srt` 是校正後版本、`會議.original.srt` 是原始轉錄），放在同一個資料夾不會搞混。沒有校正的任務，選單和以前一樣只有四種格式。有校正的任務在檔名旁邊標「有校正」；刪除它時，確認的文字會提醒這個任務的校正會一起刪掉。
- **校正**：History 那一列的鉛筆圖示，或 Result Viewer 檔案卡上的「校正」，打開那個任務的校正頁，邊聽保留音檔邊改每個片段的文字。播放時正在唸的片段會反白並跟著捲動，自己捲走時不會被拉回去，按「回到正在播放的片段」再跟上；點片段的時間從那裡播，本機的任務還會標出正在唸的字，點一個字就從那個字開始播（Gemini 的結果沒有逐字時間，只標片段）。播放速度可選 0.75 到 2 倍。保留音檔已經刪掉時不能播放，文字照樣可以校正。已完成、有片段的任務才能校正（直接呼叫 API 送出的轉錄並翻譯的任務不能）。
  - **改文字**：點片段的文字就能改，游標停在點的地方（點的是一個字時，也從那個字開始播）。按 Enter 或點到別處就存，按 Esc 放棄這次輸入；用輸入法選字時按的 Enter 不算存檔。打字時按 Tab 播放或暫停、Shift+Tab 倒退 3 秒，手不必離開鍵盤；空白鍵與方向鍵照常是打字用的。文字照你打的字存，不會再轉成台灣繁體。
  - **沒有存檔鈕**：每一次修改都馬上存，片段旁邊寫「存檔中」、「已存」，存不進去時寫原因、留著你打的字，可以重試。存完會出現幾秒的「已存檔，復原」，按下去就收回這一次。關掉頁面不會丟掉已經存的修改。
  - **刪掉與還原**：把文字清空再存，或按片段右邊的垃圾桶，就刪掉這個片段；刪掉的片段留在原位、淡化並加上刪除線，按「還原」就回來（改過再刪的，回到改過的文字）。刪掉的片段不會出現在下載的校正後版本裡。
  - **改說話者**：點片段的說話者，可以改成這個任務現有的另一位，或「新的說話者」（取這個任務還沒用過的下一個編號）；模型把兩個人併成同一位時，這樣就拆得開。同一位說話者的片段不只一個時，選單另外有「全部換成」：一次把這位說話者的所有片段（刪掉的也算）換成另一位，做完出現「已把 N 個片段換成 S0，復原」，按下去整批收回。沒有說話者的片段寫「未指定」，也能一次全部指定給某一位。
  - **替說話者取名字**：點片段的說話者，選單最上面是「替 S0 取名字」，打上名字按 Enter 就存好；這位說話者的每一列一起換成名稱，下載的校正後版本也只把說話者標記裡的編號換成名稱，S0 取了名字、S1 沒有時寫成 `[王小明] 今天先看進度。`、`[S1] 好。`，四種格式都一樣。原始轉錄照舊寫編號。名稱只用在這個任務，不會帶到別的任務；最長 30 個字，不能有方括號（`[`、`]`），也不能寫成 S 加數字（會和沒取名字的說話者分不出來）或時間（例如 `00:05.00`，LRC 的播放器會把它當成時間戳）。同一個任務裡兩位說話者不能取同一個名稱（英文不分大小寫，全形與半形算一樣），被擋下時會寫出是哪一位已經用了；兩個編號其實是同一個人時，用上面的「全部換成」把他們併成一位。一位說話者的片段全部換給別人之後，他的名稱就沒有地方顯示了，替別人取同一個名稱時不擋，名稱直接移過去。要拿掉名稱時，選「改 S0 的名字」清空再存，就回到顯示編號。取名字、改名字、清掉名字都算一次修改，存完出現「復原」。下載不帶說話者標記時（整份當成同一位說話者，或校正後只剩一位說話者），名稱也不寫。
  - **整份當成同一位說話者**：校正頁上方的「說話者」可以切換「整份當成同一位」或「照模型分出的說話者顯示」。整份當成同一位時，頁面不顯示說話者，下載也不帶說話者標記，和轉錄時選 1 人相同；切到另一邊，本機的任務看得到模型當初分的說話者（選 1 人或 v0.1 的 Multi-Speaker 關著時轉錄的任務也一樣；選 2 到 8 人、轉錄時收斂過的任務是收斂後的說話者），下載照 Auto 的規則，被下載的版本裡有兩位以上的說話者才帶標記；Gemini 當初沒有分說話者的任務則是「未指定」，要自己指定。這是任務的設定，不算校正，也不會重新轉錄。轉錄時選了 2 到 8 人、校正後的說話者人數卻不同時，校正頁上方也有一行提醒。
  - **原始轉錄留著，每一版都回得去**：改過的片段旁邊有「校正過」，點開是這個片段的歷程：每一次修改是什麼時候改的、改了文字還是說話者、改前與改後，最上面是最新的一次，最下面是原始轉錄。每一版都有「回到這一版」，原始轉錄也有（現在已經是那一版時不能按）；回去也算一次修改，之前的每一版都還在，所以回去之後還能再回來。改回原樣或刪掉的片段，按「歷程」一樣看得到。校正頁上方的「下載」預設給校正後版本，另有原始轉錄。
  - **整批復原**：一次改了很多個片段的修改，在歷程裡標成整批操作，寫明一共改了幾個片段，按「整批復原」一次改回去。之後又親手改過的片段不會被蓋掉：它們會略過，頁面上方會寫出略過了幾個。整批復原本身也算一次修改，改完一樣可以馬上復原。
  - **尋找與全部取代**：同一個詞整份都錯（例如人名）時，在校正頁按 Ctrl+F 或上方的「尋找」，打開頁面自己的尋找列（片段列表只畫看得到的部分，瀏覽器內建的尋找找不到其他片段）。找的是校正後版本的文字，英文不分大小寫，全形與半形當成不同的字，不支援正規表示式，刪掉的片段不找。尋找列寫出符合的片段數，在尋找框按 Enter、Shift+Enter，或按尋找列的上下箭頭，在符合的片段之間跳，符合的字會標出來。在「取代為」填上新的文字再按「全部取代」，會先寫明會改到幾個片段、一共幾處，確認之後才改；取代成空的時，變成空的片段等於刪掉（可以還原）。全部取代算一次修改，做完出現「復原」，可以整批收回。
  - **確認狀態**：每個片段右邊有「已確認」（勾）與「待查」（旗子）兩個按鈕，標出聽過、確定沒問題的片段，或之後要再查的片段；再按一次是取消。確認狀態和校正是兩回事：校正過的片段不會自動變成已確認，標確認狀態也不會出現在歷程或「已存檔，復原」裡。頁面上方寫「已確認或校正過」的片段數／全部的片段數。
  - **只看待查的、只看還沒看過的**：片段列表上方可以只看待查的，或只看還沒看過的（沒有確認狀態、也沒有校正過）。選了之後才改了狀態的片段不會在眼前消失，要重新篩選就再選一次。
  - **只看說話者不確定的**（本機的 MOSS 轉錄的任務）：模型寫每個片段的說話者時，會算出它覺得是這位說話者的機率；機率低的片段標「說話者不確定」。片段列表上方可以只看說話者不確定、還沒看過的片段，先聽這幾句：說話者對就按 V，不對就點說話者改，標了或改了之後就不再標。模型很有把握卻標錯的片段不會標出來，要確定每一句的說話者都對，還是得整份聽過。Gemini 與加上這項功能之前轉錄的任務沒有這個機率，不會出現這個篩選；整份當成同一位說話者時也不會。
  - **其餘全部標成已確認**：把還沒有確認狀態的片段一次標成已確認，已經標成待查的不動；按下去之前先問一次，寫明會標幾個。做完幾秒內可以按「復原」，只清掉那一次標的片段，在這之間改成待查的不動。
  - **只用鍵盤校正**：不在打字時，空白鍵播放或暫停、↑ ↓ 換到上一個或下一個片段（播放跳到它的開頭）、← → 倒退或前進 3 秒、Enter 開始改目前這個片段、V 標成已確認並換到下一個片段、F 標成待查並換到下一個片段、R 從頭重播目前這個片段。目前這個片段有外框，點一列也會換過去；它不跟著播放走，一路聽下去、聽完一段才按 V 時，標的是剛聽完的那一段。全部的快捷鍵列在片段列表右上的「快捷鍵」裡。
- **計費（Gemini）**：只對 Gemini 有意義，側欄沒有入口，要對帳時直接開 `/billing`。依日期、模型查詢 Token 用量與成本；失敗與取消的任務已經用掉的 Token 與費用也算在內，檔案數只算完成的。
- 轉錄頁的費用估算只在選 Gemini 時出現；選本機時只顯示檔案數與大小。

---

## 🔒 資料與隱私

app 不收集任何遙測，也不自動回報錯誤（[ADR-0005](docs/adr/0005-no-telemetry.md)）。選本機轉錄時，音檔不會離開你的電腦。Settings 頁的「資料與隱私」卡片列出下面這些資訊。

- **保留音檔**：
  - 轉錄結束後，不論成功、失敗或取消，音檔都會留在 `data\audio_store`，日後校正時可以重聽。
  - 預設留 30 天，從上傳時算起；校正過或標過確認狀態的任務，從最後一次校正或標確認狀態起算；app 關閉時還沒做完的任務，從記成失敗的時候起算。超過的在下次開啟 app 時刪除。
  - 卡片顯示目前留了幾個、多大，按「立即刪除全部保留音檔」就全部刪掉，校正過的任務的也一樣。轉錄結果與紀錄不受影響。
  - 在歷史頁刪掉一筆紀錄時，也會刪掉它的保留音檔，和還在 `temp_uploads` 裡的音檔。正在播放而刪不掉的保留音檔，下次刪紀錄或開啟 app 時再刪。
  - 要改天數或關掉保留，在 `.env` 加一行 `AUDIO_RETENTION_DAYS=天數`（0 是不自動刪除）或 `RETAIN_AUDIO=false`，再重新開啟 app。免安裝版的 `.env` 放在 `data\` 裡。
- **選 Gemini 時**：
  - 音檔、提示詞與使用者文稿會上傳到 Google。
  - 金鑰所屬的專案沒有啟用計費時（免費層），Google 可能拿這些內容改善產品，也可能由人工審閱；條款要求不要送出敏感或個人資訊。
  - Settings 的 Gemini 卡片與轉錄頁都有這段說明，並連到 [Gemini API 條款](https://ai.google.dev/gemini-api/terms)。條款常改，以原文為準。
  - 滿 18 歲才能用，並照 [Google 的條款](https://ai.google.dev/gemini-api/terms)使用。
  - 任務結束後，app 會刪掉傳到 Google 的音檔。批次等結果時停下來（關掉 app，或連不上 Gemini、Gemini 沒有回應或回應錯誤而放棄），音檔會留在 Google，要靠它才拿得回結果。留下的和沒有刪到的（例如單檔任務轉到一半關掉 app），Google 會在上傳 48 小時後自動刪除。
  - 分段轉錄的長音檔（去掉靜音之後超過 15 分鐘）要對齊各段的說話者編號時，電腦上還沒有說話者嵌入（CAM++）的權重就先從 Hugging Face 下載，約 30 MB，存在 `models`，轉錄頁的狀態會寫明。只下載權重，不送出音檔或轉錄內容；聲音特徵在你的電腦上計算。
- **資料放在哪**：免安裝版的所有資料都在解壓資料夾的 `data\`。
  - `app.db`：任務紀錄、轉錄結果、Gemini 任務送出的提示詞（不含使用者文稿）與 API 金鑰
  - `audio_store`：保留音檔
  - `temp_uploads`：還沒轉錄完的音檔，和轉錄途中從它做出來的暫存檔。任務結束時清掉；沒清到的（例如中途關掉 app），下次開啟 app 時清掉。等結果的批次，音檔留到拿到結果
  - `vad_artifacts`：去靜音與切點預覽留下的音檔
  - `logs`：日誌檔，見下一項
  - `models`：本機模型的權重
- **日誌檔**：免安裝版把 app 的執行紀錄寫進 `data\logs`。
  - 每天一個檔（`app-年-月-日.log`），留最近 7 天；更早的在開啟 app 或跨日時刪除。啟動器（黑色視窗）自己的訊息另外寫在 `launcher-年-月-日.log`，一樣留 7 天。
  - 回報問題時，附上出問題那天的檔案（見下一節[回報問題](#-回報問題)）；啟動時就出錯的話，兩個檔都附上。
  - 日誌檔不寫原檔名、提示詞與轉錄內容：上傳的音檔在電腦上改用隨機名稱，路徑裡的使用者資料夾寫成 `~`；啟動器的日誌另外把路徑裡和帳號名稱相同的那一層寫成 `%USERNAME%`。附上之前也可以先打開看一遍。
- **診斷資訊**：回報問題時，在 Settings 頁的 About 卡片按「複製診斷資訊」，貼進 Issue。
  - 內容是版本、執行模式、作業系統、Python 與主要套件的版本、NVIDIA 驅動、這台電腦的裝置（顯卡與 CPU；用不了的寫原因，以及 PyTorch 回報的錯誤）與預設用哪一個、本機模型權重有沒有下載、ffmpeg，以及 data 資料夾所在磁碟的剩餘空間。
  - 不含原檔名、提示詞、轉錄內容、API 金鑰、路徑（PyTorch 的錯誤裡的路徑只留檔名）、電腦名稱與使用者名稱。按下後畫面會顯示複製了什麼，app 自己不會送出。
- **清掉個人資料**：
  - app 裡還沒有「清除所有資料」與「匯出所有資料」。
  - 要清掉個人資料，先關掉 app，再刪掉 `models` 以外的項目；刪掉 `models` 就要重新下載權重。
  - 換電腦時，把整個 `data\` 複製過去。

---

## 🐛 回報問題

app 不會自動回報錯誤，問題與建議都請到 GitHub [開一個 Issue](https://github.com/Wade0325/AI_translate/issues/new/choose)（要先登入 GitHub 帳號）；Settings 頁的 About 卡片也有連結。開 Issue 時選一個範本：

- **Bug 回報**：當機、錯誤訊息、按了沒反應、下載的檔案打不開。
- **轉錄品質**：錯字、漏掉或多出內容、說話者分錯、時間不準、出現簡體字。
- **功能建議**：想要新功能，或希望現有的功能改得更好用。

Issue 是公開的，任何人都看得到：

- 不要貼轉錄結果的內容（字幕、逐字稿），也不要附私人錄音，或看得到轉錄內容與檔名的截圖。
- 不要貼 API 金鑰。
- 回報 Bug 時，在 Settings 頁的 About 卡片按「複製診斷資訊」貼進 Issue（見上一節的「診斷資訊」）。日誌檔的位置見上一節的「日誌檔」，附上之前可以先打開看一遍。
- 任務失敗時，轉錄頁的檔案卡寫出原因與下一步，最下面一行是錯誤碼與細節（Tasks、History 頁滑過失敗原因也看得到）。回報時按那一行旁邊的複製圖示，連同錯誤碼一起貼進 Issue；細節是供應商或程式回報的原文，貼之前先看一遍。

---

## 🚧 已知限制

目前還在公開測試期（版本號開頭是 0），下面這些還沒做，之後的版本處理：

- **長音檔的說話者編號**：本機一次能處理的長度，用顯卡時約 70 分鐘（顯卡記憶體較小時更短），用 CPU 時固定 5 分鐘；更長的音檔分段轉錄，每一段各自分離說話者，合併時再用說話者嵌入（CAM++，比對每位說話者的聲音特徵）把同一個人配成同一個說話者編號。聲音相近的兩個人可能被配成同一個編號；在某一段只說了一兩句短話的人，可能在那一段拿到新的編號。說話者嵌入用不了時（例如它的模型權重壞了），後面的段的人一律換成新的編號，不和前一段的人共用。Gemini 的音檔去掉靜音之後超過 15 分鐘時也分段轉錄，每一段是分開的請求，Gemini 看不到前一段，同一個人在不同段可能被標成不同的說話者，合併時一樣用說話者嵌入對齊。Gemini 的片段多半只寫開始時間，取聲音特徵時以下一個片段的開始當結束，Gemini 寫的時間不準時比較容易配錯。只用 Gemini、沒下載過本機模型時，第一次對齊會先下載說話者嵌入的權重（見[資料與隱私](#-資料與隱私)）；說話者嵌入用不了時（例如下載不到權重，或 PyTorch 載入失敗），後面的段一樣換成新的編號。
- **長音檔的接續**：本機的模型轉長音檔時，可能輸出約 16k token 就自己停下（實測日文 ASMR 約 50 分鐘、中文對話約 45 分鐘；朗讀的音檔 61 分鐘也可能一次轉完）。說話很密的錄音（例如多人快速對答的議會質詢）也可能在結尾之前用完一次能輸出的量。停下之後還有聲音時，app 會從停下的地方往前約 2 分鐘再轉錄一次並接回，一段最多接續 4 次；重疊的部分用來去掉重複的句子、對上說話者編號。接續的那一段是另外做說話者分離的，可能把同一個人分成兩位（例如語氣變了）；換了語氣之後在重疊的那 2 分鐘裡還說了一句以上時，兩位都會配回原來的編號。重疊的那 2 分鐘裡這個人沒說話或只說了一兩個字，或語氣在那之後才變時，接續段先給他新的說話者編號，合併時再用說話者嵌入比對聲音，配得上就換回原來的編號。接續失敗或一直卡在同一個地方時，畫面會寫出從哪裡起可能沒有轉錄到（見「使用教學」的步驟 4）。Gemini 目前不接續。
- **本機轉錄要另外裝 Microsoft Visual C++ 可轉散發套件**：免安裝版沒有附這些 DLL（Microsoft [建議](https://learn.microsoft.com/cpp/windows/choosing-a-deployment-method)用可轉散發套件集中安裝，Windows Update 才更新得到），沒裝或太舊的電腦要先裝好才能用本機轉錄（用顯卡和用 CPU 都要）；Gemini 照樣能用。
- **介面語言**：介面中英夾雜，例如左側選單、頁面標題與部分按鈕是英文。
- **API 金鑰沒有加密**：Gemini 的 API 金鑰照原樣存在 `data\app.db`，不要把 `data\` 資料夾或 `app.db` 交給別人。
- **首次佈建一律下載約 3.5 GB**：第一次啟動時下載的執行環境含本機轉錄用的 PyTorch（用 CPU 轉錄也要用），只用 Gemini 的電腦也一樣要下載，其中大部分用不到；這一版不把本機轉錄用的套件分開下載（[ADR 0003](docs/adr/0003-local-engine-is-the-default.md)）。要等多久、佔多少磁碟空間見[安裝](#-安裝)與[系統需求](#-系統需求)。
- **Gemini 還沒在乾淨的 Windows 上實測過**：這一版發布前，沒有在新裝好的 Windows 上用免安裝版實際跑過一次 Gemini 轉錄，試發布略過了這一步（[#35](https://github.com/Wade0325/AI_translate/issues/35)）。用 Gemini 遇到問題時請[回報](#-回報問題)，並附上診斷資訊與當天的日誌檔。
- **使用者文稿只收一次送得完的長度**：附了使用者文稿的音檔整段一次送給 Gemini，不分段轉錄，所以去掉靜音之後要在單次能處理的長度（15 分鐘）以內，更長的會失敗並寫明原因，要先把音檔和文稿切短；批次也不支援使用者文稿（[#66](https://github.com/Wade0325/AI_translate/issues/66)）。

不會改變的設計：

- **執行檔沒有數位簽章**（[ADR 0010](docs/adr/0010-no-code-signing.md)）：第一次執行 `Mimiji.exe` 時，Windows 可能跳出 SmartScreen 的「Windows 已保護您的電腦」，按「其他資訊」→「仍要執行」即可。開著 Smart App Control 的電腦可能直接擋下、沒有「仍要執行」可以按。防毒軟體攔下 `Mimiji.exe` 時，可以改雙擊同一個資料夾裡的 `start.bat`：做的事一樣，只是不會自動開啟瀏覽器，用法見資料夾裡的 `README.txt`。

其他軟體的限制：

- **VLC 3.0 播 VTT 時不顯示重疊的字幕**：帶說話者標記時，另一位說話者插話的那一則字幕會和正在說的那一則同時出現（[ADR 0008](docs/adr/0008-subtitles-follow-speech-and-may-overlap.md)）。VLC 3.0 播 VTT 時，後出現的那一則不會顯示，播 SRT 時兩則都會顯示，所以用 VLC 看字幕請下載 SRT（在 VLC 3.0.20 實測）。
- **mpv 這類用 ffmpeg 讀字幕的播放器播 LRC 時，說話者標記少了開頭的 `[`**：帶說話者標記時，LRC 每一行寫成 `[00:01.00][S0] 文字`，取了說話者名稱的說話者在校正後版本寫成 `[00:01.00][王小明] 文字`。ffmpeg 把緊接在時間戳後面的 `[` 也當成時間戳的括號略過，畫面顯示成「S0] 文字」或「王小明] 文字」；字幕出現的時間不受影響，換新版的 ffmpeg 也一樣（FFmpeg 6.1 到 8.0 讀時間戳的這段程式沒有改過）。PotPlayer 照原樣顯示 `[S0]`。用 mpv 看帶說話者標記的字幕請下載 SRT；選 1 人、或結果只有一位說話者時 LRC 沒有說話者標記，不受影響（在 mpv 0.37、Windows 的 mpv-lazy 0.35 與 PotPlayer 26.10.21 實測，[#271](https://github.com/Wade0325/AI_translate/issues/271)）。

---

## 🔧 開發者指南

這一節給要改程式的人。一般使用者照上面的[安裝](#-安裝)用免安裝版即可，不需要 Docker。

### 執行模式

同一份程式碼有兩種執行模式：

| 執行模式 | 用途 | 資料庫與佇列 |
|------|------|------|
| **免安裝模式**（`APP_MODE=standalone`） | 免安裝版；開發時也可以直接用 venv 驗證 | SQLite＋行程內執行緒＋asyncio queue |
| **Docker 模式** | 開發；未來企業部署或自架線上服務的基礎 | PostgreSQL＋Redis＋Celery |

### 免安裝模式（不打包直接執行）

```powershell
$env:APP_MODE='standalone'
cd backend
.\.venv\Scripts\python.exe -m uvicorn main:app --port 8000
```

要看前端的畫面，先在 `frontend/` 執行 `npm run build`。帶環境變數 `AIT_DATA_DIR=<資料夾>` 可以把資料寫到別的資料夾，不動到既有的紀錄。

模型權重放在 `HF_HOME`；沒設時，免安裝模式用資料目錄（`AIT_DATA_DIR`，沒設時是 repo 的 `data\`）底下的 `models\hf_cache`，和免安裝版相同。要沿用 `local_worker.bat` 那份權重，設 `$env:HF_HOME='D:\AI_translate\models\hf_cache'`。

免安裝模式比 Docker 模式多三項限制（#16）：

- 只接受用 `127.0.0.1` 或 `localhost` 開的頁面與請求，用區網 IP 或其他主機名開會得到 400（`Invalid host header`）。
- 不接受跨來源的呼叫（沒有 CORS），WebSocket 也只接受同源。
- 沒有 `/docs` 與 `/redoc`，因為它們會向第三方的 CDN 要資源。要看 API 文件請用 Docker 模式；`/openapi.json` 兩種模式都有。

兩種模式共通的一點：轉錄、批次恢復與 Test Connection 的請求不能帶明文的 API 金鑰，帶了會被拒收。金鑰先在 Settings 存好，請求不帶金鑰即可。

### Docker 模式（開發用）

> ⚠️ Docker 模式只供開發，**不要開放到外網**：目前沒有帳號、權限，也沒有使用者之間的資料隔離（[ADR-0004](docs/adr/0004-ship-portable-build-only.md)）。`docker-compose.yml` 把 Postgres（5432）與 Redis（6379，沒有密碼）只綁在本機的 `127.0.0.1`，同一個網路的其他電腦連不到；後端（8000）與前端（5173）綁在主機的所有網路介面上，方便用手機或其他電腦測試前端（要先把那個來源加進 `.env` 的 `CORS_ALLOWED_ORIGINS`），防火牆沒擋時同一個網路的其他電腦連得到，所以只在信任的網路上執行。

只需要 **Docker Desktop**——Postgres / Redis / FFmpeg 全都在容器內，不必自行安裝。

```bash
# 1. Clone 專案
git clone https://github.com/Wade0325/AI_translate.git
cd AI_translate

# 2. 建立環境變數：複製 .env.example 為 .env，填入 Postgres 帳密
copy .env.example .env

# 3. 一鍵 build + 啟動全部服務（Postgres / Redis / FastAPI / Celery / Vite）
.\dc.bat
```

> `dc.bat` / `dc.ps1` 是專案附的 Docker 管理腳本：自動偵測 `docker compose` v2/v1、自動帶 `--env-file .env`、跑前先檢查 Docker Desktop 是否啟動；零依賴、雙擊即可執行。

開啟瀏覽器：

- 🌐 前端：<http://localhost:5173>
- 📡 API 文件：<http://localhost:8000/docs>

> 要用 Gemini 時，到 Settings 頁面填入 Gemini API 金鑰。Docker 模式的本機轉錄在主機的 GPU worker 執行，見下面的「本機 GPU worker（Docker 模式）」。

常用指令（一鍵腳本）：

```bash
.\dc.bat                            # 第一次 / 改程式後：build + up -d
.\dc.bat start                      # 只是要執行（不 build、秒起，最常用）
.\dc.bat stop                       # 收工：停止但保留容器，下次 start 秒起
.\dc.bat restart celery-worker      # 手動重啟單一服務（例如 worker 卡住或停掉時）
.\dc.bat logs backend-service       # 看單一服務 log
.\dc.bat rebuild                    # --no-cache 重新 build 並重啟
.\dc.bat down                       # 停止並移除全部容器
.\dc.bat help                       # 看全部用法
```

程式碼以 volume 掛載：改後端（FastAPI `--reload`）與前端（Vite HMR）會自動熱更新；改 `backend/app/` 底下的 `.py` 檔時，celery-worker 容器裡的 worker 也會自動重啟（watchfiles），執行中的任務會因此中斷。主機的 GPU worker（`local_worker.bat`）不會自動重啟，改了程式要關掉視窗重開。celery-worker 的 worker 重啟時（自動重啟或手動 `.\dc.bat restart celery-worker`），還在等 Gemini 結果的批次，任務頁要等約 10 分鐘才會標成「已中斷」並給「恢復」：Celery 看不出 worker 被砍掉了，任務頁看的是看著批次的任務每次查詢時記下的時間。

單檔任務轉到一半，worker 就停了的話（重啟，或 GPU worker 的視窗被關掉），開始轉錄超過 12 小時、worker 也停了 10 分鐘以上，下次啟動後端時就會記成失敗，錄音搬進保留音檔（`backend/audio_store`，保留的規則和免安裝版相同）。GPU worker 的任務，12 小時後只要有 worker 重新啟動（celery-worker 也算），Celery 就會再派一次，照樣轉完；但 `RETAIN_AUDIO=false` 時，記成失敗就會刪掉錄音，之後再派的那一次也會失敗。

若想直接用原生 docker compose 指令：

```bash
docker compose --env-file .env up --build -d
docker compose --env-file .env logs -f backend-service
docker compose --env-file .env down
```

#### 環境變數

於專案根目錄建立 `.env`（複製 `.env.example`）：

```env
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_password
POSTGRES_DB=transcription_db
```

> 只需這三個變數。`DATABASE_URL` 與 `REDIS_HOST` 由 docker-compose 自動注入；**Gemini API 金鑰不放這裡**，而是啟動後在前端 Settings 頁面填入（儲存於資料庫）。

#### 本機 GPU worker（Docker 模式）

`backend\.venv` 同時是 Docker 模式主機 GPU worker（`local_worker.bat`）的執行環境，
依賴與免安裝版相同，以 `backend/requirements-standalone.txt` 為準。升級到預設 MOSS
模型的既有 venv 至少要補裝：

```powershell
.\backend\.venv\Scripts\python.exe -m pip install --no-deps av==18.1.0 "moss-transcribe-diarize @ https://github.com/OpenMOSS/MOSS-Transcribe-Diarize/archive/e3bdd93f8ad58418e04659818efd5fd87a0bc486.zip"
```

Docker 模式的設定頁沒有模型權重的卡片，Settings 頁的 Test Connection 也檢查不到主機端的 GPU worker。第一次用本機轉錄前，先在主機下載模型權重；
缺權重時，任務失敗的訊息也會指向這個指令。權重下載到和 `local_worker.bat` 相同的
`HF_HOME`，已下載的會跳過，中斷後再執行一次會接著下載：

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.transcription.local.download_weights       # 預設模型所需
.\.venv\Scripts\python.exe -m app.transcription.local.download_weights all   # 連同畫面上不列出、留給評測的模型
```

### 專案架構

#### 系統流程（Docker 模式）

```
React Frontend  ──HTTP/WebSocket──▶  FastAPI  ──▶  Redis Pub/Sub
                                        │              │
                                        ▼              ▼
                                  PostgreSQL    Celery Worker
                                                      │
                                                      ▼
                                          Silero VAD + Gemini API
```

`Celery Worker` 完成後將結果發布到 `Redis Pub/Sub`，由 `FastAPI` 的 `ConnectionManager` 經 WebSocket 推送至前端。免安裝模式用 SQLite、行程內執行緒與 asyncio queue 取代 PostgreSQL、Redis 與 Celery。

#### 技術棧

| 層級 | 主要技術 |
|------|---------|
| 前端 | React 19、Vite 6、Ant Design 6、React Router 7 |
| 後端 | FastAPI 0.115、Celery 5.5（gevent）、SQLAlchemy 2.0、Pydantic 2 |
| AI | Google Gemini（`google-genai` 2.6）、Silero VAD 5.1、PyTorch 2.8（免安裝版）／2.7（Docker 模式） |
| 基礎設施 | SQLite（免安裝模式）；PostgreSQL 13、Redis 6、Docker Compose（Docker 模式） |

#### 目錄概覽

```
AI_translate/
├── backend/                 # FastAPI + Celery 服務
│   ├── app/
│   │   ├── api/             # REST / WebSocket 路由
│   │   ├── celery/          # 單檔 / 批次轉錄任務
│   │   ├── core/            # 設定、預設 Prompt（單一真實來源）
│   │   ├── database/        # ORM 模型、自動遷移
│   │   ├── provider/        # 供應商介面與 google（Gemini）客戶端
│   │   ├── services/        # output_format（輸出格式）/ calculator（計價）/ 轉錄結果的資料型別
│   │   ├── transcription/   # 模型與轉錄流程：local（MOSS／VibeVoice + Qwen3-ASR／ForcedAligner）、去靜音、找切點、分段轉錄、接續
│   │   └── websocket/       # ConnectionManager + Redis 監聽器
│   └── main.py
├── frontend/                # React 19 + Vite 6
│   └── src/
│       ├── pages/           # Transcribe / Result / Tasks / History / Correction / Billing / Settings
│       ├── components/      # UI 元件（含 ModelManager）
│       └── context/         # TranscriptionContext（單檔/批次/WS 狀態管理）
├── docker-compose.yml       # Docker 模式（5 個容器）
└── dc.bat / dc.ps1          # Docker 一鍵管理腳本
```

### 新增 AI 模型

供應商、模型與模型能力只寫在後端，前端從 `GET /api/v1/providers` 讀，不必改前端：

1. Gemini 的模型加進 `backend/app/provider/google/provider.py` 的 `MODELS`；本機的模型加進 `backend/app/transcription/local/weights.py` 的 `MODEL_REPOS`，畫面上的名稱寫在 `backend/app/transcription/local/provider.py` 的 `MODEL_LABELS`。清單的順序就是畫面的順序，第一個是預設。
2. 在 `backend/app/services/calculator/flows.py` 的 `MODEL_PRICES` 補上價格。
3. 若是新供應商，於 `backend/app/provider/{provider}/` 新增轉接器，並在 `backend/app/provider/registry.py` 登記。

### 修改預設 Prompt

`backend/app/core/default_prompt.py` 是 **唯一真實來源**，內含 `DEFAULT_PROMPT_TEMPLATE` 與 `build_prompt()`。修改此檔即同步生效於前後端。送出的提示詞是提示詞範本（設定頁存的，沒存過就是 `DEFAULT_PROMPT_TEMPLATE`）代入變數之後，空一行接上轉錄頁填的補充說明（照寫的送出，不代入變數）。

### 執行測試

```powershell
backend\.venv\Scripts\python.exe tools/check.py           # 依序跑 folders → ruff → basedpyright → pytest → ESLint → tsc → vitest → Playwright → ratchet
backend\.venv\Scripts\python.exe tools/check.py pytest    # 只跑指定的項目
```

瀏覽器測試（`frontend/e2e/`）用 Playwright 的 Chromium 開轉錄頁、設定頁與歷史頁，後端與 WebSocket 都在測試裡 mock，不連資料庫、不呼叫任何供應商，也不需要網路。第一次跑之前在 `frontend/` 裝一次 Chromium：

```powershell
cd frontend
npx playwright install chromium   # 只要一次；Playwright 升版後再裝一次
npm run test:browser              # 或從 repo 根目錄 backend\.venv\Scripts\python.exe tools/check.py playwright
```

clone 之後執行一次下面這行，讓 git 在每次 commit 前跑快的檢查（資料夾分類、lint、型別檢查與棘輪；測試交給 CI），並在每次 push 前照資料夾分類檢查要推的每一個 commit。只影響開發用的 git checkout，免安裝版的使用者不需要：

```powershell
git config core.hooksPath .githooks
```

> `tools/check.py` 是唯一的檢查清單，CI 與 pre-commit 跑的也是它。資料夾分類（`tools/folders.py`）列出哪些資料夾的檔案可以上傳到 GitHub；使用者的音檔、`.env`、資料庫與 `data/` 之類只留本機的檔案，commit 與 push 時都會被擋下。新增最上層的資料夾或根目錄的檔案時，先在那裡分類。Python 的檢查要先安裝 `backend/requirements-dev.txt`，ESLint、tsc、vitest 與 Playwright 要先在 `frontend/` 執行 `npm ci`，Playwright 另外要上面的 Chromium。型別檢查只擋新增的錯誤：既有的 Python 錯誤記在錯誤清單 `.basedpyright/baseline.json`，有錯的舊前端檔標了 `// @ts-nocheck`；ratchet 確認兩者都沒有比 `origin/main` 多。修掉清單裡的錯誤時，basedpyright 會自己改寫錯誤清單，記得把它一起 commit。`pytest.ini` 已設定 `pythonpath = backend`，測試可直接 `from app.api import ...` 匯入；測試自帶暫存的 SQLite 資料庫與 mock，不需 Postgres/Redis。

### 預覽去靜音與切點（開發者工具）

轉錄頁的檔案卡可以多一個「去靜音與切點預覽」按鈕：不轉錄，只顯示這個音檔的語音佔比、找到的有聲段與切點，並把剪好的音檔存進 `vad_artifacts/` 給你試聽。它會在資料夾留下音檔副本，一般使用者用不到，所以預設關閉。要用時加一行 `DEV_TOOLS=true`：Docker 模式加在專案根目錄的 `.env`，再執行一次 `.\dc.bat` 重建容器；免安裝版加在解壓資料夾的 `data\` 裡的 `.env`，再重新開啟應用程式。

### 錄影比對畫面的改動（開發者工具）

`frontend/recordings/` 把改前、改後兩個版本照同一份操作腳本各錄一次，照步驟對齊成一頁比對頁：兩支錄影並排同步播放，每一步做完時的截圖逐像素比對，標出哪一步的畫面不同、不同在哪裡。改到畫面的 PR 用它把改動給人看。app 用假供應商與合成的測試音檔，資料寫在暫存資料夾，不碰既有的紀錄。

```powershell
cd frontend
node recordings/compare.js --flow correction   # HEAD 與 origin/main 的分岔點 vs. 這份工作目錄
```

準備、輸出與操作腳本的寫法見 [`frontend/recordings/README.md`](frontend/recordings/README.md)。

### 評測轉錄品質

`backend\.venv\Scripts\python.exe -m tools.eval transcribe ...` 用正式的轉錄路徑轉錄一個音檔，輸出轉錄結果與記下環境和耗時的 manifest；`backend\.venv\Scripts\python.exe -m tools.eval eval ...` 拿轉錄結果和評測集的標準答案比對，算錯字率與說話者歸屬。標準答案留在 repo 外的研究區。用法見 [`tools/eval/README.md`](tools/eval/README.md)。

### 匯出校正對照（開發者工具）

`backend\.venv\Scripts\python.exe -m tools.export_corrections --db <解壓資料夾>\data\app.db --out corrections.jsonl` 把有校正紀錄或確認狀態的任務匯出成原始轉錄與校正後版本的對照（JSONL，每個片段一行），留作日後自我優化的材料。它以唯讀的方式開資料庫、不啟動 app，也不上傳任何東西；檔案不含原檔名、說話者名稱、提示詞、API 金鑰與保留音檔，但有轉錄的文字，交給別人之前先自己看過。每個欄位的意思見 `--help`。

### 建置 Windows 免安裝發布包

```powershell
.\build_release.ps1 -Version v0.2.1.315
```

產出 `build\Mimiji-v0.2.1.315-win64.zip`（約 150 MB —— Python 依賴不進 zip，
由使用者首次啟動時以隨包 `uv` 依 `backend/requirements-standalone.txt` 自動下載）。
其中佔九成下載量的 torch 由啟動器與 `start.py` 先以 `bin\prefetch_wheels.py`（`tools/portable/prefetch_wheels.py`）下載到 `runtime\downloads\`：斷線時可以從中斷的地方接著下載，網址、大小與 SHA-256 釘在那支程式裡，換 torch 的版本時一起換（測試會檢查）。uv 再以 `--find-links` 從那裡安裝，裝好後刪掉。
啟動器 `Mimiji.exe`（`tools/launcher.cs`）用 Windows 內建的 `csc` 編譯，帶著圖示 `tools/portable/mimiji.ico`（換圖示時換掉這個檔，要有 16、32、48 與 256 像素）與版本資訊：檔案總管的「內容 → 詳細資料」顯示產品名稱 Mimiji、產品版本（`-Version` 原樣，例如 `v0.2.1.315`）與檔案版本。檔案版本只能是 4 個數字：發版的版本號 `vA.B.C.N` 照原樣取這四個數字（`v0.2.1.315` 是 `0.2.1.315`），改版前的三段寫法 `vX.Y.Z` 取 `X.Y.Z.0`，`dev`、`ci` 等其他寫法是 `0.0.0.0`，規則寫在 `build_release.ps1` 的 `ConvertTo-FileVersion`。
發布包裡給使用者看的 `README.txt`，以及手動啟動用的 `start.bat` 與 `start.py` 放在 `tools/portable/`，建置時複製進去（`README.txt` 的 `{VERSION}` 換成版本號，`start.py` 放進 `bin\`）。`start.bat` 只能有 ASCII：cmd 遇到中文會讀錯下一行，所以它只用隨包的 Python 執行 `bin\start.py`，佈建、啟動與訊息都寫在 `start.py`。`start.py` 和啟動器用同名的 mutex 與 `data\launcher-url.txt` 互相擋住，同一個資料夾合起來只跑一個伺服器：伺服器啟動時會先把還沒結束的任務記成失敗、搬走它們的音檔才綁埠，第二個實例就算綁不到埠也已經做了。伺服器也和啟動器一樣放進 Job Object，只結束 `start.py` 時伺服器跟著結束。
首次佈建成功後，啟動器與 `start.py` 都刪掉 `runtime\Lib\site-packages\torch\lib\*.lib`（約 2.8 GB，只有編譯要連結 torch 的 C++ 擴充時才用得到，#239 實測刪掉前後輸出相同），已佈建時每次啟動也補刪；刪不掉時照樣啟動。
要在 git 的工作目錄裡、裝好 git 才能建置：後端只用 `git archive` 取白名單（腳本裡的 `$BackendPaths`）已經 commit 的檔案，沒進版控的東西不會被打包；白名單裡有還沒 commit 的改動或新檔時，建置會停下來，請先 commit 或 stash。
Python embeddable、`uv` 與 ffmpeg 都釘版並驗 SHA-256，下載快取在 `build\cache\`；快取裡的檔案雜湊不符時會刪掉重新下載。
CI 的 `portable` job 在每個 PR 上也用 Windows 建置一次（不上傳、不發布），並用 `tools/portable_zip.py` 檢查 zip：檔名與最上層資料夾是 `Mimiji`、第 7 步清單裡的檔案都在、`backend\` 只有白名單裡的檔案，而且沒有使用者的音檔、資料庫、`.env` 等執行期資料；`Mimiji.exe` 的產品名稱、版本與圖示也在這裡檢查。日誌裡會列出 zip 的完整內容。

發布包附上授權文件（#274）：Mimiji 的 `LICENSE.txt` 與 `NOTICE.txt`，以及第三方元件的 `THIRD_PARTY_NOTICES.txt` 與 `licenses\`（原稿在 [`tools/portable/`](tools/portable/THIRD_PARTY_NOTICES.txt)）。元件換版時一起更新：
- Python、`uv` 或 ffmpeg 升版：改 `THIRD_PARTY_NOTICES.txt` 寫的版本與來源，以及 `tools/portable/licenses/` 裡它們的授權全文；ffmpeg 另外改 `build_release.ps1` 的 `$FfmpegCommit` 與 `$BtbnCommit`。建置時會核對 Python 與 ffmpeg 自己附的授權檔，和 `licenses/` 裡的不同就停下來。
- ffmpeg 或 `uv` 升版：在 repo 根目錄執行 `python -m tools.third_party_licenses`（要連網），重新產生 ffmpeg 靜態連入的函式庫與 Rust 套件的授權清單（`licenses/ffmpeg/libraries.txt`、`licenses/ffmpeg/rust-crates.txt`、`licenses/uv/crates.txt`）。它只解析 BtbN 的建置腳本、不執行；沒有重新產生時測試會紅燈。
- 新增、移除或升級前端依賴：`npm ci --prefix frontend` 之後執行 `python tools/npm_licenses.py`，重新產生 `tools/portable/licenses/frontend/npm-packages.txt`；沒有重新產生時測試會紅燈。

FFmpeg 的原始碼要附在發布包所在的同一個 GitHub Release。建置之後在 repo 根目錄執行 `python -m tools.release_assets prepare <版本> build\release-assets`，準備發版的全部附件並驗證：發布包、BtbN 的 build zip、對應 commit 的 FFmpeg 原始碼、BtbN 的建置腳本（後三個由 `tools/ffmpeg_sources.py` 準備），以及涵蓋全部附件的 `SHA256SUMS`；`python -m tools.release_assets check <版本> build\release-assets` 檢查附件齊全。CI 的 `portable` job 每個 PR 都用版本 `ci` 跑這兩步，發測試版（`release.yml`）時跑同樣的兩步再上傳。

### 版本號與發版

版本號寫成 `vA.B.C.N`，例如 `v0.2.1.315`（[ADR 0012](docs/adr/0012-four-part-versions-and-button-releases.md)）：

- **N**：這個 commit 是 main 上的第幾個 commit（`git rev-list --count --first-parent`），只增不減，PR 裡面的 commit 不算；只看 N 就找得到 commit。
- **C**：包版的次數。每按一次「發測試版」加 1；合併進來的 commit 帶最近一次包版的 C，還沒包過版時是 0。
- **A.B**：`tools/versioning.py` 的 `BASE`，只用 PR 改。B 跟版本規格走，A 等公開測試期結束才變 1；A 或 B 一變，C 從 0 重來，N 照算。

每次合併到 main，GitHub Actions（`.github/workflows/tag-main.yml`）在那個 commit 上建 commit 的 tag，例如 `v0.2.0.316`，`git checkout v0.2.0.316` 就拿到那一版；這些 tag 不建置、不發布。版本號怎麼算寫在 `tools/versioning.py`。有些號碼會空著：GitHub 不讓 Actions 在 `.github/workflows` 和 main 最新的 commit 不同的 commit 上建 tag，某次沒打成、之後又合併了改 workflow 的 PR 時，那個 commit 就沒有 tag（例如 `v0.2.0.315`），版本號照算。

發版用兩個按鈕，都在 GitHub 的 [Actions](https://github.com/Wade0325/AI_translate/actions) 頁：左邊選 workflow，按「Run workflow」，分支選 main。

1. **發測試版**（`.github/workflows/release.yml`）：算出版本號、建包版 tag（和同一個 commit 的 commit tag 並存，例如 `v0.2.1.315`），跑一次完整的 CI，在 Windows 建置，先建草稿 Release、上傳附件，確認附件齊全、大小與 SHA-256 都對之後，以 Pre-release 公開，標題「Mimiji v0.2.1.315（測試中）」。release notes 第一段提醒還在測試，「已知限制」取自本 README 的[已知限制](#-已知限制)，最後接 GitHub 產生的變更清單。任何一步失敗都只留下草稿，workflow 會刪掉它（tag 不動），不會半發布；在那次執行按「Re-run failed jobs」，版本號不變。建置完也在乾淨的 Windows 上首次啟動一次（下面的第 4 步），和公開 Pre-release 同時跑。勾「試跑」時只建置與首次啟動，附件留在那次執行的 Artifacts 7 天，不建 tag、不發布；試跑可以選 main 以外的分支，在合併前驗證改到發布流程的 PR（版本號照那個分支算，只是示意）。v0.1.0 用舊的流程發布時，全程約 10 分鐘。
2. **轉正式版**（`.github/workflows/promote.yml`）：填版本號、選結果。通過時把同一個 Release 改成正式版並標成 Latest，標題拿掉「（測試中）」，附件不重建，使用者拿到的 zip 就是測過的那一個；沒通過時標題改成「（未通過，請勿使用）」，留在 Releases 頁，修好之後再發一次測試版（C 再加 1）。

附件、標題與 release notes 由 `tools/release_assets.py` 產生與檢查。兩個按鈕之間跑發布前固定流程：

| 步驟 | 做什麼 | 誰做 |
|---|---|---|
| 1. 發測試版 | 按「發測試版」 | 維護者，或維護者在 thread 請代理按 |
| 2. 建置並發 Pre-release | 上面的自動流程 | 自動 |
| 3. 下載驗證 | 下載這個 Pre-release 的附件，SHA-256 對 `SHA256SUMS`，解壓檢查結構 | 代理 |
| 4. 乾淨 Windows 首次啟動 | 「發測試版」建置完自動跑（`.github/workflows/first-launch.yml`，沿用 [#35](https://github.com/Wade0325/AI_translate/issues/35) 的試發布腳本）：在 GitHub 沒有顯卡的 Windows 機器上解壓到「下載」資料夾、關掉長路徑設定、首次佈建、等 app 就緒、問幾個 API，再啟動一次確認不會重新佈建，結果在那次執行的頁面。網路不穩而失敗時，到 Actions 選「乾淨 Windows 首次啟動」、填版本號，從 Release 下載再測一次 | 自動 |
| 5. 介面整套走一遍 | v0.2 的驗收腳本在這個版本的 commit 上跑，用假的供應商，不碰任何人的資料 | 代理 |
| 6. 本機轉錄實測 | 在維護者的電腦上解壓到新資料夾、首次佈建，用評測集轉錄；錯字率與 cpMER 照 [ADR 0009](docs/adr/0009-engine-changes-must-not-raise-mer-over-baseline.md) 不能比基準高 | 代理（遠端控制） |
| 7. 試用（可略） | 用這個 Pre-release 做平常的工作 | 維護者 |
| 8. 轉正式版 | 按「轉正式版」 | 維護者 |

Gemini 的路徑要維護者的金鑰，不在流程裡；從舊版升級時的資料庫升級，CI 每次都用升級測試驗過。

tag 的規則：repo 有一條 ruleset 限制 `v*` tag 的更新與刪除（不限制建立），tag 建了就不能移動或刪除，版本號和 commit 的對應永遠不變。不要手動建或推 `v*` tag：版本號由上面的 workflow 算，手動建的 tag 會讓 C 或 N 對不上。代理也不建、不推 tag，「發測試版」與「轉正式版」只在維護者在 thread 明確要求時才按（[`docs/agents/merging.md`](docs/agents/merging.md)）。

---

## 📝 授權

本專案採用 [Apache License 2.0](LICENSE)，理由見 [ADR 0006](docs/adr/0006-license-apache-2.md)。

免安裝版附帶的第三方元件（FFmpeg 與它靜態連入的函式庫、Python、`uv` 與它的 Rust 套件、介面打包的 npm 套件）各依自己的授權散布，見發布包裡的 `THIRD_PARTY_NOTICES.txt` 與 `licenses\`（原稿在 [`tools/portable/`](tools/portable/THIRD_PARTY_NOTICES.txt)）。FFmpeg 的原始碼附在每一版的 GitHub Release。

本機的模型權重不隨本專案散布，由 app 在你的電腦上從 Hugging Face 下載，使用時依各自模型卡上的授權。Settings 頁的 Local Models 卡片列出每份權重的授權，並連到下載的那個版本的模型卡。

---

<div align="center">
  <p>Made with ❤️ by Wade</p>
  <p>
    <a href="https://github.com/Wade0325/AI_translate">⭐ Star</a> •
    <a href="https://github.com/Wade0325/AI_translate/issues">🐛 Issues</a> •
    <a href="https://github.com/Wade0325/AI_translate/pulls">✨ PR</a>
  </p>
</div>
