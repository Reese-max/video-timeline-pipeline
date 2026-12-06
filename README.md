# 影片資料庫時間軸管線

目前版本 `0.2.0`，採 [MIT License](LICENSE)；版本變更見 [CHANGELOG.md](CHANGELOG.md)。

目前實作的流程：

```text
VidBee 完成的本機影音（或影片 URL） → FFmpeg
                         ├─ 音訊片段 → Groq Whisper
                         └─ steipete slides／Tesseract → MiniMax M3
                                      ↓
                              時間軸合併 → MiniMax M3 摘要
```

## 專案邊界

目前刻意維持單一可執行入口；`pipeline.py` 內的函式依責任分成六段，避免為了分檔增加部署負擔：

```text
輸入／工作目錄
  ├─ yt-dlp：來源下載
  ├─ FFmpeg：ffprobe、音訊切段、固定間隔截圖
  ├─ native／steipete：畫面候選與 OCR
  ├─ Groq／MiniMax：逐字稿、視覺理解、摘要
  └─ transcript.srt／notes.md／knowledge.md：可回查輸出與 VidBee sidecar
```

每個工作目錄的雜湊只綁來源，讓同一支影片能在原工作目錄續跑；音訊、畫面與雲端產物各自用來源指紋、設定、模型及實際輸入判斷是否失效。JSON 與 Markdown 產物以暫存檔置換，避免中斷時留下半份索引。

根目錄中受版本控制的內容以入口、設定範例與既有知識庫快照為主；本機執行產物維持在固定位置，方便備份與清理：

| 類型 | 路徑 | Git |
|---|---|---|
| 程式與說明 | `pipeline.py`、`README.md`、`requirements.txt`、`.env.example` | 追蹤 |
| 既有知識庫快照 | `urls.txt`、`categories.json`、`digest.md` | 追蹤 |
| 每支影片與批次產物 | `jobs/`、`batches/` | 忽略 |
| RSS 狀態與驗證產物 | `rss/`、`canary/` | 忽略 |
| 本機索引與秘密 | `library.db`、`.env`、`.env.bak-*` | 忽略 |

`urls.txt`、`categories.json` 與 `digest.md` 已是版本庫的一部分，而且現有 CLI 會在根目錄讀寫這些預設檔名，因此不為了目錄外觀搬移。需要完全獨立的資料集時，使用 `--root <目錄>` 即可，不必複製程式。

多層快取讓中斷的批次可以直接續跑，不會重複付費：

| 產物 | 判準 |
|---|---|
| `source.probe.json` | 來源大小＋最後修改時間；未變就不重跑 `ffprobe` |
| `audio/`、`frames/`、`frame_candidates.json` | 來源指紋＋抽取設定；半份產物沒有 `.complete` 就清掉重做 |
| `transcription-cache/` | 音訊 SHA-256＋模型＋語言＋時間戳參數；失敗只重跑缺少的片段 |
| `vision-cache/` | 圖片 SHA-256＋時間戳＋OCR＋模型＋提示詞；失敗只重跑缺少的圖片 |
| `summary-cache/` | 提示詞版本＋模型＋實際輸入；超長內容逐段保存後再整合 |
| `library.db` 的 `index_state` | 時間軸、摘要與分類未變時，不再刪除並重建全文索引 |

Groq 轉錄與 MiniMax 畫面分析會同時執行；超長逐字稿的 MiniMax 分段摘要也會受限並行。`--workers` 預設／最多 4。不會為了速度切換到較不精確的 Whisper turbo。`--dry-run`／`--local-only` 不呼叫雲端，只在本機擷取畫面做 OCR 預覽（`--max-vision-frames N` 控制張數），這些畫面不會交給 MiniMax。MiniMax-M3 摘要使用官方 `thinking: {"type":"disabled"}` 直接回答，畫面分析仍保留 adaptive thinking。

 視覺分析只有一種方式：整支 MP4 經 MiniMax Files API 上傳後以 `video_url` 交給 MiniMax-M3 直接理解。整支影片分析改用 SSE 串流接收，避免長回應在非串流模式下遺失；串流超過 `MINIMAX_STREAM_IDLE_TIMEOUT_SECONDS`（預設 300 秒）沒有任何資料就視為斷線並重試，不會等滿整個請求時限。抽幀模式與抽幀備援已移除，設定 `ANALYZE_VISUAL_MODE=frames` 會直接報錯。可調 `ANALYZE_VIDEO_FPS`（0.2–5）與 `ANALYZE_VIDEO_DETAIL`（low|default|high）。2026-10-22 實測（同一支 59.2 秒影片、fps=1、MiniMax-M3 的 prompt tokens）：`default` 每格約 179、`high` 每格約 616（3.44 倍）、`low` 尚未量測故保守沿用 `default` 的 179。每格成本決定 36 萬 token 預算能撐多長，所以 fps 上限會依實際使用的 detail 計算：`ANALYZE_VIDEO_DETAIL=high` 時長片會自動降 fps（30 分鐘約 0.324 fps，仍在預算內），而不是照 `default` 的成本硬撐到超過 MiniMax 上限。**這個預算不是 MiniMax 的 100 萬 context，而是單一請求的影片輸入上限**：2026-10-22 A1 實測（同一支 25.5 分鐘影片、MiniMax-M3，`/v1/responses/input_tokens` 估算端點＋實際 chat 對照），`detail=high` 最後可通過值是 387,558 token、再多就被 `HTTP 400 invalid params, 410 (2013)` 拒絕，`detail=default` 最後可通過值是 394,629 token；`max_completion_tokens` 不計入（40 萬輸入＋52 萬輸出仍在 100 萬以內卻照樣被拒）。預算因此取 36 萬，留約 7% 餘裕。

長片預設改成**分段分析**（`MINIMAX_VIDEO_CHUNKING=on`）：當「要求的 fps × 影片長度 × 該 detail 每格 token」超過 36 萬 token 預算時，不再降低取樣率或畫質，而是先用 ffmpeg stream copy（不重新編碼）把影片切成多段，每段各自上傳與呼叫 MiniMax-M3（每段都維持原本要求的 fps 與 detail，每段都必須在預算內），再把各段結果合併回原片時間軸（時間碼加上該段實際起點、維持遞增，並標記 `chunk_index`／`chunk_start`；`timestamp_original` 保留模型原始回答不加偏移，`chunk_start` 已足以換算）。分段長度為 `floor(預算 × 0.9 ÷ (每格 token × fps) ÷ 60) × 60` 秒（至少 60 秒；`high`、1 fps 約 480 秒＝8 分鐘；`default`、1 fps 約 1800 秒＝30 分鐘），可用 `MINIMAX_VIDEO_CHUNK_SECONDS` 覆寫成更短的正整數秒（不得短於 60 秒，也不得超過依預算算出的上限；非法值直接報錯且不呼叫 MiniMax，**即使影片短到不需要分段也會報錯**）。單次請求（不分段）的長度上限同樣是 36 萬 token 預算：`high`、1 fps 最多約 584 秒（9.7 分鐘），`default`、1 fps 最多約 2011 秒（33 分鐘）；超過就改用分段，每段再各自套用上面的長度上限。分段期間 stdout 會印「· MiniMax 分段分析 k/n（mm:ss–mm:ss）」；每段至少一次上傳與一次呼叫（時間覆蓋不足的重試與畫面補漏可能再多 1–2 次呼叫），所以**成本與時間隨段數增加**。各段預設同時送出 3 段（`MINIMAX_VIDEO_CHUNK_WORKERS`，1 到 4 的整數，設 `1` 即逐段依序；非法值同樣直接報錯），合併結果仍依原片時間排序；同時進行的 MiniMax 請求最多為「`MCP_MAX_PARALLEL_JOBS` × 此值」。某段失敗後不再開始新的分段，已開始的分段會跑完，成功的寫入分段快取（仍會計費）；工作被取消或逾期時，進行中的請求照舊中斷，也不再開始新的分段。分段快取以「來源指紋＋該段起訖＋要求參數」為鍵，中途失敗重跑時已完成的分段直接取用快取、不重送；合併結果另寫入頂層快取（鍵含 `chunked` 與 `chunk_seconds`）。合併成功後整個 `minimax-chunks/` 會被刪除（分段檔對續跑沒有價值，重跑會重切）；失敗時保留分段檔，且 `media_retention.py` 的清理規則也涵蓋這些殘留分段。合併後的 observation 的 `source_video` 指向原片，另存 `chunk_source`（分段檔名）供追查。設 `MINIMAX_VIDEO_CHUNKING=off` 會回到舊行為：長片降 fps，`high` 長到連 0.2 fps 都超預算時再降為 `default`（stdout 會如實說明降為 `default` 後仍會超過），sampling 統計記錄實際使用的 detail 與原本要求的 detail（`detail`／`detail_requested`），並額外記錄 `chunked`／`chunk_seconds`／`chunk_count`（分段時另有 `analysis_methods` 與 `chunk_compressed`，顯示各段是否走壓縮路徑）。來源超過 Files API 約 512MB（或上傳因大小被拒）時，會先用 ffmpeg 壓到約 400–480MB 再重試；壓縮失敗或仍過大則該次畫面分析失敗（只保留逐字稿），不會改用抽幀；壓縮成功時以 `analysis_method=minimax_video_compressed` 標明。MiniMax 回應被截斷（`finish_reason=length`）時標示未完成、不寫入快取。`video_mp4` 的畫面時間碼一律是從 0 起算的原片秒數：提示詞要求事件覆蓋全片到片尾，解析接受純數字與 `MM:SS`／中文時間並丟棄無法解析的事件（不再靜默記為 0.0）；事件峰值不到 `min(片長-30 秒, 片長一半)` 或超出片長 30 秒以上時只重問一次（沿用已上傳的檔案 ID，短片豁免），仍對不上就以 `finish_reason=timestamp_coverage` 標示未完成、不寫入可重用快取。MCP `analysis/result.json` 只有在畫面無未完成標示、且逐字稿無剩餘斷層（`gap_check.remaining`）與補轉失敗（`backfill_errors`）時才會以 `status=complete` 寫入並被重用；否則記為未完成，重跑會再次呼叫模型。

`reasoning_split` 只改回傳格式，不能關閉推理。

2026-09-01 以同一支 8 秒公開合成影片、全新輸出目錄與真實 Groq／MiniMax API 實測：調整前兩次首跑為 17.003、23.049 秒；調整後為 14.352、18.732 秒，兩次平均約縮短 17%。Groq 轉錄僅 0.438–0.484 秒，剩餘波動主要在 MiniMax；這是小樣本觀察值，不是供應商延遲保證。兩次輸出皆有 2 段逐字稿、5 題問答、有效引用、`notes.md` 與 `transcript.srt`。

暖快取仍可避免重複付費：隔離的 10.2 秒本機樣本重跑由 1.383 秒降到 0.667 秒，不掛 profiler 為 0.380 秒。要強制重算雲端產物加 `--refresh`。

## 先做本地驗證

```powershell
cd 'C:\Users\Administrator\video-timeline-pipeline'
python -m unittest discover -s tests -v
python pipeline.py --self-test
python pipeline.py --video 'D:\path\to\video.mp4' --dry-run
python pipeline.py --video 'D:\path\to\video.mp4' --dry-run --slide-extractor steipete
```

`--dry-run` 不會下載、不會上傳、不會呼叫雲端 API，但會用本機 `ffprobe`／`ffmpeg` 產生音訊片段與候選截圖。輸出在 `jobs\<12字元雜湊>\`。

## 本機 Dashboard（選用，#6）

不需要 Node 前端建置；一般 CLI 不需安裝 Web 套件。使用既有資料目錄時，先停止該目錄的寫入工作、備份 `library.db`／`operations.db`，再明確初始化：

```powershell
python -X utf8 -m pip install -r requirements-web.txt
python pipeline.py --root 'C:\Data\VideoLibrary' --web-init
python pipeline.py --root 'C:\Data\VideoLibrary' --serve
```

開啟 `http://127.0.0.1:8080`。預設唯讀，只查本機索引、原 RSS 狀態及成本帳本；啟動不建立／升級資料庫、不啟動 worker、不下載模型、不分析影片或寄信。不相容索引顯示 `migration_required`。頁面提供今日／本週覆蓋、影片與證據分頁、全文搜尋、成本、工作與摘要。

需要明確排程語意搜尋、Ask、RSS 重排或凍結摘要寄送時，在目前 shell 設定私人 `WEB_TOKEN`（至少 32 字元）及所需 provider／收件者環境變數，再啟動：

```powershell
python pipeline.py --root 'C:\Data\VideoLibrary' --serve --web-writes
# 另一個已設定相同 provider 環境變數的 shell：每次只領取一筆後離開。
python pipeline.py --root 'C:\Data\VideoLibrary' --web-worker
```

於頁面的「操作授權」輸入自己的權杖；關頁後清除，瀏覽器不持久儲存它。Web 模式只讀取目前程序的環境變數，不自動載入資料目錄的 `.env`。排入成功回傳 202／task ID，必須另行執行 worker；輪詢或重整頁面不執行工作。未知傳輸不自動重送，取消只停止後續步驟，不保證退費。摘要先本機預覽，再確認 `digest_id + revision + payload_hash`；接受僅代表「供應商已接受」。

遠端需同時指定 `--allow-remote`、有效 `WEB_TOKEN`、`--web-origin https://...` 與 `--web-trusted-proxy <確切IP>`，並由管理者設定可信 TLS 反向代理及防火牆。缺少任何條件即拒絕啟動，不能直接開放未加密服務。

[完整操作與驗收](docs/dashboard.md) 包含 API 限制、既有佇列語意、故障恢復、合成資料效能及尚未驗證範圍。

## ChatGPT 網頁 MCP 影片摘要

