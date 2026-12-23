# claude-rerun

[English](README.en.md)

Claude Code 的 skill：對 Claude 的回應不滿意時，重新產生 3 個版本，與原始版一起比較，選定後在新對話中繼續。

## 使用方式

| 步驟 | 操作 | 結果 |
|---|---|---|
| 1 | 在對話裡輸入 `/rerun` | 顯示結果檔連結，內含 3 個新版本與原始版，順序隨機 |
| 2 | 回覆版本代號與意見，例如「B，方向可以，再精簡一點」 | 建立新對話，帶著先前的對話、選中的版本和你的意見 |
| 3 | 切換到新對話 | 從選定的版本繼續，原對話保留 |

- 只回覆代號：先列出該版本提出的問題，回答後再建立新對話。
- 選擇原始版：在原對話繼續。
- 選版本時若出現執行 `rerun.py` 的權限詢問，請選擇允許。

切換到新對話：

- VS Code：在對話清單選擇「原對話名稱（選B）」。
- 終端機：執行訊息中的 `claude --resume <對話 ID>`。

## 安裝

### 需求

| 項目 | 說明 |
|---|---|
| Claude Code | 已登入，終端機可執行 `claude`；以 2.1.332 版測試 |
| Python 3 | 以 3.11 版測試 |

### 用指令安裝

```
git clone https://github.com/borrisphc/claude-rerun.git "$HOME/.claude/skills/rerun"
```

安裝後重新啟動 Claude Code。

### 由 Claude Code 安裝

貼上以下內容：

```
幫我安裝 rerun 這個 Claude Code skill：
1. 把 https://github.com/borrisphc/claude-rerun 用 git clone 下載到 ~/.claude/skills/rerun
2. 確認 claude 和 python（或 python3）指令都能執行
3. 不要修改下載的檔案。任何一步失敗就停下來，告訴我錯誤原文
4. 完成後，提醒我重新啟動 Claude Code，並在討論過的對話裡輸入 /rerun 測試
```

### 更新與移除

- 更新：`git -C "$HOME/.claude/skills/rerun" pull`
- 移除：刪除 `~/.claude/skills/rerun` 資料夾。

## 讀取的資料

| 資料 | 範圍 |
|---|---|
| 最新訊息 | 全文，包含 hook 加入的內容 |
| 先前對話 | 最近約 30,000 字 |
| 訊息中指定的檔案 | 全文，每個檔案上限 100,000 字 |
| 對話中多次使用的檔案 | 自動挑選最多 3 個，合計約 20,000 字 |

- 不包含原本的回應與圖片。
- 重跑使用原本對話的模型，只能讀取檔案，不能修改。

## 限制

- 上一則回應修改過檔案時，無法重跑。
- 每次重跑使用 3 次回應的用量；建立新對話時再使用 1 次，並載入先前的完整對話。

## 資料存放位置

結果檔儲存於本機 `~/.claude/reruns/`，內含對話與檔案內容。

## 檔案結構

```
├─ SKILL.md                  /rerun 的執行步驟
└─ scripts/
   ├─ rerun.py               重跑、彙整版本、建立新對話
   └─ run-settings.json      重跑時的 Claude Code 設定
```

## 授權

[MIT](LICENSE)
