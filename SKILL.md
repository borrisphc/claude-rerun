---
name: rerun
description: 重新產生 3 個版本，與原始版一起比較，選定後在新對話中繼續。Generate 3 new versions of the last reply, compare them with the original, and continue in a new conversation from the one you choose.
disable-model-invocation: true
allowed-tools: Bash(python *rerun.py*), Bash(python3 *rerun.py*)
---

使用者覺得這個對話的上一則討論回應不好，要重跑 3 次自己挑，再帶著選中的版本到新對話繼續。

輸入的參數：「$ARGUMENTS」。參數是版本代號（例如 B）時，表示已經重跑過，直接從步驟 2 開始；沒有參數就從步驟 1 開始。

指令都照原樣單獨執行，不要在前後加其他指令；主機沒有 `python` 指令時，改用 `python3`。步驟 1 和 3 的 timeout 設 600000。

**步驟 1：重跑**（約 2 分鐘）

`python "${CLAUDE_SKILL_DIR}/scripts/rerun.py" --session ${CLAUDE_SESSION_ID}`

把輸出的 RESULT 連結給使用者（3 次重跑加原始版，共 4 版，順序隨機），問他選哪一版，並說明可以把對那一版的回應一起寫。WARNING 開頭的行照實轉述。

**步驟 2：使用者選了版本（以 B 為例）**

- 他只回了代號：執行 `python "${CLAUDE_SKILL_DIR}/scripts/rerun.py" --session ${CLAUDE_SESSION_ID} --show B`，把那一版裡問使用者的問題照原文列出來，包含請他確認的推測，請他回答。那一版沒有問題，就問他有沒有要補充的。
- 他連回應一起寫了：直接做步驟 3。
- 輸出 ORIGINAL：他選的是原始版，不開新對話，在這裡照常繼續。
- 他說都不好：不要再重跑，請他補方向或資料。

**步驟 3：使用者回應之後**（可能要幾分鐘）

`python "${CLAUDE_SKILL_DIR}/scripts/rerun.py" --session ${CLAUDE_SESSION_ID} --send B`

程式會自己從紀錄複製使用者最後一則訊息當作回應，不要重打或摘要。他的回應分成好幾則時，加上 `--messages 則數`。把輸出的新對話名稱和切換方式照原文給使用者，請他自己切換過去接著聊。

**任何步驟**

- exit 3 或其他錯誤：把輸出的原因照實告訴使用者，停下來，不要改用別的方法。
- 用使用者在對話中使用的語言回覆。
- 不要評論、比較或推薦任何一版，不要替使用者回答問題，也不要在這裡繼續原本的討論。