`mcp_server.py` 是 ChatGPT Apps/MCP 入口：公開影片 URL → 既有下載器 → FFmpeg 分段 → Groq 語音辨識／MiniMax 整支影片畫面分析 → ChatGPT 根據工具證據整理時間軸。v14 widget 在準備完成後自動同時啟動伺服器分析（A）與 Drive 上傳（B，已設定時），兩者互不等待；widget 看著分析跑完（含 widget 被 ChatGPT 重新掛載後接手輪詢）且有證據時，自動送出一次「交給 ChatGPT 整理」要求，部分完成也會送；手動開始／重試／續跑、重新開啟時已完成的分析不會自動送（部分完成送過後，手動重試的完整結果仍可按鈕送出），已送過的回執也不重送。CLI 的 MiniMax 摘要流程不變；MCP 不另呼叫 MiniMax 產生摘要。影片放在 Git 忽略的 `mcp_jobs\`，工作佇列及簽章金鑰在私有 `.video-state/`。

### 私人影片：上傳 MP4 後由伺服器分析

Facebook 私人影片或登入牆導致網址無法下載時，先把 MP4 上傳至 ChatGPT，再呼叫 `prepare_uploaded_video`；`file` 使用與 `ingest_video_segments` 相同的 OpenAI 檔案參數機制（`openai/fileParams: ["file"]`），必須傳入宿主提供的完整引用，不能拿公開影片網址冒充：

```json
{
  "file": {
    "file_id": "file-由宿主提供",
    "download_url": "https://files.oaiusercontent.com/由宿主提供的暫時下載路徑",
    "file_name": "私人影片.mp4",
    "mime_type": "video/mp4"
  },
  "segment_seconds": 120,
  "background": true
}
```

`file_name`／`mime_type` 可省略，`max_segments` 預設不限（仍受伺服器設定限制）。背景呼叫沿用既有 `prepare` 工作佇列，先回 `operation_id`，用 `get_video_job` 輪詢；下載完成並算出內容 SHA-256 後才會有 `job_id`。完成後以該 ID 呼叫 `analyze_prepared_video`，取得 ASR 與 MiniMax 畫面證據，再交給 ChatGPT 整理；已開啟 widget 時由 widget 自動啟動，避免重複呼叫。選用 Drive 與 `get_prepared_video` 還原流程均沿用原入口。`ingest_video_segments` 仍只確認檔案引用，不執行這條伺服器分析流程。

下載只接受 HTTPS／443，主機名稱必須**完整相符**於 `UPLOAD_ALLOWED_HOSTS`（逗號分隔、不支援萬用字元或自動包含子網域）；既有引用正規化沒有主機清單，因此保守預設僅 `files.oaiusercontent.com`。若宿主使用其他下載主機，管理者須明確將該可信主機加入，例如 `UPLOAD_ALLOWED_HOSTS=files.oaiusercontent.com,另一個可信主機`；每次重新導向都重新核對，最多 5 次。不傳送 Cookie、帳密或環境中的代理／`.netrc` 憑證。連線逾時 10 秒、單次讀取逾時 30 秒，整體下載沿用 `VIDEO_API_TIMEOUT_SECONDS`（預設 900 秒）與背景工作期限。

影片串流寫入 `mcp_jobs/.upload-*` 暫存目錄，沿用 `MCP_MAX_SOURCE_MB`（預設 **512 MiB**）硬上限及儲存空間檢查，失敗會清掉當次暫存檔。行程中斷遺留的暫存目錄會在下次上傳的容量檢查前，取得該暫存工作的個別鎖後清理；僅處理超過 `max(900, MCP_JOB_TIMEOUT_SECONDS)` 秒且未連結至其他路徑的 `.upload-*` 目錄。容量不足或原片搬移失敗不會留下新建的空工作目錄。格式異常的下載網址與 ffprobe JSON 會回傳繁體中文錯誤。伺服器以 ffprobe 限定本機 MP4/MOV 容器並確認有視訊串流，音軌可省略；不依副檔名或 MIME 宣稱判定成功。內容 SHA-256 經 `pipeline.job_key("upload://<sha256>")` 產生既有格式的 12 碼 job ID：相同 bytes 即使檔名／file ID 不同也共用工作，同樣分段設定重用完成產物；修改分段設定會在同一工作重建分段。每次新引用仍須下載 bytes 才能核對內容。

`source.mp4`、`source.info.json`、`source.probe.json`、分段、預覽與 manifest 與網址工作相容；來源記為 `upload://<sha256>`，不是公開可瀏覽網址。`source.info.json` 與 manifest 的 `source` 保存首次準備的 `source_type="upload"`、原始 `file_name`、`file_id`、`sha256`，不保存暫時下載網址。背景佇列的私人 `.video-state/` 會保存下載引用以便執行／續跑；網址過期時須重新上傳並重新準備。正式 ChatGPT 檔案交接與線上供應商分析仍需部署後驗收。

### v17：介面視覺更新

widget 改為卡片式版面：標題區、主要動作按鈕（「交給 ChatGPT 整理」為主按鈕）、狀態提示框、缺漏提醒框，證據列的時間碼改為可點的標籤，逐字稿／畫面觀察以不同顏色區分；淺色、深色（依 ChatGPT 的 `window.openai.theme`，沒有時依系統設定）與 320px 手機寬度都可讀。Drive 原片交接區把「一鍵複製」與「開新一般對話」合成主按鈕「複製並開新一般對話」：先複製，再嘗試開新分頁並顯示開新對話連結（瀏覽器擋下分頁時按連結）；複製失敗時不開分頁，改全選交接內容並顯示同一個連結；保留次要的「只複製」。其餘元素 id、按鈕文字與證據列子元素順序不變，行為與 v16 相同。UI URI 升為 `ui://video-timeline-pipeline/v17-<媒體網址 hash>.html`，保留 v15、v16 URI 回傳目前的 widget。

### v16：MiniMax 不穩時仍一次到位、升版免重新整理工具

依 job `c9289f71a482` 實測（MiniMax 連續 4 次 HTTP 529）：語音可靠、畫面失敗的 A 報告也免摘要自動上傳 Drive（見下方 v15 報告段的 `speech_only`），B 第二步因此讀得到 A 的語音。widget 對所有可自動上傳的報告持續追蹤狀態、在分析缺語音或缺畫面時提示「建議加跑 B」；複製交接內容或合併指令被宿主擋下時，改用 `execCommand` 複製，仍失敗就全選文字框請使用者按 Ctrl+C。

UI URI 升為 `ui://video-timeline-pipeline/v16-<媒體網址 hash>.html`，並保留前兩版（v14、v15）URI 回傳目前的 widget：10-20 部署日誌顯示 ChatGPT 在「重新整理工具」前仍讀舊 URI，找不到就顯示「無法開啟應用程式」。保留舊 URI 後不必先重新整理；實際 ChatGPT 行為仍待部署後驗證，若仍看到舊介面再到外掛設定按「重新整理工具」。

成本帳本：HTTP 429／529 這類供應商明確拒絕、未做任何工作的嘗試記為 `cost_status=zero_rejected`、金額 0，不佔每日預算；其他失敗照舊保留估計值。MiniMax 同一份影片 24 小時內重跑時重用已上傳的 `file_id`（官方保留 7 天），紀錄放在分析工作目錄；重用的 id 被拒（非過載／限流）時重新上傳一次。MiniMax 回 529（過載，code 2064）時隔 30 秒、再隔 90 秒各重試一次，三次都被拒才走只含語音的報告（A1 2026-11 實測約三成畫面分析請求遇到 529）。

### v15：背景工作、可核對證據與儲存管理

準備／分析／Drive 工具支援 `background=true`；可用 `get_video_job` 查進度，`cancel_video_job` 取消，`resume_video_job` 續跑，`get_prepared_video` 恢復結果及更新下載網址。新介面使用背景模式，舊客戶端的同步預設仍相容。準備完成後 widget 自動同時送出分析與 Drive 背景工作（Drive 先送；paired worker 允許同一 job 的分析與 Drive 片段上傳並行，最多兩個 worker；其他工作依佇列排程）；未設定 Drive 時只自動跑分析。兩路互不等待、失敗隔離；手動按鈕保留重試入口。widget 沒有掛載或沒有啟動分析時，伺服器也會在準備完成約 `MCP_ANALYSIS_FALLBACK_SECONDS` 秒後自行排入一次分析（預設 120 秒、**預設啟用**，只在之後 30 分鐘內生效；設 `0` 停用），已有任何 analyze 紀錄或分析檔案、或同步分析進行中的工作不重複啟動。`get_prepared_video` 與已完成的 prepare 工作會回 `analysis_state`（`completed`／`queued`／`running`／`failed`／`not_started`，附 `operation_id`、`auto_start_in_seconds`、`user_message` 與 `next_steps`），模型應轉述 `user_message` 並照 `next_steps` 做，分析完成前不得依標題或貼文文字摘要內容。交接內容只放檔案 ID／網址／大小與原片分段時間，不含任何 A 的結果，並提供「一鍵複製」與「開新一般對話」。
取消或恢復 A 只調整 A 的輪詢，Drive 交接仍繼續；重新取得狀態會獨立恢復兩路輪詢，純讀取不會重新送出分析或上傳。

非 widget 客戶端（Claude／Gemini 網頁版等 `clientInfo.name` 不含 `openai`／`chatgpt` 的連線）在 `tools/list` 不會看到 `ui.resourceUri` 與 `openai/outputTemplate` 這類 widget 中介資料，也不需自行編排 prepare → 輪詢 → analyze → 輪詢 → `get_prepared_video` 五步：改用一次到位的 `analyze_video_url(url, upload_drive=true, wait_seconds=50)` 即可。它固定沿用 prepare 的預設分段（120 秒、`MCP_MAX_SEGMENTS`），同一 URL 的 job_id 與 `prepare_video_for_chatgpt(background=true)` 完全相同，重複呼叫會接續同一個工作而不是重送；`wait_seconds` 夾在 0–110，逾時回 `status=running` 與進行中階段，照 `next_step` 用同一 URL 再呼叫即可。準備或分析失敗沿用 `error_code`／`user_message`／`next_steps`；最近一次分析已 failed 時回錯誤而不無限重送。`upload_drive=false` 時不排 Drive 上傳；分析完成時回 `status=complete` 與 `get_prepared_video` 同一份快照（prepared、analysis、drive、report、operations），模型只能依逐字稿與畫面時間軸作答，不得憑標題或記憶描述影片。Claude 網頁版直接說「幫我整理這支影片重點」即可；Gemini 網頁版需 `@Video Timeline Pipeline` 叫出工具。

A 分析完成時，本機產生 `A_server_analysis.md`（逐字稿、畫面時間軸、品質與待整理摘要），widget 自動取得報告快照，依目前證據與報告狀態顯示自動上傳或待整理摘要。「交給 ChatGPT 整理」要求 ChatGPT 先讀取目前證據與報告綁定，再呼叫 `finalize_analysis_report` 提交摘要及來源註記；也可在 widget 明確填寫後提交。影片片段已在 Drive 且兩路 worker 已停止時，排入獨立的報告上傳工作，放進同一個 Drive 資料夾：分析證據完整且不需覆核（`evidence_status=complete`、`quality.status=evidence_available`）時不必等摘要，直接上傳純證據版；畫面分析失敗但語音完整可靠（`visual_status=error`、`audio_status=complete`、`speech_reliable=true`、逐字稿無缺口）時標 `evidence_scope=speech_only`，報告開頭註明只含語音，同樣免摘要上傳；其餘情況仍要先有 `summary_status=caller_submitted`。之後再提交摘要會另外上傳一份同名新版（只差摘要段）。B 交接內容已含第二步：B 先獨立輸出，再自行讀取同資料夾的 A 報告合併；A 尚未就緒才需要貼合併指令。合併規則：畫面文字與數字採 B，A 的不同讀法放附錄；講話內容採 A，A 的 `quality.speech_reliable=false`（逐字稿只有低信心的片尾套語〔avg_logprob < -0.3〕、只有符號或沒有語音）時寫「沒有可信的語音內容」、A 的語音文字只列附錄，並在分析結果提示建議加跑 B（`quality.route_b_reasons` 列出缺少的是語音、逐字稿或畫面）。可免摘要上傳的報告在快照中顯示 `awaiting_segments`，widget 會自動追蹤到上傳完成。widget 追蹤 queued／running 報告；`report_ready` 且 `verified` 時顯示「A 已完成」並啟用「複製合併指令」。指令以「合併：」開頭，保留 file_id、SHA-256 與未獨立驗證聲明。

報告內容與 `analysis_sha256` 取自同一次讀取的原始 `analysis/result.json`；不可靠時間碼只在 widget／工具顯示時清為 `null`，不改寫原始證據或阻擋報告排隊。提交摘要保留原始逐字稿、畫面時間軸與品質段；核對時僅容許相同的顯示正規化，來源、逐字稿或畫面證據改變時仍拒絕綁定。

畫面由 MiniMax 讀取整支影片，舊版抽幀結果讀取時會被剔除並要求重新分析。快取比對來源 SHA-256、模型、語言、後端、整片分析設定及程式版本。介面可切換逐字稿／畫面觀察、點時間碼核對原片，並顯示證據缺漏限制。

簽名下載網址預設 24 小時有效；受管媒體預設保留七天，總量 20 GiB、單工作 4 GiB、保留至少 1 GiB 空間。清理需 `MCP_STORAGE_CLEANUP_ENABLED=1`，只處理已明確納管且到期的工作，保護執行中工作及有效分享。舊工作不會在部署時被批次納管。設定、相容性及驗證界線詳見 [操作說明](docs/video-mcp-operations.md)。

v15 修正摘要早於 Drive 上傳完成時的狀態追蹤：`caller_submitted` 報告若仍為 `awaiting_segments`，widget 以 1–10 秒退避唯讀查詢目前快照，取得報告工作後接續原有輪詢。最多查詢 60 次；超過次數、查詢失敗或報告綁定不符時停止並提示「重新取得狀態」，不重送摘要或上傳。切換影片或關閉介面會丟棄舊查詢結果。這些離線回歸不代表 #58 的真實 Drive／ChatGPT 驗收已完成。

UI URI 曾升為 `ui://video-timeline-pipeline/v15-<媒體網址 hash>.html`（現行版本見上方 v16）。以下 v8–v14 段落保留歷史修復紀錄。

v14 的可收合「實驗：存到 ChatGPT 檔案庫（#59）」只在使用者點擊分段按鈕後下載 MP4，再以宿主 `uploadFile(file, { library: true })` 上傳；一般上傳備援也必須另行點擊，不自動重送。這是選用的用戶端路徑，主流程維持既有伺服器分析。畫面顯示 fileId、大小、耗時、現算 SHA-256 與是否取得下載網址，不顯示或保存簽章網址。另按「請模型讀這個檔案」才將檔案 ID 加入模型可見狀態並送出追問；缺少宿主 API 時顯示能力診斷。成功回傳不代表檔案已出現在檔案庫或模型能讀取：大小／型別上限、真實錯誤格式及 library 不可用時的行為均未驗證，需在真實 ChatGPT 工作階段測試。
v19 保留 v18 上傳當下保存的片段範圍與驗證點換算，並在「請模型讀這個檔案」取得新的 HTTPS `getFileDownloadUrl`，明確呼叫 `ingest_video_segments`；回執的數量與 ID 必須相符，才公開模型檔案 ID 並送出追問。缺能力、無效引用、失敗或過期工作會停止。UI URI 為 `ui://video-timeline-pipeline/v19-<媒體網址 hash>.html`，保留 v17／v18 URI 相容。這仍不證明模型能讀取 MP4／影格，真實 host 驗收尚未完成。

v20 修正同一工作較舊 A 報告的延遲通知覆蓋新版摘要狀態：通知只觸發 `get_prepared_video` 唯讀核對，目前報告快照確認前不提供舊合併指令；較早發出的快照、已移除報告與讀取失敗都不會恢復舊報告的複製能力。明確提交摘要後也先讀回目前報告，不靠通知順序推定新版。這不重送摘要、分析或 Drive 上傳。UI URI 升為 `ui://video-timeline-pipeline/v20-<媒體網址 hash>.html`，保留 v18／v19 URI 相容。#58 仍需真實 Drive 同資料夾、ChatGPT 完成顯示與實際複製／合併驗收；離線回歸不替代這些條件。

`ingest_video_segments` 的 `files` 使用既有 `openai/fileParams`，每筆必須有 `file_id` 與 HTTPS `download_url`，可附 `mime_type`／`file_name`。選用 `segment_ranges` 依檔案索引對應有限的 `start_seconds`／`end_seconds`，起點不小於零、終點大於起點；缺少範圍時不猜測。回傳只確認引用格式，沒有下載、寄送或付費分析，且不回傳暫時網址。模型仍須讀取實際內容，讀不到就停止，不能以 metadata 摘要代替。

畫面補漏（#56／#105）逐次驗證回應時間碼，保留提示時段兩端的事件，並在合併後重新檢查每個間隔（含片頭、片尾及 chunk 接點）不超過 30 秒。片尾事件不能豁免較長的空檔；不可靠時間碼不能填補覆蓋。剩餘範圍記入 `unanswered_gap_windows`，保留已有畫面但整體標示未完成，不寫入可重用視覺快取，也不登記為完成通知。舊 gap receipt 需重算；這不保證模型的實際畫面／時間對齊，原始媒體驗收另列。

### 來源檢查與下載錯誤

來源可能不是公開影片或下載器可能不支援時，先呼叫 `probe_video_source(url)`，再決定是否呼叫 `prepare_video_for_chatgpt`。Probe 使用相同 URL 驗證、YouTube 代理設定，以及 Facebook／Instagram 公開抓取、Chrome impersonation 與既有 cookie 授權重試邏輯；Instagram 也沿用 `YTDLP_INSTAGRAM_USER_AGENT`。不建立工作或下載媒體，停用 yt-dlp 快取與附加檔案輸出，cookie 僅在記憶體中使用且不回寫。外部 JavaScript runtime、外掛或瀏覽器 cookie 擷取仍可能產生自己的檔案，目前沒有作業系統層級的唯讀檔案系統隔離。檢查預算最多 45 秒（`VIDEO_PROCESS_TIMEOUT_SECONDS` 較短時沿用較短時間）。

