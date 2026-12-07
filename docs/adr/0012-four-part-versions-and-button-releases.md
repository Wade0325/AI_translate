---
status: accepted
date: 2026-12-07
---

# 版本號用 vA.B.C.N，每次合併打 tag，按按鈕發測試版、轉正式版

原本是「推 `v*` tag 就發布」（#278）：維護者停用 tag 的規則、在自己的電腦推三段的 tag，Actions 建置後以標 beta 的 Pre-release 公開；預發布測過之後，正式版要用新的 tag 重新建置，使用者拿到的 zip 和測過的不是同一個檔案。使用者 2026-12-07 提出新的做法：main 的每個 commit 都打 tag、最後一個數字加 1；要包版測試時，第三個數字加 1、最後一個數字用最新的，先發測試版，跑完整套固定流程，再發正式版。代理依此寫了提案（五個要決定的事各附推薦），使用者選了「照推薦全部做」。

## 版本號

- 寫成 `vA.B.C.N`，例如 `v0.2.1.315`。
- **N**：這個 commit 是 main 上的第幾個 commit（`git rev-list --count --first-parent`），只增不減，包版後也不歸零。main 只准用合併進來、不准 force push，同一個 commit 的 N 永遠不變，PR 裡面的 commit 不算；只看 N 就找得到 commit。
- **C**：包版的次數。包版時 C = 同一個 A.B 已有的最大 C + 1，第一次是 1；commit 的 tag 帶「比它早的包版裡最大的 C」，還沒包過版時是 0。
- **A.B**：寫在 `tools/versioning.py` 的 `BASE`，只用 PR 改。B 跟版本規格走：v0.2 的規格（#25）在 2026-11-17 驗收，所以從 0.2 開始，下一份規格驗收後改成 0.3。A = 0 表示還在公開測試期（#24），使用者宣布結束才變 1。A 或 B 一變，C 從 0 重來，N 照算。
- 例子：`v0.2.0.314` →（合併）`v0.2.0.315` →（包版）`v0.2.1.315` →（合併）`v0.2.1.316` →（包版）`v0.2.2.316`。

## tag

- **commit 的 tag**（lightweight）：每次合併到 main，由「合併時打 tag」（`.github/workflows/tag-main.yml`）建。從 main 的第 315 個 commit 開始，之前的不補；某次執行失敗或被取代時，下一次從最新的往回補。
- **留空號**：GitHub 不讓 Actions 內建權杖（`GITHUB_TOKEN`）在 `.github/workflows` 和 main 最新的 commit 不同的 commit 上建 tag（HTTP 403）。合併時當場建不受影響；往回補時碰到這種 commit 就不建，在那次執行留一個警告，繼續建後面的，版本號照算、那個號碼空著。第一個空號是 `v0.2.0.315`（#390 的合併）：它那次被「v* tag」規則擋下，#391 又改了 workflow。所以某次沒打成時，要在下一個改 `.github/workflows` 的 PR 合併前重新執行，才補得回來。GitHub 沒有文件寫這條規則：這是從 2026-12-07 的兩次執行（同樣的權限，第 315 個 commit 還是最新的時候只被規則擋下，#391 合併後變成 403）和外部的實測（blinkbitcoin/shared-workflows 的 issue #29）推論的。
- **包版 tag**（annotated）：按下「發測試版」時就建，不等建置完，建置期間合併的 commit 才會帶新的 C。和同一個 commit 的 commit tag 並存（`v0.2.0.315` 與 `v0.2.1.315`）。
- 「v* tag」規則拿掉「限制建立」，保留「限制更新、刪除」：GitHub Actions 加不進規則的可略過名單，不拿掉就建不了 tag；保留更新與刪除的限制，tag 建了就不能移動或刪除，版本號和 commit 的對應永遠不變。這個設定只有使用者能改。
- 用 GitHub Actions 內建權杖（`GITHUB_TOKEN`）建的 tag 不會觸發任何 workflow，推 tag 也不再發布任何東西。

## 發布

