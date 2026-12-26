# 🚌 BusApp — 香港九巴／城巴到站鎖屏追蹤

透過 **GitHub Pages**（前端控制面板）＋ **GitHub Actions**（免費雲端定時輪詢）＋ **Bark**（iOS 鎖屏即時更新通知），實現零伺服器費用的香港巴士到站追蹤工具，支援九巴、城巴與聯營路線合併倒數。

## 特色功能
- **清單 A（即時監控）**：隨時查詢九巴／城巴及聯營路線未來 3 班車，一鍵啟動雲端背景監控，支援常用收藏與歷史記錄。
- **清單 B（每日排程）**：配合 iPhone「捷徑 → 自動化」準時觸發，支援到站前鬧鐘響鈴（30 秒）。
- **隱私加密模式（方案 A）**：維持 Public Repo 享有免費無限 Actions 額度，同時以 **AES-256-GCM** 加密 `config.json` 與清單 A 臨時路線，並隱藏公開 Actions Log 中的路線號碼與站名。
- **一鍵停止監控**：點擊 Bark 通知或網頁右上角「停止監控」，同時取消執行中與排隊中的雲端任務。

---

## 初次設定與升級步驟

### 1. 設定 GitHub Secrets
進入 Repo 的 **Settings → Secrets and variables → Actions → New repository secret**，設定以下兩組 Secret：
- `BARK_KEY`：你的 Bark 推送 Key（例如 `https://api.day.app/<你的KEY>` 中的 `<你的KEY>`）。
- `CONFIG_SECRET`：自訂一組加密密碼（例如 16 字元以上英數組合），用於加密 `config.json` 與清單 A 路線。

### 2. 建立最小權限 GitHub PAT（Fine-grained Personal Access Token）
在 GitHub 建立只針對 `busapp` 這個 Repo 的 Fine-grained Token，只需要勾選：
- **Contents**：`Read and write`（用於讀寫 `config.json`）
- **Actions**：`Read and write`（用於觸發與停止監控任務）

> 不再需要 `Workflows` 寫入權限。

### 3. 在網頁「⚙️ 雲端設定」填入連線資訊
1. 開啟你的 GitHub Pages 網址，切到 **「雲端設定」** 分頁。
2. 填入 **GitHub Repo 名稱**、**GitHub Personal Access Token**，以及與 GitHub Secrets 完全相同的 **加密密碼（`CONFIG_SECRET`）**。
3. 按下 **「儲存連線設定並驗證同步」**。
4. 切到 **「每日排程」** 分頁，按一次 **「儲存清單 B 設定到雲端」**，原本明文的 `config.json` 就會自動升級成 AES-256-GCM 加密格式。

> 向後相容：在尚未設定 `CONFIG_SECRET` 前，既有明文 `config.json` 仍可正常運作不會中斷。

---

### 4. 設定「點 Bark 通知背景直停」iPhone 捷徑（完全免開 Safari）
預設點擊 Bark 通知會直接觸發名為 **`停止巴士監控`** 的 iPhone 捷徑並傳入當次 `run_id`，只需建立以下 3 個動作：

1. 在 iPhone 開啟「捷徑」App → 點右上角 **`+`** → 名稱改為 **`停止巴士監控`**。
2. 加入動作 **「URL」**，內容填入：
   ```
   https://api.github.com/repos/wlai1037-lgtm/busapp/actions/runs/[捷徑輸入]/cancel
   ```
   （點輸入框上方的變數列插入 **「捷徑輸入（Shortcut Input）」**）
3. 加入動作 **「取得 URL 內容」**，展開設定：
   - **方法**：`POST`
   - **標頭**：
     - `Authorization`：`Bearer <你的 GitHub Token>`（可從網頁「⚙️ 雲端設定」按「📋 複製」貼上）
     - `Accept`：`application/vnd.github+json`
4. 加入動作 **「顯示通知」**：`✅ 已停止巴士雲端監控`。

之後點 Bark 通知即可直接背景取消雲端追蹤，不再開啟 Safari 或出現 Safari／PWA Token 不同步問題。
