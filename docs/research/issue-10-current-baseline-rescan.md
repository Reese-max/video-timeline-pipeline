# Issue #10 — 整片分析後，何時值得局部重看

**2026-12-02｜NEEDS_OWNER_DECISION｜NARROW**

維持整片分析。只有「有可信的短時間候選、現有證據不足、而且答案確實依賴該段畫面」的提問值得繼續評估。最小下一步是比較**引用現有證據／請使用者定位**與**本機抽取有來源回執的影格供人工讀取**。目前沒有足夠證據建置自動判讀或 Gemini 模式。

## 合併紀錄與現行基準

查核範圍為 2026-12-02 的本機及 GitHub `main@b561a7bc7c6d330a0fd005ea222237fdd9ecbf52`、issue #10 全文與 4 則留言。9 月 22 日留言的 120 秒實驗驗證舊固定抽樣控制的機制。PR #16 於 10 月 24 日合併（`c1f18edfa724e863679f5d53887c647a807b921c`），已修訂基準並留下 FFmpeg 實測與配對評估計畫。合併版明列尚缺素材、人工標註、配對執行收據及產品決策（`docs/research/issue-10-evidence-escalation.md:3–24`）；舊「一律固定抽幀」的前提已過時，整片分析後的提問缺證仍待回答。唯讀查詢合併 PR 未找到另一份足以取代這項評估的結果。 [Issue #10 與留言](https://github.com/Reese-max/video-timeline-pipeline/issues/10) · [PR #16](https://github.com/Reese-max/video-timeline-pipeline/pull/16)

| 路徑 | 現行行為與研究影響 |
|---|---|
| 視覺 ingest | MiniMax 以 `video_url` 讀取 MP4；預設請求 1 fps，長片依 detail、FPS、token 上限規劃分段。舊 frame 模式拒絕，CLI 本機 OCR 預覽仍可使用抽幀。受供應商管理的實際影格及品質不可由請求 FPS 推定。 `README.md:53–55`、`pipeline.py:2994–3068,3153–3203,3429–3438,3808–3818,4085–4134,10944–10980`。 |
| ingest gap fill | 信任時間戳間隔 **大於** 30 秒才進入補漏；補漏以同一個 MP4 ID 與 FPS/detail 請求，時間窗進 prompt，並篩除窗外與相近事件。每次進入此函式只有一個邏輯補漏呼叫，底層 transport 可能重試。剩餘缺口會阻止完整快取重用。這個門檻衡量事件間距，區間內已報過一般場景仍可能缺少特定數字。 `pipeline.py:2760–2837,3705–3836,4053–4082`。 |
| Ask 與證據 | FTS、語意與 hybrid 可供定位；Ask 填入時間與 occurrence ID，過濾 stale/unresolved 後驗證引用。現有 Ask 路徑沒有重開影片。可先用使用者選的區間或同一來源的可靠 transcript／visual hit；分數與時間相近都需要再驗證，沒有可靠錨點時停在不足。 `pipeline.py:5429–5433,5772–5778,6445–6494,6535–6610,6683–6768`。 |
| 費用與本機模式 | `provider_cost_guard` 在傳輸前保留額度；供應商未提供可執行上限時，估算值無法支持嚴格上限。Ask 本機／dry-run 跳過生成、禁用 rerank，並按模式降為 FTS 或拒絕查詢 embedding。局部研究只能在沒有傳輸的情境驗收；另測真實 ingest 或供應商時逐次記錄用量。 `cost_tracker.py:516`、`pipeline.py:6463–6471,6747–6755,10944,11017–11018,11136–11140`。 |

## 外部來源重查

以下皆於 2026-12-02 查閱。未重跑供應商或論文的評測。