- **發測試版**（`.github/workflows/release.yml`，只能手動觸發、只從 main）：算版本號、建包版 tag、跑完整的 CI、在 Windows 建置，以 Pre-release（預發布）公開。標題「Mimiji v0.2.1.315（測試中）」，說明第一段提醒還在跑發布前的固定流程。試跑只建置與首次啟動（第 4 步），不建 tag、不發布；試跑可以選 main 以外的分支，在合併前驗證改到發布流程的 PR，版本號照那個分支的歷史算，只是示意。
- **發布前固定流程**（完整版 8 步）：1. 按「發測試版」；2. 自動建置並發 Pre-release；3. 代理下載附件，SHA-256 對 `SHA256SUMS`、檢查 zip 的結構；4. 在乾淨的 Windows 上首次啟動（「發測試版」建置完自動跑，和公開 Pre-release 同時，`.github/workflows/first-launch.yml`；沿用 #35 的試發布腳本，只留首次佈建、伺服器就緒與 API 的檢查）；5. 用 v0.2 的驗收腳本把介面整套走一遍；6. 代理用遠端控制在使用者的電腦上解壓、首次佈建、用評測集轉錄，錯字率與 cpMER 照 ADR 0009 不能比基準高；7. 使用者自己試用（可略）；8. 轉正式版。Gemini 的路徑要使用者的金鑰，不在流程裡；從舊版升級的資料庫升級由 CI 的升級測試（#48）把關。
- **轉正式版**（`.github/workflows/promote.yml`）：通過時，同一個 Release 改成正式版並標成 Latest，標題拿掉「（測試中）」，說明拿掉第一段的提醒、變更清單改成從上一個正式版算起；附件與 tag 都不動，使用者拿到的 zip 就是測過的那一個。沒通過時，留在 Releases 頁、仍是 Pre-release，標題改成「（未通過，請勿使用）」，修好之後重新包版（C 再加 1）。
- 代理不在本機或用 git 建立、推送 tag。「發測試版」與「轉正式版」只在使用者在 thread 明確要求時才觸發：Pre-release 一發就公開，轉正式版會換掉 Latest。試跑不公開任何東西，代理可以自己跑。

## 考慮過的選項

- **包版後 N 歸零**（`0.2.1.0`、`0.2.1.1`…）：數字小、好唸，但同一個 N 會在不同的 C 下重複，要四段一起看才找得到 commit；也不是使用者寫的「最後一個數字用最新的」。
- **只算不打 tag，只有包版打**：Tags 分頁短，但看 commit 的版本號要多查一步；包版要建 tag，規則一樣要改。
- **測試中繼用只有使用者看得到的草稿**：別人看不到、沒通過可以直接刪，但沒辦法給別人試用。
- **正式版標題照寫 beta**：同一頁上同時有「Pre-release」和「beta」兩種標示，使用者分不出該下載哪個；版本號開頭的 0 已經表示還在公開測試期。
- **保留「限制建立」，自建 GitHub App 加進可略過名單**：要使用者自己建 App、把私鑰存成 secret，之後也要維護。
- **寫成 `0.2.1+315`（N 放在 SemVer 的建置資訊）**：「+」在檔名與網址裡容易被工具改成空白或其他符號，而且沒有非 SemVer 不可的地方。

## 後果

- 使用者看到的版本從 `v0.1.0` 直接跳到 `v0.2.1.N`，不會有 0.2.0 的包：包版一定讓 C 加 1，`v0.2.0.N` 只出現在 commit 上。
- 改了 #24 的共識「標示 beta」：正式版的標題不寫 beta，還在測試中的 Pre-release 標「（測試中）」。
- Tags 分頁每次合併多一個 tag。commit 的 tag 和包版 tag 寫法一樣，分辨要看有沒有對應的 Release，或 tag 是不是 annotated。
- commit 的 tag 不保證每個 N 都有（見上面的「留空號」）：要找某個 N 的 commit，數 `git rev-list --first-parent main`，不靠 tag。
- 包版沒做完又不重新執行時，包版 tag 留著、沒有 Release，那個 C 就跳過不用；在同一次執行重新執行失敗的 job，或同一個 commit 再按一次「發測試版」，都沿用同一個版本號。
- 按下「發測試版」到包版 tag 建好之間還有一兩分鐘（估計，要算版本號、抓完整的歷史）：這段時間合併的 commit，tag 可能還帶舊的 C。只影響外觀，N 永遠正確。這段時間合併了改 `.github/workflows` 的 PR 時，包版 tag 會被 GitHub 拒絕（同上面的「留空號」），那次不會發布（發布要等包版 tag 建好），要在最新的 main 上重新按一次。
- 四段的版本號不是 SemVer：不寫進 `frontend/package.json`（node-semver 判定無效），轉正式版時明確帶 `make_latest=true`（GitHub 只有 `legacy` 才照 SemVer 比）。`Mimiji.exe` 的檔案版本剛好是四個數字，每段最大 65534（`build_release.ps1` 的 `ConvertTo-FileVersion`）；不做安裝檔（ADR 0004），MSI 只用前三段的限制不影響。
- 有人提議改版本號的寫法或發布的方式時，先回頭看這份決策。