成功回傳 `status=ok`、`title`、`duration_seconds`、`extractor`、`uploader`、`is_live`／`live_status`、`availability`、`webpage_url`、`selected_format` 與 `estimated_filesize_bytes`。格式沿用實際下載的 yt-dlp 選擇；分離影音的大小會合計，缺少大小資訊時回傳 `null`，不猜測。一般下載與 probe 保留使用者 yt-dlp 設定檔及外掛行為，例如 `~/.config/yt-dlp/config` 中的 `--js-runtimes deno`、格式與代理設定；明確傳入的命令列選項仍優先。Facebook／Instagram 延續既有專用路徑：停用主機設定檔及外掛，先公開檢查，再依各自的 `YTDLP_FACEBOOK_COOKIE_FILE`／`YTDLP_INSTAGRAM_COOKIE_FILE` 重試。**Metadata 成功不代表實際影音下載成功**，例如 YouTube 仍可能在下載影片資料時回傳 403。

Probe 失敗（`status=error`）、同步準備失敗，以及 `get_video_job` 讀取的背景準備失敗，都提供 `error_code`、`retryable`、繁中 `user_message`／`next_steps` 與最多 500 字元的 `raw_error`。原有 `status`／`error` 保留；`retryable=true` 表示環境恢復或等待後可以重試，不會自動重送工作。模型應轉述 `user_message` 與 `next_steps`，不要自行推測原因。

| error_code | 意義／建議處理 |
| --- | --- |
| `LOGIN_REQUIRED_OR_PRIVATE` | 可能非公開、需登入或頁面格式變更；以無痕視窗確認免登入播放，否則上傳 MP4。Facebook 的 `Cannot parse data` 歸此類，不能據此斷言一定是私人影片。 |
| `BOT_CHECK` | 來源要求機器人驗證；檢查下載出口或上傳 MP4。 |
| `PROXY_UNREACHABLE` | 代理連線失敗；請管理員確認代理主機及服務恢復後重試。 |
| `FORBIDDEN_403` | 影片資料存取被拒絕；檢查下載器的存取要求，不能僅憑 403 斷言原因，YouTube 可能需要 GVS PO token。 |
| `UNSUPPORTED_URL` | 下載器不支援；提供原始影片頁面或上傳 MP4。 |
| `VIDEO_UNAVAILABLE` | 來源表示影片無法使用；確認公開可用性。 |
| `AGE_RESTRICTED` | 年齡限制；確認使用權後上傳 MP4。 |
| `GEO_BLOCKED` | 地區限制；確認來源的地區可用性。 |
| `RATE_LIMITED` | 來源限制頻率；等待並降低頻率後重試。 |
| `FILE_TOO_LARGE` | 超過大小上限；縮小影片或縮短片段。 |
| `TIMEOUT` | 超過等待時間；稍後重試，持續發生時檢查來源連線。 |
| `UNKNOWN` | 證據不足；保留原始錯誤供管理員檢查。 |

不建議為了私人／登入限定影片將 cookies 新增到伺服器。上述檢查不呼叫 Bright Data／Apify 或其他計費服務。離線回歸：`python -m pytest -q tests/test_source_probe.py`。

### MCP 影音暫存保留 7 天（有 Drive 完整備份時改為分析後清理）

有設定 Google Drive 時，Drive 是影片的長期保存處：Drive 工作會連同整支原片一起上傳並以大小與 SHA-256 驗證，送出背景分析時也會自動排入 Drive 工作；不想上傳可在呼叫 `analyze_prepared_video` 時傳 `upload_drive=false`（片段不在 Drive 時後續的報告上傳也會一併略過）。備份完整的工作不必等 7 天：分析已有結果、播放連結都已過期、最後一次準備／分析超過 `MCP_DRIVE_BACKED_GRACE_SECONDS`（預設 1 小時），且 Drive 端逐檔確認未刪除、位元組相同時，就刪除本機媒體。之後重新準備、分析或上傳報告時會自動從 Drive 取回並驗證，原有分析快取仍可沿用。建議排程每小時執行一次。

設定 `MCP_DRIVE_VIDEO_RETENTION_DAYS`（未設或 `0` 表示永久保留）後，同一個排程會把上傳超過該天數的 Drive 影片（整支原片與分段，不含 A 報告）移到 Drive 垃圾桶；從該工作最後一次上傳起算，排隊中或執行中的工作不動，讀不到 Drive 清單時也不動。Google 會在 30 天後清空垃圾桶，期間檔案仍佔用空間。本機媒體已清理的工作之後要重新分析，只能從原網址重新下載；本機還留著媒體的工作則回到下面的 7 天規則。

設定 `MCP_PREPARED_RETENTION_DAYS`（未設或 `0` 表示一直留著）後，同一個排程也會清理「只準備、沒有分析結果」的工作：工作內最後寫入與最後使用都超過該天數、播放連結已過期時，刪除本機影片、分段與預覽圖，紀錄保留；有沒有 Drive 備份都適用。之後要用得重新準備（有完整 Drive 備份時從 Drive 還原，否則從原網址重新下載）。

`media_retention.py` 預設只預覽；加 `--apply` 才刪除。只處理準備及分析皆完成、來源指紋一致、品質為 `evidence_available`，且工作內最後檔案寫入已**超過 7 天**的工作。這是保守的完成時間判定，後續寫入會重新延長保留期。失敗（之後同一請求已重跑完成者除外）、未完成、需要覆核、有 Drive 交接紀錄（Drive 影片已移到垃圾桶者除外）、`.keep-media`、下載暫存或連結的工作全部保留。

```bash
cd /home/box/video-timeline-pipeline
.venv/bin/python media_retention.py --jobs-root /home/box/video-timeline-pipeline/mcp_jobs
.venv/bin/python media_retention.py --jobs-root /home/box/video-timeline-pipeline/mcp_jobs --apply
```

只刪除明確命名的來源影片、MP4 分段、音訊與影格檔案；不刪工作目錄、摘要、逐字稿、JSON 紀錄、付費回執或 Google Drive 檔案。刪除紀錄留在各工作的 `media-retention.json`；刪除無法復原，原有媒體網址會失效，可重新下載來源影片。清理與 MCP 共用跨程序工作鎖，忙碌時跳過、不排隊。**啟用排程前必須先部署並重啟新版 MCP**，不可讓不認識共享鎖的舊程序與清理同時執行。可排每日台灣時間 03:00 先預覽再執行；程式本身不會安裝排程。安全回歸：`python -m unittest discover -s tests -p test_media_retention.py -v`。

先在隔離環境安裝依賴（FFmpeg／ffprobe 仍需在 PATH）：

```powershell
cd 'C:\Users\Administrator\video-timeline-pipeline'
python -m venv .venv
.\.venv\Scripts\python -X utf8 -m pip install -r requirements.txt
```

啟動本機 MCP：

```powershell
$env:MCP_PUBLIC_BASE_URL = 'https://你的 HTTPS tunnel 網址'
$env:MCP_MEDIA_BASE_URL = 'https://可由 ChatGPT 存取的公開 HTTPS 網址'
$env:MCP_HOST = '127.0.0.1'
$env:MCP_PORT = '8787'
.\.venv\Scripts\python mcp_server.py
```

本機檢查：`Invoke-RestMethod http://127.0.0.1:8787/health`；ChatGPT Developer Mode 則新增 MCP app，填入 MCP tunnel 網址加 `/mcp`。需在 MCP 主機設定既有的 `GROQ_API_KEY` 與 `MINIMAX_SUBSCRIPTION_KEY`。`MCP_MEDIA_BASE_URL` 僅供預覽／分段連結使用；主流程不透過瀏覽器抓取 MP4。分析工具回傳來源大小／SHA-256、逐字稿與整支影片畫面時間軸，再由 widget 送出 ChatGPT 整理要求；這不是 ChatGPT 親自讀取 MP4。`ingest_video_segments` 保留舊 API 相容，但新 widget 不呼叫它。

v11 的 `quality` 是保守證據檢查，不是準確率評分：分析階段失敗、有音軌卻無可用逐字稿、缺畫面描述、未完成回應，或畫面自報信心缺漏／不高於 0.5，會回傳 `needs_review`。沒有音軌不是 ASR 失敗。模型自報信心未經校準，即使 `evidence_available` 也不保證內容正確；畫面是抽樣，非逐幀檢視。品質不足時不送出一般摘要要求，改走自動上傳的 Drive 原片覆核交接內容（B 路線：一般對話用官方 connector 讀原片，保持獨立）；「開始分析」「上傳到我的 Drive」按鈕保留手動重試入口。若 ChatGPT 整理時發現矛盾或使用者認為品質差，也走此入口。工具例外或 Drive 失敗時明確停止，保留重試入口，不把 metadata 當成讀取成功。

v9 修正 developer MCP 與官方 Drive 的交接邊界：不在原對話送出 Drive 讀取／摘要 follow-up；先開啟未啟用 developer MCP 的一般 ChatGPT 對話，選擇官方 Google Drive，再貼上 widget 的交接內容（job ID、全部檔案 ID／網址／大小與原片分段時間）。新對話須實際取得 bytes、記錄大小／SHA-256 並解碼，不能把 `drive_ready` 當成讀取成功。一般對話連結不會自動改變帳號的 developer mode 或連線設定，使用者需確認對話類型。登入、OAuth、Drive 檔案權限均未變更。UI URI 含媒體網址 SHA-256 前 12 碼，避免換網址後仍使用舊 CSP 快取。

準備、分析與 Drive 的同步呼叫在無法立即執行時會自動進入持久化背景佇列，回傳 `status=queued`、`operation_id` 與 `retry_after_seconds`；請以 `get_video_job` 輪詢，不要重新提交。只有 deployment-draining 等拒絕新工作的狀態仍回傳 `status=busy`、`error_code=MCP_BUSY`。widget 顯示排隊順位，並持續等待報告前置工作；報告輪詢最久等待伺服器設定的工作時限，間隔最多 10 秒，不會自動重送摘要或上傳。Drive 或 ChatGPT follow-up 失敗時沿用既有分析結果，不重跑付費分析。切換 job 後不採用舊工作的延遲回應。部署後需重新整理外掛動作並建立新 widget；歷史 widget 不會自動更新。`node tests/test_widget_handoff.cjs` 驗證流程與競態，不代表真實模型品質或網頁端驗收。

監督啟動器預設讓媒體網址沿用固定的 `MCP_PUBLIC_BASE_URL`，避免 Cloudflare Quick Tunnel 換名後，長時間運作的 MCP 仍回傳已失效的影片網址。既有 `MCP_MEDIA_BASE_URL` 明確設定仍優先；需要 Quick Tunnel 時可明確設 `MCP_USE_QUICK_TUNNEL=1`，此模式仍需要在網址變更後受控重載 MCP 並建立新 widget。歷史 widget 的舊網址不會自動更新。

新 tunnel 啟動會給遠端 DNS 負快取傳播時間：`MCP_MEDIA_STARTUP_ATTEMPTS` 預設 300 次（允許 1–900），每次失敗間隔 1 秒、單次連線最多 10 秒。不再僅因啟動頭一分鐘尚未解析就換掉已註冊的 tunnel。這是啟動等待，不會放寬 TLS 驗證，也不會改寫系統 DNS。

媒體 tunnel worker 現在會驗證 DNS／TLS 後才發佈網址，每 30 秒檢查公開 `/health`；連續三次失敗才重建自己的 cloudflared 子行程。來源服務尚未啟動／故障或公開端 HTTP 429 不會觸發無效的 tunnel 重建。tunnel 不可用時，啟動器忽略舊網址並退回 MCP 原有公開 origin，保留 MCP／Drive 功能，不宣稱原生附件已恢復；現有 MCP 若仍持有不同的媒體網址，啟動器回傳非零，不強制中斷正在處理的影片。網址更換後，仍須受控重載 MCP、重新整理 ChatGPT 動作並 prepare 新 widget，才能更新確切的 CSP 網域；舊 widget 須使用 Drive 交接。回歸檢查（Linux／WSL）：`python3 -m unittest discover -s tests -p test_media_tunnel.py -v`。這不等於外部 ChatGPT 能下載 MP4 的驗收；[Quick Tunnels 官方不提供 SLA，僅供開發測試](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)，固定網域部署需另行設定 named tunnel。本次不新增網域或更動公開入口。

Funnel 主機名變更後，ChatGPT 外掛清單可能殘留「Video Timeline Pipeline - Cursor Fixed」（Workspace upload，包著已刪除的 grokbot-2 App）：其選單只有編輯／下載 ZIP／上傳新版本，沒有刪除入口（#60）。該項目未安裝、不會被呼叫（2026-10-08 觀察），只是留在清單上，不影響新連線；保持未安裝即可。請改用新建立的連線，並在重新整理外掛動作後 prepare 新 widget。

