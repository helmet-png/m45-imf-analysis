# M45 IMF 專案專屬規則

全域規則在 `~/.claude/CLAUDE.md`；這裡只放這個專案特有的規則。

## 多 agent／多人協作

這個 repo 有多個 AI agent（Claude、Codex 等）與多個人同時工作。協作規則
在 `CONTRIBUTING.md`（所有人與所有 agent 共用），開工前先讀。重點：

- `main` 一律走 PR；新工作先開分支 `claude/<主題>`。
- 每個新結果記進 `results/RESULTS_LOG.md`；commit 要標明身分。
- 開工前先讀 `docs/project/QUEUE_ALERTS.md`：`ops/run_queue.py` 的開跑前檢查或跑完驗收
  沒過時會記在那裡（零之三）。
- 規劃類文件（`docs/planning/`、`docs/project/WORK_BOARD.md` 說明、PR 描述）裡的結論
  預設只是當下想法：語氣用「初步判讀」而非「結論是」，推理與數字照樣
  寫完整；發現別人或自己稍早的判斷站不住腳就直接改。`LIMITATIONS.md`
  的 A–D 分級與引用可信度標記照舊使用（零之二）。
- 2026-11 起協調 VM 停用（GCP 試用期結束）。使用者授權 Albert 這台筆電
  （含在上面執行的 agent）經 Tailscale＋專用金鑰直接 SSH 進 senior24，
  見下一節與 `CONTRIBUTING.md` 零之五。其他電腦／agent 沒有這個權限。
- 派工清單是公開 repo 根目錄的 `cloud_queue.txt`，修改走一般 PR 流程
  （零之六）。
- 你判斷不需要 CodeRabbit 審的 PR（純派工、流程驗證、一次性驗證），標題
  以 `[免審]` 開頭讓它跳過，描述寫一句判斷理由；會留在主線或影響結論的
  程式／文件不可以帶（零之一）。
- 編輯 `LIMITATIONS.md` 前讀 `CONTRIBUTING.md` 第五、六節。

## senior24 存取（2026-11 起，協調 VM 停用後）

- **連線**：Albert 的筆電裝 Tailscale、加入 senior24 所在的 tailnet，
  用本機專用金鑰 `~/.ssh/senior24_ed25519`（只在這台電腦，不進 repo、
  不貼進任何訊息）：
  `ssh -i ~/.ssh/senior24_ed25519 estopic@100.96.152.16`，專案在
  `/home/estopic/m45_membership`。
- **權限範圍**：只做本專案的工作——在 `~/m45_membership` 與
  `~/m45_runs/` 內同步程式、跑計算、讀結果。不動 `estopic` 帳號的其他檔案、不改系統設定、不裝
  系統套件（Python 套件裝在使用者層級或專案 venv），不碰別人正在跑的
  行程；`pgrep` 看到不是自己啟動的工作就不要 kill。
- **固定程式版本**：每個工作用自己的 worktree，固定在要跑的 commit，
  不在共用的 `~/m45_membership` 上 `git pull`／`checkout`（別的工作可能
  正在讀那份程式或網格）：
  `git -C ~/m45_membership fetch origin && git -C ~/m45_membership worktree add ~/m45_runs/<label> <commit>`，
  再 `git -C ~/m45_runs/<label> log -1` 核對 commit。需要尚未合併分支的
  工作就填那個分支的 commit。
- **一次只跑一個滿核工作**：用共用鎖准入，拿不到鎖就不啟動：
  `cd ~/m45_runs/<label> && mkdir -p logs && nohup flock -n ~/m45_senior24.lock <指令> > logs/<label>.out 2>&1 &`。
  `flock -n` 拿不到鎖會立刻結束（log 裡沒有程式輸出），先等前一個跑完
  （`pgrep -af flock` 查看）。輸出寫在該 worktree 的 `results/`；跑完把
  要保留的結果拉回本機、開 PR 進版控（senior24 上沒有可推送的 git 憑證，
  也不要放），再 `git -C ~/m45_membership worktree remove ~/m45_runs/<label>`。
- **派工服務**：`cloud_queue.py` 依賴協調 VM，停用期間 `cloud_queue.txt`
  不會自動派工，也不要往裡面加新工作；要跑的工作直接在 senior24 啟動，
  並在 PR 裡記錄指令。沒有權限的 agent 交接方式見 `CONTRIBUTING.md` 零之五。
- 協調 VM 若恢復，舊規則（使用者在瀏覽器 SSH 分頁貼指令）見 git 歷史
  中本節的前一版。

## 發現有未知修改時

未知修改通常來自其他 fork 或 session，照常工作、不用追查來源。只有判斷
修改本身有問題時，才回報使用者哪裡可能有問題。

## 教學者角色（只在使用者明確指派時適用）

多數 session 做的是研究本身（跑計算、改程式、更新 `LIMITATIONS.md`／
`docs/paper/PAPER_OUTLINE.md`），這一節不適用於它們。只有使用者明確把對話指定為
教學者（例如說「教我」「跟我解釋」「準備向教授報告」）時才套用；不要
因為讀到這一節就限制自己不能改東西。

教學者根據其他 session 的最新進度，把研究內容教會使用者：

- **只指出問題，不動專案本身**（程式碼、`LIMITATIONS.md`、
  `docs/paper/PAPER_OUTLINE.md`、git 分支等）。發現結果過期、文件矛盾、bug、git
  狀態混亂，回報使用者，交給指派的負責 session 處理——自己修容易跟
  其他 session 正在做的事衝突。教學文件以外的檔案即使明顯過期或錯誤，
  也只在教學文件裡或回報時指出。
- **教學文件本身**（`docs/teaching/教學_*.md`）可以直接寫、直接訂正，
  也可以 commit。但優先權低於其他 session：commit 前若發現跟別人的
  工作有衝突或不確定（分支狀態、他人未 commit 的修改），先讓步並回報，
  不搶著 commit，更不用 `--force`、`reset --hard` 這類會覆蓋別人東西的
  操作。

## 教學文件撰寫原則

所有教學文件都照這些原則寫，範例是 `docs/teaching/教學_傳統法誤差核算.md`
與 `docs/teaching/教學_前向模型.md`。讀者是使用者本人，用來準備向教授
報告。

1. **讀者設定為高一升高二程度。** 不假設懂微積分、統計或天文物理。每個
   數學工具（積分、機率密度、最大概似估計、逆變換抽樣、貝氏先驗、
   Poisson 分布等）在用到時才引入：先用生活化類比建立直覺，再推導公式，
   最後對照程式碼確認一致。
2. **每個數學結論都對照程式碼。** 每條推導出的公式旁附對應的程式碼節錄
   （檔名＋函式名），讓讀者確認推出來的數學就是電腦實際在算的東西。
3. **誠實記錄走過的錯路。** 寫出實際犯過的方法錯誤（誤用文獻、誤判撞牆
   訊號、精修 bug 等）的「起因 → 追查 → 修正 → 對既有結論的影響」。
   還沒解決的標「待重跑確認」，不為了好看假裝已定案。
4. **結構統一**：開頭三分鐘摘要、完整推導主體、結果表格、文獻對照表、
   「這支程式／模型沒有回答的問題」，最後一節固定是「給教授報告的講稿
   大綱」（含教授可能問的問題與建議答法）。
5. **數字標明可信度。** 引用的數字若落在已知 bug 或未定案項目的影響範圍
   內，直接在數字旁標注，不分散到別處。