- **Google。** 9 月 1 日發表文確認按題目動態找時間段、調整 FPS／解析度並結合逐字稿。高達 88% token、66% 費用、7% 準確率的數字是 Google 的基準結果，百分比各有各自的測試口徑。現行文件的支援清單已不同於發表文，包含 Gemini 4 系列與 3.8 Flash。文件也明列短片、全片摘要與低延遲適合 static。未查到此條文件承諾每張被選影格的可重播來源回執。 [發表文](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-agentic-video-in-gemini/) · [現行 API 文件](https://aistudio.google.com/docs/video-understanding#agentic-video-understanding)
- **TwelveLabs。** 日期頁仍可核對：8/18 移除 Pegasus 1.2 並轉到 1.5，現行文件已有 1.5 到 1.6 的遷移路徑；8/19 允許未建索引的影片／音訊產出逐字稿，依 word／sentence／speaker turn 分段；8/31 發布 Marengo 3.5，支援組合多模態 embedding 與逐維不確定度。8/31 文件明列 3.5 當時僅建立 embeddings，搜尋使用 3.0。「複合查詢」應依 API 功能逐步核對，不能把同一向量當成已驗證的視覺事實。 [8/18](https://docs.twelvelabs.io/docs/get-started/release-notes/2026/8/18) · [8/19](https://docs.twelvelabs.io/docs/get-started/release-notes/2026/8/19) · [8/31](https://docs.twelvelabs.io/docs/get-started/release-notes/2026/8/31) · [Pegasus 1.6](https://www.twelvelabs.io/blog/whats-new-pegasus-1.6)
- **LensWalk。** CVPR 2026 論文摘要確認 reason–plan–observe 可指定時間與採樣密度，作者在 LVBench／Video-MME 等長片基準報告 accuracy 增益超過 5%。本案只採用按需調整觀察區間的概念；模型、資料與答題基準均不同。 [CVF 論文頁](https://openaccess.thecvf.com/content/CVPR2026/html/Li_LensWalk_Agentic_Video_Understanding_by_Planning_How_You_See_in_CVPR_2026_paper.html)
- **MEC。** issue 指向 8 月 6 日版本，現行是 9 月 30 日 v2。作者以 sparse probing／local zooming 建立可截取的同一優先序；在四組基準、六種預算上，相較 uniform sampling 的平均 accuracy 高 3.77 個百分點，並報告相對其他 selector 的延遲下降。單一排序適合日後測預算敏感度，數字未轉用為本案收益。 [arXiv v2](https://arxiv.org/abs/2608.05707v2)
- **Lirovo。** 產品頁仍宣稱開源、BYO inference、typed JSON。Capture 描述場景變化與近似影格去重、語音和視覺對齊；Evidence 描述 timestamp、modality 與原始片段，矛盾時保留雙方出處。這是設計參照，產品聲明與示例未獨立測量。 [首頁](https://lirovo.ai/en) · [Capture](https://lirovo.ai/en/capture) · [Evidence](https://lirovo.ai/en/evidence)
- **PaperEdits。** 作者以商用產品開發者身分自報六支合成片、五組有效配對，brief events 為 agentic 18/20、static 15/20；static 規劃約快 45%、用量與費用較低，broad retrieval 略佳。另有一筆 agentic JSON 失敗。作者明列樣本小且無真人觀看評測，因此只用來挑選失敗控制。 [原始貼文](https://www.reddit.com/r/buildinpublic/comments/1w5plxn/we_froze_a_benchmark_before_testing_geminis/)

## 離線配對機制實驗

重跑需 Python 3.12、FFmpeg 9.0.2（含 libx264），從 repo 根目錄執行並指定新的工作目錄：

~~~powershell
python -X utf8 -B docs/research/issue-10-rescan-spike.py ../issue10-replay > ../issue10-replay.json
~~~

[腳本](issue-10-rescan-spike.py) · [原始 JSON](issue-10-rescan-spike.json)。本次 exit `0`，另以新工作目錄完整重跑，JSON 除實測耗時欄位外完全一致。16 支可由腳本重建的合成 MP4，15 支 120 秒、一支 30 分鐘，64×48、5 fps。作者事先定義 `[start,end)` 與目標綠色標記；紅色作干擾，黑色作空景。畫面文字、UI 事件與 OCR 以標記代替，純語音與「語音 10／畫面 12」只有人工逐字稿與視覺標籤的對照，影片無音軌。候選視窗、任務分類及故障為事先注入。正向個案中的候選來自已知的真值附近；無候選、錯位與部分覆蓋另外凍結，不能由命中率推估真實定位成功率。

- **現行 gap 控制。** 把每 25 秒一筆一般場景餵給現行 `video_event_gaps`，16/16 無補漏窗。移除 25 秒的事件，16/16 回傳 `[0,50]`。這驗證了觸發規則與查詢無關，實際 MiniMax 所報事件及目標命中率未測。
- **影格控制。** 同影片從 0 秒起取每 30 秒一張，120 秒片 4 張、長片 60 張，只用於重查舊假設。全片每秒一張為來源像素對照，120 秒片 120 張、長片 1,800 張。兩者均離線，使用同一批 1 fps 解碼影格；沒有獨立量測 30 秒控制的執行時間。局部路徑只開指定範圍，最多 8 秒、1 fps、8 張、一次抽取，程序上限 15 秒。
- **配對結果。** 14 個視覺任務有 14 個標記視窗（含雙事件及失敗個案）。舊 30 秒控制命中 **0/14**、全片 1 fps **14/14**、有界局部 **7/14**。14 個視覺任務中的 13 個有至少一個真值窗，7 個至少命中一窗；雙事件只命中其一。正例刻意安排在固定 30 秒格點之間，因此 0/14 無法外推。10 題完成局部抽取，各增加 8 張，單題本機路徑 279–2,426 ms，中位數 1,157 ms，包含程序啟動，未量測端到端延遲或重複播放延遲。
- **引用與拒絕。** 80/80 局部影格的來源時間與 RGB bytes SHA-256 均符合全片 1 fps 重解碼，16/16 重跑 manifest 相同、假 baseline 檔案的前後 hash 相同。查核依據為這組 CFR 合成 MP4；VFR、非零起始 PTS、縮放／壓縮及送檢後位元組仍需實測。此標記分類器在真值外報出目標的次數為 0，涵蓋無答案、有干擾紅色畫面與相鄰錯段；這項分數只反映像素標記，無法代表模型 false support。
- **退化與成本。** 無候選與超界為 `INSUFFICIENT`，純語音與 broad summary 跳過，均額外 0 frames。半開區間結尾處的事件、錯位候選、無答案也維持不足。注入 timeout／FFmpeg 錯誤兩案為 `DEGRADED` 並保留假 baseline。這段程式沒有 provider transport，本次 provider calls 0、外部費用 US$0，未量測用電。

另用現有 unittest 查核 ingest gap fill 的同檔補漏、補漏失敗保留首次結果、deadline／budget block 往上傳遞、budget block 下 MiniMax chat 傳輸為零，以及 CLI Ask／Search／Embed 在 `--local-only`、`--dry-run` 兩組旗標下不呼叫供應商（`tests/test_video_event_gap_fill.py:20–81,146–175`、`tests/test_cost_guard_transports.py:91–99`、`tests/test_grounded_retrieval.py:282–292`）。本機沙箱拒絕預設暫存目錄的讀寫，改用保留的工作目錄、封鎖 socket 連線後選跑 11 項，exit `0`。這些 mock 測試涵蓋既有路徑。

### 逐項驗收

| Issue #10 條件 | 這輪證據與剩餘驗收 |
|---|---|
| 固定案例集 | 已凍結 16 個可重建合成案例。另需 12–20 支可合法重製的代表性真片、具聲畫標註的盲評。 |
| fixed sampling 指標 | 舊控制與 1 fps 來源對照已量測 frame 數與代理 recall。**現行整片 MP4** 的語意 recall、引用有效率、已讀影格數、延遲、實際 calls 與費用仍未知。 |
| bounded／重播 | 合成範圍、frame cap 與重播通過。實際候選排序、跨影片相似事件、邊界 seek、VFR、同時多次 Ask、cache identity 仍需產品層驗證。 |
| 不覆寫 canonical／原始 locator | 假 baseline hash 與來源影格相符。產品需驗證 `visual.json` 及索引前後 hash，並以 revision、source SHA-256、來源 PTS、modality、實際送檢圖 hash 形成獨立 occurrence。 |
| 無可信候選 | 合成漏候選、錯位、超界與半開邊界可重現；實際 fallback 先回 `INSUFFICIENT` 或請使用者提供時間。 |
| 計費／無雲端 | 研究腳本 0 次傳輸。現行 MiniMax budget guard 與 CLI Ask／Search／Embed no-cloud mock 已通過。未執行 CLI 從下載到答題的端到端 no-cloud 驗收。 |
| timeout／error | 合成注入故障回 degraded；現行 gap-fill mock 查核保留首次結果且不快取完整覆蓋，遇到 job deadline、取消或 budget block 則向上傳遞。未執行真 provider timeout。 |
| 共同 gold／回歸 | 影格對照共用手工定義視窗，broad 與純語音控制額外 0 frames。broad 答案品質、真假聲畫矛盾、OCR 語意、整體 false support 未驗證。 |
| Gemini canary | 本輪無 canary。若獲授權，採同一份凍結影片、題目與 gold，在同 provider 同 model/版本下對照 static/agentic；記錄 JSON/schema failure、失敗／重試、時間、用量與實付或未知費用。若無逐影格 receipt，標註供應商管理，且該組無法通過逐影格重播。 |
| 決策 | **NARROW / NEEDS_OWNER_DECISION**。可定位的短暫視覺事實值得繼續驗證；純語音、全片摘要、沒有候選、來源已失效、候選互相矛盾，維持現有證據或請使用者定位。 |

## 本機人工覆核入口

取得可信的短時間候選後，可用現成 MP4 抽取影格。 `--start` 及 `--end` 使用原片的 presentation timeline，區間為 1 至 8 秒，包含起點、排除終點。

~~~powershell
python -X utf8 -B visual_rescan.py <原片.mp4> <新的輸出目錄> --revision <分析版本> --start 34 --end 42
~~~

`rescan.json` 記錄來源 SHA-256、呼叫者提供的分析版本、視訊 stream、各 PNG 雜湊、原始 PTS／time base 與抽取契約。最多輸出 8 張、FFmpeg／FFprobe 共用 15 秒程序預算。輸出目錄須為新目錄。工具只供人工檢視短窗，沒有供應商請求，不覆寫管線的既有產物。影格取得成功後仍須由閱片者確認是否支持主張。

## 擁有者的分岔決策

1. **只要能重找畫面。** 由擁有者挑 16 支可重製原片（UI、投影片、短動作、聲畫混合各 4 支），兩名標註者先看來源，獨立凍結每片至少兩題可視覺驗證的任務、一題純語音／無答案，另加 broad control。每題記來源 hash、時間窗、答案及 modality，保留共識前分歧。用既有 canonical 產物（有合法來源及版本時）配對「引用或人工 seek」與「同一資料 + 本機有界影格清單」。記錄人工找到答案的時間、中位／尾端延遲、候選是否命中、錯誤支持、粗定位與精確定位的差距。若這個流程已足夠，維持手動／引用流程。
2. **需要系統直接判讀。** 由擁有者決定是否允許已核准的本機 OCR/vision，或另行授權 provider 傳輸、用量與素材。執行者凍結同一 canonical baseline（含模型、prompt/parser、FPS/detail、分段、gap fill、快取狀態），同題比較 baseline、人工／引用、本機局部有無判讀。每次記 source hash、revision、候選理由、未選原因、實際影格與 bytes、影格證據 ID、回執、模型及 parser 版本、attempt 與計費狀態。供應商費用無法核對時記 `unknown`，將退出、fallback、schema failure 留在分母。若候選常在窗外或短影格沒有轉成可判讀證據，回到人工定位或停止研究。

若測重播快取，request key 納入來源 hash、revision、query／claim hash、視窗、選擇器與抽取契約（含 FPS、縮放、過濾、實際預算及版本）。有判讀的產物另綁實際模式、provider、model、prompt 和 parser，避免改版後讀到其他組結果。現有本機候選快取可參考 `pipeline.py:1507`，重用前須驗證這些契約。

**建置門檻草案，須在看結果前確認。** 對可信窄窗的視覺題，配對 visual recall 至少增加 10 個百分點，且影片層級配對 bootstrap 區間下界大於 0；樣本不足時維持 NARROW。要求 100% 新證據可回到有效來源位置、0 筆新增錯誤支持、語音／broad 控制組答案等同 baseline 且新增傳輸 0 次。以單區間 ≤8 秒、≤8 張、一次抽取和真片局部處理 p95 ≤3 秒為待核准的起始門檻。凍結錯段率及每題成本預算；測 provider 前再選擇是否接受由該供應商保證的上限，超額或無法保留該上限即停止。命中共同 gold、所有防護及延遲預算後才考慮 `BUILD_LOCAL_ESCALATION`，之後才評估 `BUILD_PROVIDER_OPTION`；若收益不足則維持 `NARROW` 或 `REJECT`。