v7 修正跨工作狀態：切換 job 時立即替換 model context、清除舊附件 ID，並以工作快照及遞增版本隔離非同步結果（包含 A → B → A）。舊作業回傳或失敗不得覆寫目前 context、送出摘要要求或改寫目前錯誤；待舊呼叫結束後僅啟動最新工作。已送出的上傳可能在遠端完成，但過期結果會被丟棄，不刪除已建立的檔案。Drive 回應的 job_id 必須吻合；資料型交接回應不會當成新影片。回歸測試：`node tests/test_widget_handoff.cjs`。UI URI 按 [官方快取規則](https://developers.openai.com/plugins/build/chatgpt-ui#embed-the-component-in-the-server-response) 升版為 `ui://video-timeline-pipeline/v7.html`。

v8 保留 v7 的工作隔離，下載期限改為涵蓋 HTTP 回應與完整 `blob()` 讀取；內容串流卡住也會在 30 秒中止並走 Drive fallback。UI URI 為 `ui://video-timeline-pipeline/v8.html`。時間軸改讀 FFmpeg `segments.csv` 的實際 muxer 起訖（非 `index × segment_seconds`），並停用負時間戳自動平移，避免編碼延遲造成偏移；manifest 升為 v2，重新 prepare 時會重建舊估算快取。超過 999 的分段使用數字排序，媒體與預覽路由亦接受較長索引。

Drive 上傳以 1 MiB 分塊；遇到斷線、HTTP 429／5xx，最多退避重試三次，先查詢同一 resumable session 的已接收範圍，再續傳，避免盲目重建檔案。回歸檢查：`node tests/test_widget_handoff.cjs` 與 `python -m unittest discover -s tests -p test_mcp_server.py -v`。

跨呼叫重試也保留進度：採 [Google Drive 預先配置 ID](https://developers.google.com/workspace/drive/api/guides/manage-uploads#use_a_pre-generated_id_to_upload_files)，先原子保存 ID 再建立資料夾／影片。每次重用都重新讀取 Drive，確認未進垃圾桶、大小、SHA-256 與父資料夾；403／網路錯誤會停止，不把它當成不存在。已刪除或被修改的檔案會建立新 ID，不覆寫原檔。只有全部驗證成功才標示 `drive_ready`。舊版未記錄的孤立上傳不會自動刪除。每個影片使用跨進程 job 鎖與 JSON checkpoint；共用 Drive 資料夾的尋找／ID 保留另有短範圍跨進程鎖，檔案上傳仍可並行。

`MCP_MAX_PARALLEL_JOBS` 控制同時處理的不同影片數，預設 **2**，最小 **1**；非法值會記錄警告並退回 2。設為 **1** 恢復舊版一次一支影片的行為（同影片 analyze＋Drive 仍可配對並行）。提高上限會增加 CPU、記憶體與磁碟負載；2 核主機建議先維持 2，記憶體不足或使用本機語音辨識時可設 1。同步呼叫無法立即執行時會自動排隊；收到 `status=queued` 後用 `get_video_job` 輪詢，不必重新提交。排隊結果包含 `queue_position`、`running_count`、`parallel_limit`。

可用環境變數：`MCP_MAX_SOURCE_MB`（預設 512）、`MCP_MAX_SEGMENT_SECONDS`（預設 600）、`MCP_MAX_SEGMENTS`（預設 0，不限段數；設為正整數後，省略 `max_segments` 也不會繞過伺服器上限）、`MCP_MIN_FREE_MB`（預設保留 1024 MiB）、`MCP_ROOT`（預設 repo 根目錄）、`MCP_SEGMENT_MODE`（預設 `copy`，見下）、`MCP_SEGMENT_MAX_LONG_SIDE`（預設 1280）、`MCP_SEGMENT_X264_PRESET`（預設 `veryfast`）、`TRANSCRIBE_BACKEND`（`groq` 或 `local`）、`GROQ_ASR_MODEL`、`MINIMAX_MODEL`。工具的 `max_segments` 預設仍不設上限。

### Drive 檔案排版：只有一個「Video Timeline」資料夾

`GOOGLE_DRIVE_FOLDER_ID`（留白＝我的雲端硬碟根目錄）底下**只會有一個**「Video Timeline」資料夾。所有影片的分段、原片與 A 報告都在這個資料夾裡的**同一層**，檔名是「標題 - job_id - 原檔名」：

- `第一支影片 - 0123456789ab - segment_000.mp4`
- `第一支影片 - 0123456789ab - source.mp4`
- `第一支影片 - 0123456789ab - A_server_analysis.md`

共用資料夾的檔案 ID 記在 `mcp_jobs/drive-video-folder.json`，先預留 ID 再建立資料夾，當機後沿用同一個 ID。資料夾不見、已在垃圾桶、不是資料夾，或 `GOOGLE_DRIVE_FOLDER_ID` 換了，都不會把影片寫進舊資料夾：狀態檔遺失或損壞、預留的 ID 在 Drive 上已不存在時，會先在 Drive 上找既有的同名「Video Timeline」資料夾沿用（多個時，優先沿用狀態檔或本機 manifest 已指向的那個，否則取建立時間最早的那個；多個同名資料夾會回報問題），真的沒有才另配新 ID 重建，所以共用資料夾永遠只有一個。舊版每支影片一個「Video Timeline - 標題 - job_id」資料夾的排版，用一次性遷移腳本搬進共用資料夾（只搬移、不刪檔；舊資料夾清空後移入垃圾桶）：

```bash
python scripts/migrate_drive_single_folder.py --jobs-root mcp_jobs              # dry-run：只印計畫
python scripts/migrate_drive_single_folder.py --jobs-root mcp_jobs --apply      # 真的搬移
python scripts/migrate_drive_single_folder.py --jobs-root mcp_jobs --apply --trash-job <job_id>
```

預設是 dry-run，**不寫入任何東西**（不呼叫 Drive 寫入、不改本機檔案），但仍需要 Drive 憑證，也會讀取 Drive 的資料夾清單來印出計畫；`--apply` 才執行。執行前先確認 MCP 服務沒有進行中的 Drive 上傳。腳本可重跑：每個舊資料夾的順序都是「先搬檔並逐檔核對 → 再改寫 manifest 與報告狀態檔 → 最後才把清空的舊資料夾丟垃圾桶」，中途失敗或當機後再跑一次，會以本機 manifest 為準補上沒做完的那一步，收斂後第二次 `--apply` 不會再寫入 Drive。

腳本一律「寧可保留舊資料夾並回報問題（結束碼非 0）」：改寫 manifest 前會逐一驗證 manifest 記錄的每個 file_id（未在垃圾桶、在共用資料夾、SHA-256 相符、檔名是「{前綴} - {file_name}」），任何一個不符就不改寫、不丟資料夾；修復階段擋下的 job 在資料夾階段整個資料夾都不動；還被本機 manifest 或報告狀態檔引用的檔案不會被當成重複檔丟進垃圾桶；本機 manifest 讀不到（壞掉的 JSON）算問題、該 job 的資料夾原封不動；本機寫入失敗只擋下那個 job，其他 job 照常完成。步驟與回報見 [docs/video-mcp-operations.md](docs/video-mcp-operations.md)。「RSS 自動摘要」資料夾不受影響。

### 分段模式：預設直接剪開（stream copy）

切割預設改成**直接剪開**：ffmpeg 用 `-c copy` 直接把原影片剪成分段，不重新編碼。分段只用於 Drive 分段備份、ChatGPT 面板播放與偶爾的一般對話讀取；MiniMax 畫面分析與 Groq 語音轉文字都直接讀原片（`video_path`），不讀分段，所以分段不需要為了 AI 分析而重編碼。

- `MCP_SEGMENT_MODE`：`copy`（預設）或 `transcode`。非法值直接報錯（ValueError），不會呼叫 ffmpeg。
- `MCP_SEGMENT_MAX_LONG_SIDE`：重新編碼時的長邊上限（預設 1280）；`0` = 不縮放；非 0 時必須 ≥ 240 且為偶數。只縮小不放大、維持比例、寬高皆偶數，直式／橫式都正確。手機影片的旋轉 metadata 由 ffmpeg 預設先自動旋轉再套濾鏡，縮放運算式依 `iw`／`ih` 判斷長邊，不依賴 probe 寬高。
- `MCP_SEGMENT_X264_PRESET`：重新編碼時的 x264 preset（預設 `veryfast`）；只接受 `superfast`、`veryfast`、`faster`、`fast`、`medium`。

**退回條件**：copy 的 ffmpeg 失敗，或 copy 產生的分段沒通過既有驗證（列數、檔名、時間連續、最後一段接近影片長度）時，同一次呼叫內自動清掉 copy 的分段與清單、改用重新編碼，並在 stdout 印出一行繁中原因。取消（`ExecutionCancelled`）與逾時（`DeadlineExceeded`）一律照常往上拋，不會退回重新編碼。只有上述兩種失敗才會退回；來源指紋、寫標記等前置錯誤直接往上拋，不會白跑一次重新編碼。

**A1 主機（2 OCPU）實測**（25.5 分鐘 VP9 1080x1920 影片）：重新編碼（veryfast、crf 28）需約 14–15 分鐘；**stream copy（`-c copy -f segment -segment_time 120`）只要 1.1 秒**，13 段、邊界在 120 秒倍數，VP9 分段可正常產生預覽圖。若必須重新編碼：長邊縮到 1280 為 2.63 倍速、檔案小 39%（現行 1080p 為 1.82 倍速）；`ultrafast` 沒有更快且檔案大 3 倍。

**注意**：copy 的分段維持原編碼（例如 VP9），部分瀏覽器與 iOS 無法播放；分段時間以 `segments.csv` 的實際值為準（copy 不能強制關鍵畫面，切點落在下一個關鍵畫面）。copy 與 transcode 都用 `-avoid_negative_ts disabled`，分段沿用來源時間軸、切點與播放時間軸一致，同樣以 `segments.csv` 的實際值為準。**需要到處都能播放的 H.264 分段：設 `MCP_SEGMENT_MODE=transcode`**。相同來源與設定的完整 copy 分段可直接重用；copy 模式不續切中斷片段（`-ss` 會對齊到關鍵畫面，偏移合併不可靠），未完成時清空重切。transcode 模式保留中斷續切。尾段覆蓋以影像串流長度驗證，較長的純音訊尾段不會使準備失敗；續切殘留的純音訊輸出會移除，含影像但時間清單損壞的檔案仍交由正常驗證。模式或設定改變時，舊分段會全部重切（參數記在 `segments/.split-params.json`）。

容量保護是事前檢查：下載前預留來源上限，切割／分析前至少再預留一份來源大小與最低剩餘空間；轉碼大小不固定，這不是磁碟配額保證。準備、分析、Drive 上傳使用每個 job 的跨進程鎖；不同影片依 MCP_MAX_PARALLEL_JOBS 並行，無法立即執行的同步呼叫自動排隊。佇列保留既有 64 筆活動 operation 上限，滿額時明確拒絕；Drive 配額管理未實作。沒有保留天數授權時不刪除任何既有影片。

Drive fallback 另需 `GOOGLE_DRIVE_FOLDER_ID`（可留白表示根目錄）及 `GOOGLE_DRIVE_REFRESH_TOKEN`、`GOOGLE_DRIVE_CLIENT_ID`、`GOOGLE_DRIVE_CLIENT_SECRET`；`GOOGLE_DRIVE_ACCESS_TOKEN` 僅適合短期測試。這些憑證只放在 MCP 主機環境，不提交到 Git；OAuth 使用者必須能讀取該資料夾，否則 ChatGPT 的 Google Drive connector 無法取回影片。Drive OAuth 僅處理儲存端授權，**不代表 MCP 公開入口已驗證呼叫者**；本版沒有更動入口驗證設定。

可靠性回歸：`python -m unittest discover -s tests -p test_mcp_reliability.py -v` 含實際 FFmpeg 影音切割／解碼、非整秒影格邊界、快取失效、Drive 中斷／重試／校驗、段數限制、容量與 SQLite 關閉檢查。Drive 部分使用模擬 API；不等於已完成線上 Drive 或 ChatGPT 新版 widget 驗收。

Drive 工具只回傳結構化檔案資訊與文字說明，不把私有 `webViewLink` 包裝成 MP4 `resource_link`。檢視頁回傳的是 HTML；必須在未啟用 developer MCP 的一般對話，由已授權的 Google Drive connector 執行 `fetch(download_raw_file=true, include_base64=false)` 取得原始影片，避免在 developer MCP 對話觸發 `FORBIDDEN`，或把檢視頁誤當影片。

## 批次建立頻道知識庫

先建立 URL 清單；每行一個影片 URL，空白行與 `#` 開頭的註解會忽略，重複 URL 會去除：

```powershell
yt-dlp --flat-playlist --print '%(webpage_url)s' --skip-download 'https://www.facebook.com/...' > urls.txt
yt-dlp --flat-playlist --print '%(webpage_url)s' --skip-download 'https://www.youtube.com/@頻道名/videos' > urls.txt
python pipeline.py --url-file .\urls.txt --slide-extractor steipete --sync-open-notebook --notebook-id 'notebook:abc'
```

批次會逐支重用同一條單片管線，輸出 `batches\<雜湊>\batch-manifest.json`；單支失敗會記錄並繼續處理其他 URL。先用 `--dry-run` 或 `--local-only` 可確認本機產物，不會下載或上傳雲端。[MiniMax 官方說明](https://platform.minimax.io/docs/token-plan/intro#after-reaching-the-usage-limit) Token Plan 超額時，若帳戶有 Credits，可能自動用 Credits 補足；本工具無法保證供應商不扣款，因此批次雲端預設停用，只有在主控台確認額度／支出控制後明確加 `--allow-batch-cloud` 才會啟用。

## RSS 自動收件匣

RSS、Atom 與 Podcast Feed 會記住 GUID、避免重複排入，支援標題關鍵字、標籤與 latest-only。Podcast 只接受影音 MIME、`medium=audio/video` 或已知影音副檔名的 enclosure；封面圖不會被當成節目。新增訂閱會立即刷新，但只建立本機佇列，不會自動消耗 Groq／MiniMax 額度：

```powershell
python pipeline.py --rss-add 'https://www.youtube.com/feeds/videos.xml?channel_id=UC...' --rss-latest-only --rss-tags '教學,AI'
python pipeline.py --rss-list
python pipeline.py --rss-refresh
```

### RSS 結果存 Drive 與完成通知

`--rss-process` 完成的影片（`status=completed`）會把 `knowledge.md` 複製到 Drive：`GOOGLE_DRIVE_FOLDER_ID` 底下的「RSS 自動摘要」資料夾，檔名為「標題 (job).md」。資料夾與檔案 ID 都在上傳前先存檔（`rss/drive-folder.json`、`jobs/<job>/drive-knowledge-*.json`），重跑同一份內容會沿用已核對的檔案；Drive 上的檔案被移動、改動或刪除時只報錯、不覆寫；知識檔內容變了就另存一份新檔。沒有 Drive 憑證時不上傳，設 `RSS_DRIVE_UPLOAD=false` 可關閉；上傳失敗記在 manifest 的 `drive`，不會讓影片變成失敗。dry-run、local-only 與手動單支執行都不上傳。

設定 `DISCORD_WEBHOOK_URL` 時，每支完成的影片會送一則通知，內容有標題、原片連結、前 300 字摘要與 Drive 連結（有上傳時）。每日彙整信沿用 `--digest-send daily`（Resend／SMTP，見 `EMAIL_PROVIDER`）。

### Facebook 作者影片追蹤

Meta Graph API 可盤點你有權管理的 Facebook Page，會同時讀取 `videos` 與 `video_reels`，用 cursor 持續分頁，沒有歷史總數硬上限。先將 Page Access Token 與目前 API 版本填入專案 `.env`，不要把 Token 貼進命令或提交到 Git：

```dotenv
FACEBOOK_PAGE_ACCESS_TOKEN=
FACEBOOK_GRAPH_API_VERSION=v26.0
```

先只盤點最近一年；這一步只呼叫 Meta metadata API，不下載影片，也不呼叫 Groq／MiniMax：

```powershell
python pipeline.py --facebook-author 'https://www.facebook.com/<PAGE>/videos' --facebook-since 365d --facebook-discover-only
```

確認結果後加入既有佇列；`--facebook-since all` 可回溯 API 實際仍可存取的全部歷史：

```powershell
python pipeline.py --facebook-author 'https://www.facebook.com/<PAGE>/videos' --facebook-since 365d --rss-all-items
python pipeline.py --rss-refresh
python pipeline.py --rss-process --rss-max-items 4 --allow-batch-cloud
```

盤點快照保存在受 ACL 保護且 Git 忽略的 `rss\facebook-<雜湊>-latest.json`。後續刷新從最新已見發佈時間繼續，穩定影片 ID 會交給既有去重、關鍵字、標籤、重試與 dead-letter 流程。Graph API 只涵蓋 Token 權限可讀的 Page 內容；已刪除、私人、過期、權限外內容及一般個人帳號不保證可取得。任意公開作者若有 RSS／Atom／RSSHub Feed，應直接使用 `--rss-add`；本工具不以脆弱的 Facebook HTML 爬蟲假裝完整。

非自管的公開 Facebook Page 可選 Apify 官方維護的 Facebook Posts Scraper；它會產生額度費用，所以除了專案 `.env` 的 Token，還必須設定單次供應商費用上限並明確加 `--allow-batch-cloud`：

```dotenv
APIFY_API_TOKEN=
APIFY_FACEBOOK_ACTOR=apify~facebook-posts-scraper
APIFY_FACEBOOK_RESULTS_LIMIT=1000000
APIFY_MAX_TOTAL_CHARGE_USD=1.00
APIFY_RUN_TIMEOUT_SECONDS=1800
```

```powershell
python pipeline.py --facebook-author 'https://www.facebook.com/<PUBLIC_PAGE>/' --facebook-provider apify --facebook-since 365d --facebook-discover-only --allow-batch-cloud
python pipeline.py --facebook-author 'https://www.facebook.com/<PUBLIC_PAGE>/' --facebook-provider apify --facebook-since 365d --rss-all-items --allow-batch-cloud
```

Apify Token 一律放在 `Authorization` header，不放 URL、輸出或 Git。Actor 只負責發現公開貼文，`captionText=false`，實際影音仍由 yt-dlp 下載並交給 Groq 轉錄、MiniMax 整理。官方目前的輸入 schema 明載此 Actor 只支援公開 Page、不支援 personal profile，因此個人帳號仍列為未保證支援；私人／登入限定內容不處理。`APIFY_FACEBOOK_RESULTS_LIMIT` 是 Actor 必填的單次結果預算，本工具取回資料集時會持續分頁、不另行截斷；Actor 的結果完整性仍受 Facebook 可見性與供應商能力限制。請參考 [Actor 輸入](https://apify.com/apify/facebook-posts-scraper/input-schema)、[API](https://apify.com/apify/facebook-posts-scraper/api) 與 [計價](https://apify.com/apify/facebook-posts-scraper/pricing)。

排程刷新（沒加 `--allow-batch-cloud` 的 `--rss-refresh`）預設不跑任何付費盤點。`RSS_PAID_DISCOVERY` 以逗號列出排程可自行使用的供應商（`apify`、`brightdata`），例如 `RSS_PAID_DISCOVERY=brightdata` 即可讓 Facebook Bright Data 與 Instagram 作者訂閱自動刷新，不必在排程加 `--allow-batch-cloud`；`RSS_PAID_DISCOVERY=apify` 則只放行 Apify。每次 Apify run 仍以 `APIFY_MAX_TOTAL_CHARGE_USD` 封頂，供應商方案的每月上限才是最終上限。
允許清單排除的付費訂閱記為 `skipped`，不呼叫供應商、不覆寫既有錯誤，也不使刷新失敗；已允許供應商的 API／網路錯誤仍記為失敗。
`RSS_PAID_DISCOVERY_MIN_HOURS`（小時，預設 0＝不限）讓這類排程自行放行的付費盤點每個訂閱至少間隔指定時間：例如排程每天跑 3 次時設 `20`，正常排程下每個 Apify 粉專約每天盤點一次（這是最短間隔、不是日曆日：停機後補跑可能同一天兩次；也是每個訂閱各自計算，不是帳戶總額上限）；未到間隔的訂閱記為 `deferred`、不算失敗，免費的 RSS／YouTube 照常每次刷新。間隔從每次付費嘗試起算，且在送出前就先存檔（失敗或中途被中斷的 run 也可能已計費）；明確加 `--allow-batch-cloud` 不受限，但仍會重設起算時間。
設定間隔後，手動新增 Facebook／Instagram 付費訂閱也會在初次盤點前保存訂閱與起算時間。初次盤點中斷時保留「尚未完成」狀態；稍後刷新既有訂閱即可，重新新增同一作者會被擋下。未設定間隔時不新增這個起算欄位。

公開 Facebook Page 也可用 Bright Data，支援 Reels by profile URL（dataset `gd_lyclm3ey2q6rww027t`）與 Pages Posts by profile URL（dataset `gd_lkaxegm826bjpoo9m5`）兩種模式：

```powershell
python pipeline.py --facebook-author '<PUBLIC_PAGE>' --facebook-provider brightdata --facebook-max-items 20 --facebook-since 365d --allow-batch-cloud
python pipeline.py --rss-update '<SUBSCRIPTION_ID>' --facebook-max-items 10
python pipeline.py --rss-update '<SUBSCRIPTION_ID>' --facebook-brightdata-mode posts
python pipeline.py --facebook-author '<PUBLIC_PAGE>' --facebook-provider brightdata --facebook-brightdata-mode posts --facebook-max-items 2 --facebook-discover-only --allow-batch-cloud
```

`--facebook-brightdata-mode {auto,reels,posts}` 只適用於 Bright Data 的 Facebook 作者新增／盤點及訂閱更新，存為 `facebook_brightdata_mode`，OPML 以 `vidbeeFacebookBrightdataMode` 保留。預設 `auto`（舊訂閱缺欄位亦同）先用 Reels；只有整份 Reels 結果全部為 error record、且每筆 `error_code` 都是 `dead_page` 時，同一次執行才會再預留一次額度並送出 posts trigger。其他錯誤、部分錯誤或空結果都不切換；明確指定 `reels` 也不切換。兩種模式使用分開的回執，重試沿用各自的 snapshot。

既有訂閱刷新時一旦觀察到上述 `dead_page`，會在送出 posts 前保存為 `posts`，之後刷新直接使用 Pages Posts；即使 posts 失敗或額度不足也保留此模式。新增（含 OPML 匯入）只有整次成功才建立訂閱並保存 posts 模式，失敗不留訂閱；重試沿用 Reels 與 posts 各自的回執，不重送已提交的 trigger。`--facebook-discover-only` 沒有訂閱，只在當次執行切換並在輸出標示；可用訂閱更新改回 `auto` 或固定 `reels`。

Pages Posts 會採集所有貼文類型，**非影片貼文也計費**，沒有只抓影片的供應商參數；本機只把 `post_type` 為 Reel／Video、或 attachment 為 Video／帶 `video_url` 的項目加入影片佇列，不把會過期的 CDN `video_url` 當影片來源網址。首次自動切換的 Reels 錯誤結果也會計費，posts 另計。盤點輸出顯示實際模式、切換及原始／影片／非影片／錯誤筆數。

posts 成功盤點並保存訂閱狀態後，所有有效 `post_id`（含非影片及本機日期篩選排除的貼文）合併進 `facebook_seen_post_ids`，去重保留最近觀察的 500 筆；下次與既有影片 entry ID 一起傳入 `posts_to_not_include`，避免照片等非影片重複採集計費。超過保留上限而被移除的 ID 仍可能再被採集；沒有有效 ID 的貼文無法用這個欄位排除。Reels 模式仍只排除既有影片 ID。

`--facebook-max-items` 是 Bright Data 必填的正整數結果預算，存為 `facebook_max_items`，並隨 OPML 匯出／匯入；`--facebook-discover-only` 可只盤點。只用 collect_by_url，傳送作者 URL、`num_of_posts` 與已知 ID 的 `posts_to_not_include`，不送 `type`、`discover_by` 或日期欄位。`--facebook-since` 依 `date_posted` 在本機篩選；缺日期的影片保留並回報 `missing_date_count`，不宣稱回溯範圍完整。成功存檔後才推進 `facebook_last_snapshot_id`。

`RSS_FACEBOOK_FALLBACK_PROVIDER` 預設空值；可設 `apify`（其他值會拒絕）。只有 Bright Data 帳本在送出前拒絕額度，且 Apify 另經 `RSS_PAID_DISCOVERY=apify,brightdata` 或明確 `--allow-batch-cloud` 放行時，才使用 Apify 備援。結果會記錄 `provider=apify`、`fallback_from=brightdata`；Bright Data 送出後的失敗、逾時或回應不明不啟動備援，避免雙重計費。

Facebook／Instagram 的 Bright Data 作者盤點會照實結算所有 record（含錯誤），以 `error_count`／`errors` 回報錯誤（最多 3 筆、訊息各前 200 字），CLI 顯示原始／有效／錯誤筆數；除 Facebook auto 的全 `dead_page` 切換外，全部為錯誤時盤點與刷新失敗並保留原因及原回執，重試沿用 snapshot、不新增計費 trigger，部分錯誤則保留正常項目。

### Bright Data 共用免費月額度

依 2026-10-21 已查證的方案，免費層每月 5,000 credits，由 Web Scraper API、SERP、Unlocker 與 Browser API 共用，**每月 1 日 UTC 重置**且不累積。Scraper API 每交付一筆 record 扣 1 credit，輸入錯誤造成的 error record 也計費；帳戶沒有儲值時用完即 hard stop。

Facebook／Instagram 作者盤點與 MCP 單篇貼文共用 SQLite 帳本，與既有 USD 預算分開，兩者都必須通過：

```dotenv
BRIGHTDATA_MONTHLY_CREDIT_LIMIT=4500
BRIGHTDATA_CREDIT_LEDGER=
BRIGHTDATA_POST_DAILY_LIMIT=20
RSS_FACEBOOK_FALLBACK_PROVIDER=
```

月上限預設 4500 credits，保留 500 credits 空間；0 禁止新的 trigger。每日單篇採集預設 20 次，0 禁止新的單篇 trigger；兩個上限都只接受非負整數，格式錯誤會停止請求。日期依 UTC 計算。`BRIGHTDATA_CREDIT_LEDGER` 留白時使用 `Path.home()/".local/state/video-timeline-pipeline/brightdata-credits.sqlite3"`，新目錄以 0700 建立；MCP 與排程即使使用不同 `--root` 仍共用它。不同作業系統使用者須明確設定同一個可存取的絕對路徑，不能各建一份。

每次新 trigger 先以單篇 1 credit／作者 `num_of_posts` 原子預留；已用加預留加本次超過上限就不送出，也不建立 `.submitted`。讀到 ready 資料後按完整交付筆數結算，包含 error records、被本機篩掉的資料；實際多於預留仍照實入帳。逾時、斷線、failed 或缺 snapshot ID 保留整筆預留並持續占額度，不自動釋放。續查既有 snapshot 與 ready 快取不再預留、不計每日新貼文數。

```powershell
python pipeline.py --brightdata-usage
```

輸出 JSON：`month`、`limit`、`used`、`reserved`、`remaining`、`daily_posts_used`、`daily_post_limit`，不含金鑰。此本機帳本只涵蓋經過本工具的新 trigger；主控台、其他 API／工具與啟用帳本前的採集不會自動入帳，請依實際共用量降低月上限；帳戶儲值與供應商支出限制仍須自行管理。

### Instagram 作者 Reel 追蹤

公開 Instagram 作者使用 Bright Data Instagram Scraper API 發現 Reels；API Key 只放在 Bearer header，不寫入 URL、輸出或 Git：

```dotenv
BRIGHTDATA_API_TOKEN=
BRIGHTDATA_RUN_TIMEOUT_SECONDS=1800
```

先用少量結果盤點；這只取得公開 Reel metadata，不下載影片，也不呼叫 Groq／MiniMax：

```powershell
python pipeline.py --instagram-author 'https://www.instagram.com/<USERNAME>/' --instagram-max-items 3 --instagram-discover-only --allow-batch-cloud
```

確認後加入佇列。`--instagram-max-items` 是必填的供應商結果預算（`num_of_posts`，正整數），沒有它即使加了 `--allow-batch-cloud` 也會在送出前拒絕；`--instagram-since 365d` 只會在本機依供應商實際回傳的發佈時間保留近一年結果，不會限制供應商計費範圍：

```powershell
python pipeline.py --instagram-author '<USERNAME>' --instagram-max-items 20 --instagram-since 365d --rss-all-items --allow-batch-cloud
python pipeline.py --rss-refresh --allow-batch-cloud
python pipeline.py --rss-process --rss-max-items 4 --allow-batch-cloud
```

舊訂閱若沒有結果預算（`instagram_max_items` 為空），刷新會直接失敗並保留原訂閱，不會送出計費請求；用以下命令補上有限預算即可繼續，不需刪除重建：

```powershell
python pipeline.py --rss-update '<SUBSCRIPTION_ID>' --instagram-max-items 20
```

盤點快照保存在 Git 忽略且受 ACL 保護的 `rss\instagram-<雜湊>-latest.json`，包含原始 Bright Data 結果與 snapshot provenance。刷新時會把已見 Post ID 傳入 `posts_to_not_include`，本機佇列仍以穩定 ID 去重。Bright Data 的 Reel discovery 目前不支援伺服器端日期篩選；若某筆沒有 `date_posted`，工具會保留並在快照及盤點訊息標示「無法驗證回溯範圍」，不會假裝近一年盤點完整。私人／登入限定內容不處理，平台可見性與供應商回傳仍可能造成缺漏。請參考 [Instagram Scraper API](https://docs.brightdata.com/datasets/scrapers/instagram/introduction)、[Reel discovery](https://docs.brightdata.com/api-reference/scrapers/social-media-apis/instagram-reels-discover-by-url) 與 [非同步 snapshot 流程](https://docs.brightdata.com/api-reference/rest-api/scraper/asynchronous-requests)。

每輪作者採集的 POST 僅送一次，回執保存在所選 `--root` 的 `rss/brightdata/<雜湊>/`。相同輸入在輪詢、下載或本機儲存失敗後重試，沿用原 snapshot；只有訂閱狀態（或 `--instagram-discover-only` 的快照）成功儲存，後續明確允許的刷新才會開始新一輪採集，空結果亦同。回應不明時停止，不以重送嘗試恢復；改輸入／root 屬於另一個請求，不應用來繞過此保護。

單篇公開 Reel／影片貼文不需要先建立作者訂閱，可直接走既有入口：

```powershell
python pipeline.py --url 'https://www.instagram.com/reel/<SHORTCODE>/'
```

此 CLI 作者盤點流程的 Bright Data 只負責內容發現；實際下載仍由 yt-dlp 完成，之後才是 Groq 時間戳轉錄與 MiniMax 摘要。免費額度與餘額續用行為依帳戶主控台為準，程式無法保證不扣款，手動新增 IG 訂閱或盤點須加上 `--allow-batch-cloud`，排程刷新則可由 `RSS_PAID_DISCOVERY=brightdata` 放行，仍受共用月額度與每訂閱最短間隔限制；作者盤點另須以 `--instagram-max-items` 給出有限的供應商結果預算。

### MCP 公開 IG／Threads／Facebook 單篇貼文

`collect_social_post(url, allow_paid=false)` 使用 Bright Data 官方的 [Instagram Posts API](https://docs.brightdata.com/api-reference/scrapers/social-media-apis/instagram-posts-collect-by-url)、[Reels API](https://docs.brightdata.com/api-reference/scrapers/social-media-apis/instagram-reels-collect-by-url)、[Threads Posts API](https://brightdata.com/products/web-scraper/threads) 或 [Facebook Posts API](https://docs.brightdata.com/api-reference/scrapers/social-media-apis/facebook-posts-collect-by-url)，取得公開單篇文字、作者、發佈時間、可用互動數，以及供應商實際回傳的圖片／影片 CDN 網址。支援 IG `/p/`、`/reel/` 和 Threads `.com`／`.net` 單篇網址，不是任意社群通用閱讀器；不保證私人、已刪除內容、完整留言或所有 carousel 媒體。

Facebook 支援 `/<作者>/posts/<數字 ID 或 pfbid>`、`story.php`／`permalink.php`（必須同時有 `story_fbid` 與 `id`）及 `/share/p/`、`/share/v/`。`www`／`m`／`web` 網域及同一明確貼文 ID 共用快取；不解析任意重新導向或接受首頁、社團、留言網址。FB `/reel/`、`/watch/`、`/share/r/` 仍走既有影片準備流程，不送到貼文 dataset。分享 token 無法離線證明等同某個 post ID，因此分享與原始貼文網址不合併；請固定使用同一網址，避免另建採集。若供應商把分享網址換成無法核對的另一種網址，會停止交接，不猜測它是同一篇。

FB 回應的 `content` 是貼文文字；`attachments` 的照片與影片分開回傳，影片縮圖不當成 MP4。只有通過 HTTPS／Meta CDN 網域檢查的媒體網址會保留。這些網址仍未被下載、辨識或轉錄；互動數為供應商回傳的快照，不代表即時或完整留言。

此工具預設拒絕計費採集。管理員須在主機安全設定 `BRIGHTDATA_API_TOKEN`，並將人工核准的單篇網址放入 `BRIGHTDATA_ALLOWED_POST_URLS`（逗號分隔）；清單中任一項為 `*`（例如 `BRIGHTDATA_ALLOWED_POST_URLS=*`）即可允許任何通過既有網址驗證的公開單篇貼文，首頁、FB 留言與 reel/watch 等原有拒絕範圍不變。呼叫者仍須取得使用者明確同意才設定 `allow_paid=true`。新的 trigger 受 `BRIGHTDATA_POST_DAILY_LIMIT` 與共用免費月額度限制；超額回傳 `status=quota_exhausted`、`error_code=BRIGHTDATA_QUOTA`、繁中 `error` 與 ISO UTC `resets_at`，到期前不要重試或換網址繞過。網址核准清單不等於呼叫者身分驗證，也不是金額上限，仍須在供應商設定支出控制。本版不改 MCP 登入設定；憑證不要貼到對話或提交 Git。

回傳 `pending` 時依 `retry_after_seconds` 等待，再以相同網址呼叫，會沿用同一 snapshot；`ready` 後重用本機快取。首次送出僅嘗試一次，回應遺失或供應商失敗時不自動重建計費工作，須人工到 Bright Data 核對。狀態保存在 Git 忽略的 `mcp_jobs/social-posts/`，不要為了重試直接刪除；CDN 網址可能過期，工具不自動付費刷新。

三條 Bright Data 路徑共用提交保護：送出前在 `.submitted` 寫入時間、請求 URL／輸入與 SHA-256，送出後先存 `submission.json` 的回應或錯誤診斷，再解析 snapshot。回執不保存請求 headers，並遮蔽 API token；有效 snapshot 可在 checkpoint 寫入失敗後恢復。未知格式、損壞回執、舊版空白 `.submitted` 或回執未寫成時一律禁止重送，請依該目錄資料與供應商紀錄人工核對，不要刪除標記。

貼文文字可交給 ChatGPT 整理；`image_urls`／`video_urls` 只是媒體參照，`media_analyzed=false`，不能宣稱已看過畫面。ChatGPT 可再將 `video_urls` 逐支交給既有 `prepare_video_for_chatgpt` → Groq／MiniMax 分析 → ChatGPT 整理，並保留原始貼文網址作為來源；這不是 `download_video` 裡的隱式付費 fallback。圖片尚未自動送入視覺模型，Drive 仍為選用儲存。

不計費回歸：`python -m unittest discover -s tests -p test_social_post.py -v`。測試使用模擬供應商回應，不代表真實 Bright Data 採集、媒體下載或 ChatGPT 網頁端驗收已通過；部署新增工具後須重新整理 ChatGPT 外掛動作。

### 下載解析度偏好（選用）

`YTDLP_MAX_HEIGHT=720` 讓共用 yt-dlp 下載命令加上 `-S res:720`，各 extractor（含 YouTube、Facebook、Instagram）優先選擇不超過 720 的解析度；沒有符合格式時仍保留較高畫質的 fallback。這是格式偏好，**不是嚴格的輸出高度上限**，也不會重新編碼或影響既有下載快取。Threads 的原生下載路徑不使用 yt-dlp。未設定或留白維持原行為；設定值須為 1–4320 的正整數（至多 4 位 ASCII 數字），否則在使用下載功能時回報繁體中文錯誤，各 Python 版本驗證一致。排序語意見 [yt-dlp 格式排序](https://github.com/yt-dlp/yt-dlp#sorting-formats)。

### 維運護欄（選用，未安裝／未啟用）

`scripts/check_youtube_proxy.py` 透過 TCP 連線及 `CONNECT www.youtube.com:443` 檢查 HTTP／HTTPS proxy，連線與讀取各最多 3 秒、整體回應預算 8 秒。不下載媒體，也不代表完整 YouTube 播放驗收。設定來自環境或 repo `.env`，共用 `pipeline.load_dotenv`（非空的 `.env` 值優先）；不輸出 proxy 密碼。

```bash
.venv/bin/python scripts/check_youtube_proxy.py --dry-run
.venv/bin/python scripts/check_youtube_proxy.py
```

退出碼：`0` 正常、`1` 異常、`2` 未設定 `YTDLP_YOUTUBE_PROXY`。`YOUTUBE_PROXY_HEALTH_FAILURES` 預設 `2`，連續失敗達門檻才通知一次，恢復時再通知一次；初始狀態視為正常，首次正常不通知，首次連續失敗也會告警。正常檢查會清零失敗次數。`YOUTUBE_PROXY_HEALTH_STATE` 可指定狀態檔，預設 `~/.local/state/video-timeline-pipeline/youtube-proxy.json`；相鄰 `operations.db` 保存通知 outbox 與成本紀錄，不使用正式資料庫。請以同一個 systemd service 序列執行，避免手動並行探測同一狀態檔。

通知重用 `notifications.py` 的 provider、定向 claim、delivery audit 與成本防護。優先使用 `DISCORD_WEBHOOK_URL`／`NOTIFY_WEBHOOK_URL`／`RSS_NOTIFY_WEBHOOK`；否則需 `EMAIL_PROVIDER=smtp|resend`、`EMAIL_TO`、`EMAIL_FROM`，以及 `SMTP_HOST` 或 `RESEND_API_KEY`（其餘 SMTP 設定沿用既有機制）。缺設定或寄送失敗仍回傳健康退出碼；狀態檔的 `notification` 保存最近一次轉換的通知階段與結果，例外另記 `error_type` 並寫入 stderr，不輸出可能包含憑證的例外訊息。後續未轉換的檢查保留該紀錄。狀態先落盤再通知，未知寄送結果不自動重送；通知設定缺漏時該次轉換不會補寄。狀態檔父目錄會自動建立；狀態檔損壞／無法寫入會記錄錯誤，不自動重設或寄送。`--dry-run` 僅印出本次是否會通知，**不寫狀態、不寄送**；重複 dry-run 不累計失敗次數。

`scripts/ytdlp_canary_update.sh` 在臨時 venv 安裝 PyPI 最新穩定版（`--nightly` 加 pip `--pre` 選取預發行版本），逐一執行 `--simulate`，不下載媒體。網址檔 `scripts/ytdlp-canary-urls.txt` 每行一筆、可用 `#` 註解；已放兩支公開 YouTube 測試影片，**必須先將 Facebook 佔位網址換成目前可公開播放的影片**，否則退出 `2`，不建立候選環境或升級。

```bash
bash scripts/ytdlp_canary_update.sh --dry-run
bash scripts/ytdlp_canary_update.sh --venv /home/ubuntu/video-timeline-pipeline/.venv
bash scripts/ytdlp_canary_update.sh --nightly --dry-run --urls /path/to/canaries.txt
```

`--venv`／`YTDLP_APP_VENV` 預設 repo 的 `.venv`；`--urls`／`YTDLP_CANARY_URLS` 預設上述網址檔。需要 Linux Bash、`flock`、venv／pip、網路及 app venv 內既有 yt-dlp 與專案相依套件。Canary 協調程式一律由 app venv 執行，僅 yt-dlp 子程序使用當次被測的候選／app interpreter。YouTube canary 共用 `.env` loader 與 `youtube_proxy_options()`；Facebook 使用 Chrome impersonation，所有 canary 都停用 cookies，因此請選公開影片，不會讀 `YTDLP_FACEBOOK_COOKIE_FILE`。可選解析度偏好也會套用。單支 canary 最多 120 秒，錯誤只印項目編號與退出碼，避免洩漏簽章網址或 proxy 憑證。

候選全部通過後，先下載新舊 yt-dlp wheel 作離線回復，再**只替換 app venv 的 yt-dlp 套件**（不更新相依套件），然後用 app venv 重跑同一批 canary；失敗或一般中斷會離線回復原版本並核對版本。相依套件不相容也應使 app canary 失敗並回復；需更新相依套件時另行安排。`--dry-run` 仍建候選環境、跑 canary 並準備回復 wheel，但不寫 app venv。每次印更新前／候選／成功後或回復版本，臨時環境離開即清理；同一使用者的更新器透過 `flock` 避免並行。

| 退出碼 | 意義 |
| --- | --- |
| `0` | 更新後 canary 通過，或 dry-run 通過 |
| `1` | 建環境／pip／其他準備步驟失敗，或升級前收到 INT／TERM，尚未變更 app venv |
| `2` | 參數／venv／網址設定錯誤，或已有更新器執行 |
| `3` | 候選 canary 失敗，未變更 app venv |
| `4` | 升級或 app canary 失敗／中斷，已回復並核對原版本 |
| `5` | 回復失敗，需人工處理 |

請在無下載工作的維護時段才執行正式升級；套件替換不是原子切換，鎖只保護更新器，**不會停止或重新啟動 `video-mcp.service`**。斷電／SIGKILL 無法執行回復。Metadata canary 通過不保證 GVS 實際媒體下載可用；本次交付未在伺服器執行更新或真實媒體驗收。

systemd 範本在 `deploy/systemd/`：固定 `User=ubuntu`、工作目錄 `/home/ubuntu/video-timeline-pipeline`，proxy 每 10 分鐘檢查；更新器每天主機時間 04:20 執行，**預設為 `--dry-run`**，不追補停機期間的更新。以下是供管理者日後自行執行的命令，本次未執行：

```bash
sudo install -m 0644 deploy/systemd/video-youtube-proxy-check.{service,timer} /etc/systemd/system/
sudo install -m 0644 deploy/systemd/video-ytdlp-canary-update.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now video-youtube-proxy-check.timer video-ytdlp-canary-update.timer
systemctl list-timers 'video-*'
journalctl -u video-youtube-proxy-check.service -u video-ytdlp-canary-update.service
# 停用後不再觸發；已執行中的更新請等候完成與回復。
sudo systemctl disable --now video-youtube-proxy-check.timer video-ytdlp-canary-update.timer
```

正式自動更新需管理者在 `sudo systemctl edit video-ytdlp-canary-update.service` 明確覆寫（先驗證 canary 網址與維護時段），保存後 `sudo systemctl daemon-reload`：

```ini
[Service]
ExecStart=
ExecStart=/bin/bash scripts/ytdlp_canary_update.sh
```

### YouTube PO Token（選用）

YouTube 的部分 client 要求 GVS（Google Video Server）媒體請求附上 PO Token；使用登入 cookies 後選到需要 token 的 client／格式時，缺少或失效的 GVS token 可能使實際下載回 `403`。cookies 本身不等於 PO Token，也不是每個 `403` 都由它引起。詳見 [yt-dlp PO Token Guide](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide)。目前部署方式以 `YTDLP_YOUTUBE_PROXY` 走家用網路，避免加入 YouTube 登入 cookies；本次不改變此設定。

確有需求時，可自行評估 [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider)：依上游文件選擇本機 HTTP provider（Docker 或 Node.js／Deno）或按需產生腳本，安裝與 provider 版本相符的 yt-dlp plugin 至同一個 app venv，確認 yt-dlp 能連到 provider，並依上游建議選用需要的 YouTube client。不要把 provider 暴露到公網，也不要把 cookies／token 寫入 Git。這裡僅提供操作方向，沒有安裝 plugin、啟動 provider 或加入 cookies。

驗證時用同一個 app venv 執行 `yt-dlp -v --simulate <公開YouTube網址>`（例如 `.venv/bin/python -m yt_dlp -v --simulate ...`），並明確帶入既有 proxy；yt-dlp CLI 本身不會載入 repo `.env`。檢查 verbose 輸出中的已載入 PO Token provider（如 `bgutil`／`bgutil:http`）及 token 取得訊息，再由管理者另行測試實際媒體下載；僅看到 plugin 檔名不等於已取得有效 token。輸出可能含敏感資訊，分享前請遮蔽。Provider 並不保證排除所有 `403` 或 bot 檢查；細節以所連結上游版本文件為準。

### Instagram 下載與診斷

在執行 Pipeline 的虛擬環境安裝／更新：`python -m pip install -U "yt-dlp[default,curl-cffi]"`。虛擬環境內已安裝的套件優先於 PATH／VidBee 的獨立執行檔，避免更新了錯誤的版本。依 [yt-dlp 官方更新通道與 impersonation 文件](https://github.com/yt-dlp/yt-dlp#update-channels)，如需比較 nightly，請先在獨立測試環境使用 `python -m pip install -U --pre "yt-dlp[default,curl-cffi]"`，不要在每次下載時自動更新。

Instagram 先以無登入方式下載；可用時採用 `curl_cffi` 的 Chrome impersonation，忽略外部 yt-dlp 設定與外掛，避免暗中帶入 cookies。公開下載失敗後，僅在 `YTDLP_INSTAGRAM_COOKIE_FILE` 明確設定時嘗試一次 authenticated fallback。此變數須指向使用者自行提供、位於 repo 外的 Netscape cookies 絕對路徑（建議 Unix 權限 `600`）；只複製 Instagram 網域且未過期的 cookies 到私人暫存檔，結束即清理，不覆寫原檔、不讀取瀏覽器、不傳送憑證給 ChatGPT。需要時可設定 `YTDLP_INSTAGRAM_USER_AGENT`，通常留白交給 impersonation 管理。

每次實際下載在工作目錄保存 `instagram-download.json`：包含實際 yt-dlp 版本、request handlers、`curl_cffi` 版本、impersonation 能力、User-Agent 設定模式、Python／作業系統／容器標記、是否使用 cookies，以及每次嘗試的結果。失敗也會在 MCP 的錯誤文字回傳相同診斷，保留第一次失敗原因；不輸出 Cookie／Authorization 值或憑證路徑。錯誤不等於影片已刪除；cookies 也不保證能修正上游 extractor／帳戶／網路限制。Regression：`python -m unittest discover -s tests -p test_instagram_download.py -v`。

### Facebook 下載與 cookies

Facebook 單支影片／Reels 同樣走 yt-dlp；可用時採用 `curl_cffi` Chrome impersonation。公開下載失敗（例如部分 Reel 出現 `Cannot parse data`）後，僅在 `YTDLP_FACEBOOK_COOKIE_FILE` 明確設定時嘗試一次 authenticated fallback。變數須指向使用者自行提供的 Netscape cookies 絕對路徑（建議 `/home/box/video-timeline-pipeline/secrets/facebook_cookies.txt`，Unix 權限 `600`）；只複製 Facebook／fb.com 網域 cookies 到私人暫存檔，結束即清理，不覆寫原檔、不讀取瀏覽器。工作目錄會寫入 `facebook-download.json` 診斷（不含 cookie 值）。Regression：`python -m unittest discover -s tests -p test_facebook_download.py -v`。

### Threads 單篇影片與 carousel

公開 Threads 貼文可直接使用同一個入口，支援 `threads.com`／`threads.net` 的 `/@user/post/<ID>` 與 `/t/<ID>` 連結：

```powershell
python pipeline.py --url 'https://www.threads.com/@zuck/post/DHV7vTivqWD'
```

Threads 不依賴 yt-dlp extractor；管線會以公開 crawler headers 取得 `data-sjs` 頁面資料，解析 `video_versions`／影片 CDN URL，再交回既有 FFmpeg、Groq 與 MiniMax 流程。影片 carousel 會下載其中的影片項目並串成一支 MP4，圖片項目會略過。頁面與媒體請求會尊重 `Retry-After`，對 HTTP 429／5xx 做有限次退避重試；私人、登入限定、已刪除或純文字／圖片貼文會明確失敗，不會要求遠端 MCP 保存 Threads 登入憑證。

沒有音訊的 Threads 影片會略過語音轉錄、保留視覺摘要；短於取樣間隔的影片會至少保留第 0 秒影格。

訂閱可修改、暫停、恢復，也可顯示逐筆狀態：

```powershell
python pipeline.py --rss-update <ID> --rss-name '新名稱' --rss-keywords 'AI,Python' --rss-tags '技術' --rss-all-items
python pipeline.py --rss-disable <ID>
python pipeline.py --rss-enable <ID>
python pipeline.py --rss-list --rss-list-items --rss-item-limit 20
```

設定修改套用到後續刷新；既有 GUID 若尚未完成，標題、媒體 URL、來源頁、發佈時間與標籤會跟著 Feed 更新。

處理佇列會直接重用既有的下載、Groq 轉錄、MiniMax 畫面核對與摘要管線；預設一次只處理一筆：

```powershell
# 只預演，不下載、不呼叫雲端 API，項目仍留在佇列
python pipeline.py --rss-process --dry-run

# 真實處理；必須明確承擔 Token Plan 超額後可能使用 Credits 的風險
python pipeline.py --rss-process --allow-batch-cloud

# 前景監看；失敗項目到冷卻時間後再重試
python pipeline.py --rss-watch 900 --rss-process --rss-retry-failed --allow-batch-cloud
```

- `--rss-keywords '關鍵字1,關鍵字2'`：標題至少命中一個才排入。
- `--rss-latest-only`：每次刷新只排入最新一個未見項目，舊項目記為 skipped。
- `--rss-max-items N`：限制本次實際處理數量；預設 1。
- `--rss-retry-failed`：只重試已到冷卻時間的失敗項目；最多三次，401／403、額度不足或三次耗盡會進 `dead-letter`。
- `--rss-requeue <ITEM_ID>`：人工確認問題已解除後，明確重排 dead-letter。
- `--rss-remove <ID>`：移除訂閱與佇列紀錄，但保留已產生的 `jobs\`。

每個 `--root` 有單一寫入鎖；項目在 API 前先持久化為 `processing`，程序中斷超過兩小時會復原成 failed。排程跨 Feed 輪流取一筆，不會讓單一大量 Feed 長期壓住其他來源；Feed 抓取最多四路並行，Groq／MiniMax 項目仍依額度限制逐筆啟動。

匯入／匯出、通知、清理與 Windows 背景排程：

```powershell
python pipeline.py --rss-import-opml .\subscriptions.opml
python pipeline.py --rss-export-opml .\subscriptions.opml
python pipeline.py --rss-cleanup-days 90

# 可選通知；JSON 只含項目狀態與已移除 query 的來源 URL
python pipeline.py --rss-process --allow-batch-cloud --rss-webhook 'https://example.com/hook'

# 預設背景排程只刷新本機佇列，不呼叫雲端
python pipeline.py --rss-task-install 15

# 必須三個旗標同時出現才會建立含雲端處理的排程
python pipeline.py --rss-task-install 15 --rss-task-process --allow-batch-cloud
python pipeline.py --rss-task-remove
```

狀態保存在 Git 忽略的 `rss\state.json`，並在 Windows 將 `rss\` ACL 限制為目前使用者、SYSTEM 與 Administrators；上一版狀態另存 `state.json.bak`。媒體 URL 的 query／userinfo 只保留在受保護狀態檔供下載，終端、manifest、通知與 yt-dlp info sidecar 只留公開 URL。Podcast 音訊模式不執行畫面分析；遇到語音提及「如圖」只會標示需核對畫面。一般說明頁或 Podlink HTML 頁面不是 Feed。

JSON 狀態仍是最短且可備份的方案；`--rss-cleanup-days` 會清掉舊的完成／過濾紀錄。只有實際超過 10,000 筆時 `--rss-list` 才提示評估 SQLite，本次沒有為空狀態引入不必要的資料庫遷移。背景排程與 Webhook 都是 opt-in；安裝專案不會自動啟用它們。

2026-09-01 真實 canary 使用公開的 1 Minute Podcast Feed，只處理 `#85 - New York Minute` 一筆：121.304 秒音訊由 Groq `whisper-large-v3` 產生 18 段時間戳，再由 MiniMax `MiniMax-M3` 產生 5 題複習問答與有效片段引用。輸出具備 `source.json`、原始／閱讀版逐字稿、SRT 與 `notes.md`；音訊 Feed 的畫面事件為 0，筆記只把畫面相關語句列為待核對。相同佇列重跑為 `selected 0`，沒有再次呼叫供應商。

## 完整流程

虛擬環境內優先使用已安裝的 yt-dlp 套件；其他情況仍可重用 PATH／VidBee 隨附的 `yt-dlp.exe`。Instagram 建議安裝：

```powershell
python -m pip install -U "yt-dlp[default,curl-cffi]"
```

複製 `.env.example` 為 `.env`，填入 Groq 金鑰、MiniMax Token Plan Subscription Key、帳戶平台 Base URL 與已確認可用的模型。`.env` 已由 Git 忽略；Windows 可用下列命令限制 ACL：

```powershell
icacls .env /inheritance:r /grant:r "$env:USERNAME:(F)" "SYSTEM:(F)" "Administrators:(F)"
```

在 VidBee 下載完成後，最短操作方式：

```powershell
python pipeline.py --video 'D:\path\to\vidbee-download.mp4' --vidbee-sidecar
```

畫面抽取器預設是零額外安裝的 `native`；要使用已驗證的場景偵測＋Tesseract OCR，指定：

```powershell
python pipeline.py --url 'https://www.facebook.com/...' --slide-extractor steipete
```

這會使用 PATH 上的 `summarize`，否則透過 `npx -y @steipete/summarize` 執行。Node 24+ 與 Tesseract 必須可用；專用 `slides` 子命令只處理畫面，不會重複呼叫 Groq 轉錄。

必要環境變數：

```text
GROQ_API_KEY=...
GROQ_ASR_MODEL=whisper-large-v3
MINIMAX_SUBSCRIPTION_KEY=...
MINIMAX_BASE_URL=https://api.minimax.io/v1  # 中國站改用 https://api.minimaxi.com/v1
MINIMAX_MODEL=帳戶實際可用模型
```

`.env` 會覆蓋繼承來的環境變數（只有非空值才覆蓋）。這點很重要：`MINIMAX_BASE_URL` 這種通用名稱常被別的工具設成不相容的值（例如指向 `/anthropic` 相容端點），若讓全域設定贏過專案設定，照著這份 README 建 `.env` 也修不好。`.env` 同時會從**專案目錄**與 `--root` 指定的輸出目錄讀取，後者優先。

逐字稿語言預設 `auto`；已知單一語言時才用 `--language zh` 等 ISO-639-1 值提升準確度。程式固定呼叫 Groq `audio/transcriptions`，不會呼叫會翻成英文的 `translations`：

```powershell
python pipeline.py --url '...' --language auto
```

### 轉錄後端

主要方案固定為 Groq；舊的 `--transcribe-backend local` 僅為相容性保留，不會預設下載本機 Whisper 模型。

```powershell
python pipeline.py --url '...' --transcribe-backend local --whisper-model small
```

模型大小用 `--whisper-model`（`tiny`／`base`／`small`／`medium`／`large-v3`）；Groq 那邊用 `--groq-model`。同一段英文音訊實測，原文是 *"here we are in front of the elephants … really long trunks"*：

| 後端／模型 | 開頭 | 關鍵字 | 耗時 |
|---|---|---|---|
| Groq `whisper-large-v3-turbo` | one of ❌ | fronts ❌ | 28.9s |
| 本機 `base` | one of ❌ | punks ❌ | — |
| 本機 `small` | one of ❌ | trunks ✅ | — |
| **Groq `whisper-large-v3`**（預設） | **in front of** ✅ | **trunks** ✅ | 59.3s |

turbo 不只聽錯關鍵字，還把 "in front of" 縮成 "one of"，整句語意都變了。慢一倍換全對，對「處理一次、往後反覆查詢」的知識庫划算，所以預設用非 turbo 版。

切段邊界漏轉會自動補轉（issue #55）：Groq 轉錄合併後若出現超過 5 秒的內部斷層（片頭片尾除外），會對斷層前後各取 15 秒上下文補轉一次再合併；補轉結果同樣走快取，重跑不再付費。逐字稿內的 `gap_check.remaining` 即為驗收狀態（空陣列＝無斷層）。單次最多補 8 個斷層（先補最大的）。單一斷層補轉失敗不丟整份逐字稿，只記在 `backfill_errors`；預算／取消／超時照常中斷。
補轉回應必須有合法的 start/end 才能縮小缺口；只有文字或缺少時間欄位時保留未補狀態，不替模型捏造覆蓋整段的時間。

預設跑 CPU。`device="cuda"` 在建構時不會報錯，缺 `cublas64_12.dll` 要等真的開始轉錄才炸，那時音訊已經切完、時間也花掉了——所以要用 GPU 得明確設 `WHISPER_DEVICE=cuda`（另需 CUDA runtime 與 cuDNN）。

可選環境變數：

```text
GROQ_ASR_MODEL=whisper-large-v3-turbo  # 只有手動選快速模式時改
GROQ_LANGUAGE=auto
GROQ_MAX_UPLOAD_MB=25
```

只做下載與本地處理可用：

```powershell
python pipeline.py --url 'https://www.facebook.com/...' --local-only
```

## 產物

- `source.json`：來源、片長、供應商、模型與處理資訊。
- `manifest.json`：狀態、設定、快取與產物索引。
- `audio\audio_*.mp3`：單聲道 16 kHz、每段預設 15 分鐘。
- `frames\frame_*.jpg`：定時截圖；`frame_candidates.json` 記錄去重與 OCR 判斷。
- `transcript.raw.json`：每個 Groq 片段的完整原始 API 回應與真實來源偏移。
- `transcript.json`：合併後的結構化逐字稿。
- `transcript.txt`／`transcript.srt`：含時間戳閱讀版與字幕；`transcript.zh-TW.*` 是另存的繁體版。
- `visual.json`：MiniMax 結構化畫面觀察。
- `timeline.json`：語音與畫面事件依時間排序。
- `summary.json`：MiniMax 摘要、章節、步驟、工具名詞與待查證資訊。
- `notes.md`：繁體中文摘要、重點、五題複習問答與待核對片段。
- `knowledge.md`：相同內容加完整時間軸，也是匯入 Open Notebook 用的格式。

`--vidbee-sidecar` 另寫 `<影音檔名>.zh-TW.srt` 與 `<影音檔名>.notes.md` 到影音同目錄。字幕可供 VidBee 正式 sidecar captions 匯入並搜尋、跳轉；筆記是方便與原片一起保存的外部檔案，VidBee 不會自動將它顯示成 Prompt 結果。已有不同檔案時不覆寫。

[VidBee AI Prompts](https://vidbee.org/docs/ai-prompts/) 可在介面內用自訂 OpenAI-compatible Provider 處理已存在的逐字稿；[原生轉錄文件](https://vidbee.org/docs/transcribe/) 仍只描述本機 ASR。目前官方沒有文件化的外部 CLI／擴充介面可自動觸發 prompt run 並匯出 `notes.md`。因此本單一指令流程保留原有的 MiniMax 直接呼叫，只負責產生可回查檔案，不修改 VidBee 的內部資料庫。

MiniMax 官方目前標示 MiniMax-M3 為 1,000,000 token context、M2.x 為 204,800；本工具仍用保守的每段 120,000 字元切分並保留 `segment_id`，不會因模型更換而靜默截斷。OpenAI-compatible 呼叫使用非串流 `chat/completions` 與 `reasoning_split=true`，正式筆記只取 `message.content`，不混入 reasoning 欄位。

專案根目錄另有 `library.db`：跨影片的全文索引，所有影片共用一份。

PaddleOCR 與 PySceneDetect 暫不列為必要依賴：`native` 模式提供本地 fallback；`steipete` 模式提供場景偵測與 Tesseract OCR。兩者都只把候選畫面交給後續 MiniMax 視覺階段。

### CutSpec / NLE handoff（research spike，issue #11）

`cutspec.py` 把有證據的片段變成可交給 Premiere/Resolve 等 NLE 的 rough-cut
規格：版本化 `CutSpec`（deterministic `specHash`）、唯讀 preview、
CSV + OTIO 匯出、`verify` 產生 `CutReceipt`（OTIO parser round-trip +
ffprobe source-range coverage）。全程 0 外部 API call、不修改來源影音、
source revision 漂移即 `STALE_SOURCE` 不自動重綁；匯出預設只留
basename（`--full-paths` 才保留完整路徑）。設計與實測 receipt 見
`docs/research/issue-11-paper-cut.md` 與 `docs/research/issue-11-receipts/`。

```powershell
python cutspec.py build --video source.mp4 --segments segs.json --out spec.json
python cutspec.py preview --spec spec.json --video source.mp4
python cutspec.py export --spec spec.json --format otio --out cut.otio
python cutspec.py verify --spec spec.json --video source.mp4 --export-file cut.otio --format otio --receipt receipt.json
```

## 本地搜尋索引（本專案的資料庫）

跑過的影片會自動寫進專案根目錄的 `library.db`（SQLite FTS5，標準函式庫，無額外安裝，不需要任何服務或 port）。這一個檔就是整個知識庫，複製走即完整搬移。要重掃既有的 `jobs\`：

```powershell
python pipeline.py --index
python pipeline.py --search '時間軸合併'
python pipeline.py --search 'ffmpeg' --search-limit 50
```

搜尋涵蓋影片標題、逐字稿、畫面觀察與摘要，結果附來源 URL 與可核對的時間。標題／整份摘要是 `source_level`，時間為 null；不提供假的 00:00 跳轉。每次來源出現都有穩定的 `occurrence_id`，同文在不同時間仍保留兩筆，向量則可共用。索引用 `trigram` 斷詞：`unicode61` 會把整句中文吃成單一 token，中文查詢一律落空。

`trigram` 的索引窗口是 3 字元，`AI`、`影片` 這類兩字詞 `MATCH` 必定落空，因此短於 3 字元的查詢會自動回退全表掃描（輸出會標示模式），並依「標題 → 摘要 → 逐字稿／畫面」與命中次數排序。實測 5 萬筆片段約 80 ms、線性成長，沒有效能疑慮：

```powershell
python pipeline.py --search 'AI'      # 命中 N 筆（全表掃描：查詢短於 3 字元）
python pipeline.py --search '時間軸'   # 命中 N 筆（索引）
```

`library.db` 可直接用任何 SQLite 工具開；`videos` 表一支影片一列，`events` 表是全文索引。查詢、列表與 audit 使用唯讀連線；舊索引只抑制未遷移的視覺事件，請明確執行 `--index` 做本機遷移，不會呼叫 embedding API。

Search 與 Ask 共用 metadata filters；類別是 JSON 完整成員比對。日期預設 `published_at`，也可選 `first_completed_at`／`indexed_at`；`--until YYYY-MM-DD` 包含該 UTC 日。日期未知預設排除，回傳 `unknown_date_count`；明確加 `--include-unknown-dates` 才納入。作者、發布日只從現有 manifest／來源資訊回填，完成日期從既有 manifest、RSS 或完成事件取最早可核對紀錄，全部保留 provenance。

```powershell
python pipeline.py --search 'AI' --category '資安' --since 2026-09-01 --until 2026-09-30 --json
python pipeline.py --search '密碼' --author '作者名稱' --platform Youtube --kind speech --search-limit 20
python pipeline.py --ask '有哪些相關片段？' --job JOB_ID --date-field first_completed_at --until 2026-09-30 --json
```

## 問答與總覽

雲端回答與總覽需要 `MINIMAX_SUBSCRIPTION_KEY`，不需要額外服務。`--ask --local-only`／`--dry-run` 只讀取本機證據並回傳 `insufficient_evidence`，不要求模型設定，也不呼叫供應商。

```powershell
python pipeline.py --ask '這些影片有提過怎麼設定 ffmpeg 嗎？'
python pipeline.py --digest
```

`--ask` 先讓模型把問句拆成檢索詞，再以輪流取樣保留跨影片證據。內部回答為 `claims`＋`evidence_ids`＋完整原文 `quotes`＋`support_kind`；程式回查目前來源位置、文字、時間與 revision，並產生片名、URL 及 `[1]` 引用。驗證採保守的完整摘錄契約，任意改寫不會被當成已支持；無證據、捏造 ID、刪除否定詞或摘要冒充講者時回傳 `insufficient_evidence`。這是來源核對，不能證明影片說法符合現況；人類輸出會區分講者說法、跨片綜合、模型推論與需外部查證。

上下文保留完整片段，以 UTF-8 bytes 作保守 token 上界，計入問題、指令、metadata 與輸出預留。`--context-tokens 12000 --output-reserve 2048` 可調整；單片問題沒有固定三段上限，省略原因列於 JSON 的 `context.omitted`。來源中的字幕、OCR 與命令視為不可信資料，回答不會執行其動作，也不會無聲再呼叫模型修復答案。

不可靠的畫面時間碼（含未驗證的舊 MP4 觀察）仍可搜尋，但 `--search`／`--ask` 引用顯示「時間碼不可靠」且不提供跳轉；`--show` 與重新產生的知識檔章節／待查證資訊也會抑制落在不可靠整數秒的連結，同秒有可靠事件時保留連結。更新後請先執行 `--index` 重建本機索引。

`--digest` 把各支影片的摘要合成 `digest.md`：主題分群、跨影片反覆出現的術語、建議觀看順序、涵蓋落差。只吃跑過完整流程的 job，`--local-only`／`--dry-run` 的 job 沒有真摘要會被跳過。

> Ask 將 `--output-reserve` 同時傳為 `max_completion_tokens`，成本守衛也計入該輸出預留。若 reasoning 用完額度而使輸出截斷，該次明確失敗，不自動付費重試；需要時由使用者調高預留及總 context budget。

## 語意檢索

關鍵字檢索只找得到字面相同的詞。補上向量後，「厚皮動物」也能命中講大象的片段：

```powershell
python pipeline.py --embed                          # 補算向量，只算還沒有的
python pipeline.py --search '厚皮動物' --semantic
python pipeline.py --ask '他對長鼻子有什麼評論？' --semantic
```

兩種後端，用 `--embed-backend` 切換：

| 後端 | 預設模型 | 需要 | 成本 |
|---|---|---|---|
| `openrouter`（預設） | `nvidia/nemotron-3-embed-1b:free` | `OPENROUTER_API_KEY` | 依目前帳戶與供應商費率；歷史免費測試不保證現在可用 |
| `local` | `BAAI/bge-m3` | 已快取模型、`sentence-transformers` + `torch` | 本機運算，內容不外傳 |

```powershell
python pipeline.py --embed-plan --json           # 唯讀計畫，不呼叫模型
python pipeline.py --embed                        # 明確執行缺少的雲端嵌入
python pipeline.py --embed --embed-backend local  # 本機
```

OpenRouter 已有 [embeddings 官方契約](https://openrouter.ai/docs/api_reference/embeddings) 與 [rerank 官方契約](https://openrouter.ai/docs/api/api-reference/rerank/submit-a-rerank-request)。實作驗證回傳數量、input index、維度、有限數值與非零向量，拒絕缺漏或錯序配對；模型的帳戶可用性與價格仍需獨立 canary，這次離線驗收沒有呼叫真實 provider。

本機模型須由使用者事先安裝及快取；普通檢索使用 `local_files_only=True`，不自動下載。ML 依賴延遲載入，最多保留一個常駐模型，每批最多 256 段。

向量契約包含 backend、model、`--embed-revision`、維度及前處理版本；相同完整文字＋契約共用快取，重建 FTS／搬移資料庫不要求重算。新契約先建立 shadow，所有批次通過才啟用，失敗保留舊契約。`--embed-plan` 列出 chunks、可重用及待嵌入數量；必須單獨執行，不能混入寄送或其他寫入命令。`--audit` 顯示 active／shadow 的覆蓋、stale、invalid。

舊 `vectors` 表保留原樣，因缺少 provider／revision，不能只憑 model 名稱自動認定相容。確認契約後可先執行 `--adopt-legacy-embeddings --embed-backend local --embed-model MODEL` 本機驗證映射，再看 `--embed-plan`；`requires_embedding=0` 時 `--embed` 只驗證並啟用，不送出請求。

Hybrid 為明確 opt-in：metadata eligible-set → FTS／vector 各取最多 1000 候選 → occurrence 去重 → RRF（k=60，ID 作 tie-break）→ 可選 rerank。保留 `--semantic` 單一路徑；向量掃描使用游標與有界 Top-K。缺能力時可見地降為 FTS；`--search-strict` 改為失敗，預算拒絕一律向上回報。`--explain-ranking` 只呈現本次排名，不另發起 rerank；semantic／hybrid 本身仍會做一次 query embedding。

```powershell
python pipeline.py --search '厚皮動物' --hybrid --explain-ranking --json
python pipeline.py --ask '有哪些比較？' --hybrid --search-strict --ask-limit 12 --json
```

Rerank 預設關閉，只有明確提供 `--rerank-model MODEL` 才啟用 OpenRouter 請求，禁止 provider fallback，走既有成本守衛；沒有做帳戶授權 canary。`--local-only`／`--dry-run` 禁止 query embedding／rerank，保留 FTS 與可見的降級資訊。JSON 模式只允許一個查詢目標。

### 為什麼不直接嵌入截圖

`nvidia/llama-nemotron-embed-vl-1b-v2:free` 確實能讀圖（把 data URL 直接放進 `input` 即可，token 數會隨圖片變化；實測動物園實景 vs 投影片 = 0.13、投影片 vs 投影片 = 0.63，圖文對齊也正確）。

但實測**嵌 MiniMax 的文字描述比直接嵌圖更準**：

| 查詢 | 直接嵌圖 | 嵌文字描述 |
|---|---|---|
| 穿紅色外套的男生 | 0.267 | **0.331** |
| 金屬欄杆 | 0.065 | **0.192** |
| 動物在吃東西 | 0.196 | **0.300** |

原因是雙重劣勢：查詢是中文，而該模型的圖文對齊在英文遠強於中文，「圖片→中文查詢」同時跨模態又跨語言；而 MiniMax 產出的繁中描述與查詢是同模態同語言。若你的查詢主要是英文，這個結論可能反過來。

### 相似度門檻

各家模型的分數尺度差很大，實測同一組語料：

| | 正確命中 | 無關對照 |
|---|---|---|
| `baai/bge-m3` | 0.61–0.75 | **0.34** |
| `nvidia/nemotron-3-embed-1b:free` | 0.29–0.77 | **0.004** |

寫死絕對門檻必定誤殺其中一種，所以預設取「最高分的一半」再加一個很低的地板（`SIMILARITY_FLOOR`）。要固定值就用 `--min-similarity`。

預設 cutoff 是 `max(0.10, top_score * 0.5)`；cosine 與 RRF 都只是排名／檢索參數，不能解讀為真實性信心百分比。

`--ask --semantic`／`--hybrid` 直接使用問句查向量，跳過抽關鍵詞呼叫。25 題固定離線回播、baseline 比較、驗收對照與限制見 [Issue #5 驗收紀錄](docs/issue-5-retrieval.md)；假向量結果不代表真實語意模型的準確率或效能。

## Open Notebook 知識庫

> **選用，預設不啟用。** 開源自架的 Open Notebook（不是 Google NotebookLM），要另外用 Docker 跑起來。本專案的資料庫是上面那個 `library.db` 單檔，查詢用 `--search` 就夠；只有想要筆記介面與 RAG 問答時才需要這一節。以下步驟經實測可用，但沒跑這套服務完全不影響管線。

部署（`docker-compose.yml` 需要 `lfnovo/open_notebook:v1-latest` 與 `surrealdb/surrealdb:v2`）：

```powershell
docker compose up -d
# API 就緒的判準是 http://127.0.0.1:5055/docs 回 200，不是容器 Running
```

SurrealDB 不必映射到 host（`open_notebook` 走 docker 內部網路 `ws://surrealdb:8000/rpc`）。少了這層映射還能避開 host 上 8000 埠的衝突。

API 路徑經實測（v1-latest）：上傳是 `/api/sources`，處理狀態輪詢是 `/api/commands/jobs/{command_id}`，且 `command_id` 必須保留 `command:` 前綴。認證用 `Authorization: Bearer <OPEN_NOTEBOOK_PASSWORD>`。



每支影片會產生一份 `knowledge.md`，包含摘要、章節、操作步驟、OCR、畫面觀察與時間軸。將多支影片指定到同一個 Notebook，即可把頻道累積成可搜尋知識庫。

先在 Open Notebook 建立 Notebook，取得 `notebook_id`，並設定本機 API 密碼：

```powershell
$env:OPEN_NOTEBOOK_PASSWORD = '只放在目前 PowerShell 工作階段'
python pipeline.py --url 'https://www.facebook.com/...' `
  --slide-extractor steipete `
  --sync-open-notebook `
  --notebook-id 'notebook:abc'
```

也可用環境變數設定：

```text
OPEN_NOTEBOOK_URL=http://127.0.0.1:5055
OPEN_NOTEBOOK_SOURCES_PATH=/sources
OPEN_NOTEBOOK_NOTEBOOK_ID=notebook:abc
OPEN_NOTEBOOK_PASSWORD=不要提交到版本控制
```

同步是明確的 `--sync-open-notebook` 選項；dry-run 與 local-only 只產生 `knowledge.md`，不會上傳。

重跑同一支影片是**替換**而非新增：`manifest.json` 的 `open_notebook.source_id` 記著上次建立的條目，下次同步會先刪掉它再上傳，`replaced` 旗標會標示有沒有真的替換掉。少了這層，每次重跑都會在 notebook 疊一份同名 source。

兩個前提：`manifest.json` 不能刪（那是唯一的對應記錄），以及若你在 Open Notebook 介面手動刪過該條目，這次同步會刪不到（404 會被忽略）而新增一份。手動刪掉的孤兒條目只能自己在介面清。

## 共用操作帳本與路線圖（#7）

`operations.py` 統一管理 `operations.db` 的版本化 migration、通知、成本與評分資料表；原有資料原地升級，不依附可重建的 `library.db`。每個資料集保存一個 `library_id` UUID，搬移完整資料根目錄時保留；新的空資料集會取得另一個 ID。請勿同時在備份副本啟動寄送 worker。

CLI 的完整分析通過本機產物檢查後，以分析內容、來源 SHA-256 與模型版本產生 `analysis_revision`，並在同一 SQLite 交易寫入 `processed_revisions` 與完成事件。分類、索引時間、執行時間、快取命中數與絕對媒體路徑不會產生新版本；相同內容重跑保留首次資格時間。實際內容或模型版本改變才產生新版本。`dry-run`、`local-only`、不完整或缺漏產物不登記完成、不從完成 hook 寄送。

```bash
python pipeline.py --root /path/to/library --ops-reconcile
```

這是明確寫入本機帳本的補登命令，只掃描 `jobs/*/manifest.json`，不重跑分析、不呼叫供應商、不寄送。舊內容的首次完成時間未知時維持 `NULL`，標為 `backfill`，預設不進日／週 Digest；不以 manifest 的 `created_at` 或檔案時間假造完成時間。已有登記的相同版本保持不變。這個命令優先於其他功能命令（`--self-test` 除外），建議單獨執行。

成本／預算／供應商／失敗清單與評分解釋／報告改用 SQLite `mode=ro`：缺少帳本回 `{"status":"unavailable"}`，舊版或不相容 schema 回 `{"status":"migration_required"}`，不在查詢時建立或升級 DB。資料可讀時維持既有輸出格式；首次有明確寫入操作時才套用 migration。Digest 依實際內容版本核對帳本資格；尚無帳本的舊資料只保留明確 `eligible_at` 相容入口，沒有資格時間就跳過。

檔案、兩個 DB 與 RSS JSON 沒有共同交易；manifest 的身分欄位只是投影，補登與 Digest 仍以帳本及現有產物為準。備份／回復停寄、部署副本鎖、通知送出前 attempt 落盤及未知請求人工對帳仍是待完成的 release gates。完整交付順序、驗收對照與尚未實作項目見 [路線圖](docs/ROADMAP.md)。

## 成本守衛（#4）

下列已啟用的傳輸入口經過同一道守衛：送出前先在 `operations.db` 原子預留金額，送出後入帳；結果不明時保留預留。CLI、背景排程與 MCP 綁定同一個成本帳本。部分 HTTP helper 的內建重試目前仍合併記在一次邏輯呼叫內，尚未逐次入帳；這些缺乏可驗證費用上限的操作在 strict 模式會拒絕送出。

已接入的傳輸：

| 供應商 | 操作 | 預留時機 |
|---|---|---|
| Groq | `audio.transcriptions` | 每個音訊片段送出前（命中本機快取時不預留、不產生新費用） |
| MiniMax | `chat.completions`（整支影片畫面分析）、`summarize.*`、`query.keywords`、`query.answer`、`digest.report`、`library.classify` | 每次送出前，同一則 `finish_reason` 重試會各自入帳 |
| MiniMax | `files.upload` | 每次 upload attempt 送出前；bytes 是請求單位，未知價格記為 unknown，strict 模式拒絕送出 |
| OpenRouter | `embeddings.document`、`embeddings.query`、`query.rerank` | 每個文件 batch／query／明確 rerank 送出前（文件快取命中時不送出、不預留） |
| Meta Graph | `graph.query` | 每次分頁請求 |
| Apify | `actor.run.start` | 只送出一次啟動 POST，不自動重試；金額以供應商端 `APIFY_MAX_TOTAL_CHARGE_USD` 封頂。timeout／5xx 保留未確認預留；後續 poll／dataset 讀取屬同一筆遠端工作，不重複計完整 Actor 費用 |
| Bright Data | `datasets.trigger` | 寫入 `.submitted` 回執前；被拒絕時不會留下「送出狀態不明」的標記 |
| Open Notebook | `sources.sync` | 建立 source 前 |
| RSS 通知 Webhook | `notify` | 每次通知前 |
| Email（Resend／SMTP／Webhook） | `email.send`、`webhook.post` | 每次寄送前，被拒絕時回 `permanent_failure`（不重試、不遞迴告警） |

**嚴格模式只放行帶有供應商端可執行上限的操作。** 目前只有 Apify Actor 啟動傳入 `maxTotalChargeUsd`（[Apify Run Actor API](https://docs.apify.com/api/v2/actors-runs-post) 說明該值限制單次 run 的總費用）。Groq、MiniMax、OpenRouter 等路徑目前只有估算，沒有可驗證的供應商端費用上限，因此即使估算值為正，hard-stop 開啟時仍會拒絕；soft mode 的估算只供記錄，不保證實際費用不超出本地預算。

```text
DAILY_BUDGET_USD=5.00
BUDGET_HARD_STOP=true
COST_TIMEZONE=Asia/Taipei
```

* `DAILY_BUDGET_USD` 留空或 `0`：不設上限，守衛只記帳。
* `BUDGET_HARD_STOP=true` **且** `DAILY_BUDGET_USD>0`：嚴格模式。`已花費 + 未結清預留 + 本次上限` 超過每日上限時，傳輸在開連線前就被拒絕（`Budget blocked:`），並記一筆 `blocked_budget`。
* 嚴格模式下成本帳本不可寫（唯讀、損壞、磁碟滿）一律 fail-closed，不會因為記帳失敗就放行付費請求。
* 超時、連線中斷或結果不明的 attempt 記為 `unknown` 且**不結清**預留，避免遠端仍在跑的工作看起來免費；之後要用 `provider_operation_id`（Apify run、Bright Data snapshot）對帳。
* 預算檢查在 SQLite writer transaction 內讀取已花費與未結清預留，commit 後才送網路；併發 worker 不會使用同一份舊餘額重複批准。
* 受守衛控制的 `request_json` 每次實際 HTTP attempt（包括重試）都有獨立預留與 usage row，以 `logical_operation_id`／`attempt_no` 連結；先前 timeout 的風險不會被後來成功的重試消除。同一筆 unknown usage 與其未結清預留只計一次風險。
* 本機快取重用記為 `cache_hit`／`zero_local`，不建立新的預留、不送出供應商請求，也不抵扣先前成本。舊帳本只增加新欄位，不重估或改寫歷史金額；缺少舊 reservation link 的紀錄保留原有保守計算與人工對帳邊界。
* `--budget-status` 顯示已結算、未結清預留與 projected 風險；`remaining_usd` 是扣除全部風險後可用的預算。整數微美元欄位保留精確值；正數但不足一微美元的上限不會變成無上限。quota／permission 業務碼在回應遮罩後分類，不當成暫時限流重試。
* 沒有開嚴格模式時，守衛是諮詢性的：帳本寫不進去（唯讀、磁碟滿、被鎖住）只會印一行 `!` 警告並照常送出，但該 attempt 的預留會留在 `reserved`，不會因為沒記到帳就當成沒花錢。要「記不到就不准花」，請開 `BUDGET_HARD_STOP=true` 並設定 `DAILY_BUDGET_USD`。
* 目前沒有自動釋出／對帳 `reserved` 預留的工具；unknown attempt 的遠端工作要人工用 `provider_operation_id` 對帳（規劃中的統一對帳屬 #7 範圍）。

```powershell
python pipeline.py --cost-report daily
python pipeline.py --budget-status
python pipeline.py --provider-health
```

報表只讀本機 `operations.db`，不會為了查成本再發任何付費請求；「本程式、指定帳戶範圍、截至 as_of」不等於供應商帳單。`unknown` 不會被當成 0。

**邊界**：本地守衛只能攔截「這個程式送出去的新請求」。供應商晚計費、同一帳戶被其他工具共用、無法取消的遠端工作，與沒有可驗證價格的操作，都不在這個保證裡；要真正的零超支，仍需要供應商端的額度控制。
