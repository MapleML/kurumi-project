# AI 狂三：Groq + GPT-SoVITS + Live2D

跟動漫角色「時崎狂三」（《約會大作戰》）聊天：你在瀏覽器打一句話，她用日文回你，聲音像她，身體也會依照當下的情緒和台詞自己做表情與動作。

整套在自己的電腦上跑，LLM 用 Groq 的免費額度，語音用本地的 GPT-SoVITS，角色用 Live2D（moc3）模型。

## 特色

- **AI 自己設計動作，不是選範本**：LLM 為每一句台詞直接輸出各個 Live2D 參數的關鍵影格（什麼時間點、哪些參數、數值多少），涵蓋表情、視線、頭、身體和手臂。
- **自我校準**：程式把每個參數的最小、預設、最大姿勢截圖，交給視覺模型描述，存成 `body_schema.json`，讓 AI 知道自己的身體怎麼動，並限制在不會穿模的範圍內。
- **自然的底層動作**：隨機緩動的頭部飄動、跟著語音重音的點頭、視線微飄、身體稍慢跟著頭。
- **只在你說話時回應**：不會自己搭話。
- **失敗時不整個壞掉**：模型沒輸出 JSON 時，直接用它寫的台詞播放（只是沒有動作腳本）。

## 運作流程

```
瀏覽器 (index.html)
   │  POST /chat  {message, params}
   ▼
FastAPI 後端 (server.py)
   ├─► Groq LLM：產生日文台詞 + 每句的動作關鍵影格 (JSON)
   └─► GPT-SoVITS (/tts)：合成語音
   │
   ▼  回傳 {mood, reply, segments, audio}
瀏覽器：Pixi + pixi-live2d-display 播放語音、對嘴、依關鍵影格動作
```

## 需要準備

| 項目 | 說明 |
| --- | --- |
| Python 3.10+ | 後端用 |
| Groq API key | 到 Groq 後台申請，用環境變數設定 |
| GPT-SoVITS | 啟動 `api_v2`，預設在 `http://127.0.0.1:9880` |
| 參考音檔 | 放在 `prompt/kurumi_daily_default.wav`，對應文字寫在 `server.py` 的 `prompt_text` |
| Live2D 模型 | 放在 `live2d/` 資料夾（`bust_10404_new.model3.json` 與相關檔案） |

> 專案**不包含** Live2D 模型、語音素材與角色美術。角色與作品版權屬於原權利人，請自行準備並遵守其使用規範。

## 安裝與啟動

1. 安裝後端套件

   ```bash
   pip install fastapi uvicorn groq requests pydantic
   ```

2. 設定 Groq API key（**不要寫進程式碼，也不要提交到 GitHub**）

   ```bash
   # Windows
   set GROQ_API_KEY=你的key
   # Linux / macOS
   export GROQ_API_KEY=你的key
   ```

3. 啟動 GPT-SoVITS 的 `api_v2`（監聽 9880）。

4. 啟動後端

   ```bash
   uvicorn server:app --port 8000
   ```

5. 用本地靜態伺服器開前端（Live2D 模型檔需要用 http 載入，不能直接雙擊開檔）

   ```bash
   python -m http.server 5500
   ```

   然後用瀏覽器開 `http://127.0.0.1:5500/index.html`。

## 使用方式

- **對話**：在下方輸入框打字、按 Enter。
- **AI 動作面板**：看這一次 AI 寫的動作腳本、重播上一段、調整幅度與方向、做自我校準。
- **調參面板**：手動拖 Live2D 參數，用來找出安全範圍。

### 自我校準（建議先做一次）

1. 打開頁面右上的「AI 動作」。
2. 按「開始校準（只補還沒做的）」。程式會一個參數一個參數截圖並請視覺模型描述。
3. 結果存到 `body_schema.json`，可以在面板文字框直接修改不準的描述與範圍，按「儲存修改」。
4. 可隨時按「停止」，之後再按「開始校準」會從沒做過的參數接著做。

校準要送出大量圖片（每個參數 3 張），容易碰到 Groq 免費額度上限，分幾次做即可。

## 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `GROQ_API_KEY` | （必填） | Groq API key |
| `KURUMI_THINK` | `none` | 推理強度：`none` / `low` / `medium`。越高動作越用心，但越慢 |
| `KURUMI_PROBE_MODEL` | 同聊天模型 | 校準（看圖）用的模型 |

## 專案結構

```
.
├── index.html          # 前端：Live2D 顯示、動作引擎、校準與調參面板
├── server.py           # 後端：Groq 對話、動作腳本整理、TTS、校準 API
├── body_schema.json    # 自我校準結果（AI 對自己身體的認知，可手動修改）
├── prompt/             # GPT-SoVITS 參考音檔（自行準備）
└── live2d/             # Live2D 模型檔（自行準備）
```

## 常見問題

- **回 429 / 額度不足**：Groq 免費方案有每分鐘與每日的 token 上限。校準可中斷續做；聊天太頻繁時稍等再送。
- **沒有動作、只有台詞**：模型該次沒輸出 JSON，後端會直接用台詞播放。可試 `KURUMI_THINK=low`。
- **手臂穿模**：在 `body_schema.json` 把該參數的 `comfy` 範圍縮小，或把 `usable` 設為 `false`。
- **動作方向相反**：到「AI 動作」面板勾選對應的「方向反轉」。
- **沒有聲音**：確認 GPT-SoVITS 已啟動、參考音檔路徑正確，以及瀏覽器允許播放聲音。

## 技術重點

- Groq `qwen/qwen3.8-27b`，使用 JSON 模式；失敗時逐步退回較保守的呼叫方式。
- 前端把 LLM 的關鍵影格建成每個參數的軌道，依音檔長度與每句字數換算時間，並與語音同步播放。
- 動作掛在 Live2D 物理運算之前，所以頭髮與裙擺會跟著頭和身體一起搖。
- 後端會把 AI 給的數值夾在校準得出的「自然範圍」內。

## 注意事項

- 請勿提交 API key。若不小心洩漏，立刻到後台撤銷並重新產生。
- 本專案為個人學習用途。

## 使用的技術

[Groq](https://groq.com/) · [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) · [FastAPI](https://fastapi.tiangolo.com/) · [PixiJS](https://pixijs.com/) · [pixi-live2d-display](https://github.com/guansss/pixi-live2d-display) · Live2D Cubism
