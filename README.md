# AI SOC Analyst Agent：好的資安 AI，要知道什麼時候該交給人

資安監控中心（SOC）每天有大量警報，AI 可以幫忙判斷，但判斷錯了，真正的攻擊就會被放掉。
本專題結合機器學習、MITRE ATT&CK 知識與大型語言模型（LLM），把資安事件分級，並且**明確決定哪些事件可以自動結案，哪些要交給分析師**。

**[▶ 開啟 Demo 網站](https://jimtaerini.github.io/AIOT-DIC4/)** ・ **[▶ 觀看 10 分鐘影片](https://youtu.be/k-2kIrvhdKk)** ・ [簡報 PDF](slides/AI_SOC_Agent_9min.pdf) ・ [簡報 PowerPoint（含講稿）](slides/AI_SOC_Agent_9min.pptx) ・ [論文 PDF](iceib-paper/AI_SOC_Agent_paper.pdf) ・ [論文原始檔](iceib-paper/main.tex)

[![Demo 網站畫面：GBDT 與 LLM 判斷不同，事件因此升級給分析師](docs/demo.png)](https://jimtaerini.github.io/AIOT-DIC4/)

## 為什麼要做

- **警報太多：** 2025 年，中國對台灣關鍵基礎設施的網路侵擾平均每天約 263 萬次（國安局，2026）。大型 SOC 每天有數百個待處理事件，分析師容易疲乏。
- **AI 也會漏：** Tsegai 等人（2026）測試五種 LLM 推理策略，全部都漏掉至少 40.4% 的攻擊，查不到紀錄時特別容易直接結案。
- **缺少交接規則：** 現有方法大多著重判斷得準不準，很少說清楚什麼時候該交給人。

所以我們同時看兩個互相拉扯的指標：

| 指標 | 意思 | 越低代表 |
| :--- | :--- | :--- |
| 漏報率（MR） | 真實攻擊中，被系統自動結案、沒有交給人的比例 | 越安全 |
| 升級率（ER） | 所有事件中，交給分析師的比例 | 越省人力 |

## 怎麼做

```mermaid
flowchart LR
    A[資安事件] --> B["① 機器學習 GBDT<br/>三類機率 + SHAP 原因"]
    A --> C["② LLM<br/>參考證據、機率、相似事件與 ATT&CK"]
    B --> C
    B --> D["③ 證據融合"]
    C --> D
    D -->|意見一致| E[自動結案]
    D -->|意見衝突| F["交給分析師，附上原因"]
```

每個事件會判成真實攻擊（TP）、良性事件（BP）或誤報（FP）。我們比較兩種升級規則：

1. **LLM 意見衝突：** GBDT 和 LLM 的判斷不同，就交給人。
2. **攻擊機率門檻：** 不需要 LLM。GBDT 判為非攻擊，但攻擊機率仍達到門檻時，就交給人。門檻依照可接受的漏報率，用 conformal risk control 校準。

## 在 Demo 網站可以看到什麼

網站重播論文實驗中 150 個測試事件的真實紀錄，**不會即時分析新事件，也不會呼叫 LLM**。可以照這個順序試：

1. **救回一個攻擊：** 打開事件 `859:30599`。GBDT 判為誤報，LLM 判為良性，意見不同所以交給人；答案是真實攻擊。
2. **漏掉一個攻擊：** 打開事件 `49:291400`。兩個模型都判為良性，系統自動結案；答案也是真實攻擊。
3. **調整門檻：** 切換到「攻擊機率門檻」，把目標從 15% 改成 10%。第二個事件會改為交給人，但 150 個事件中要人看的，也從 19 個增加到 28 個。

每個事件都可以查看證據、機率、SHAP 因素和 LLM 的理由；其中 50 個事件附有分析報告。沒有網路時，直接用瀏覽器開啟 [`docs/index.html`](docs/index.html) 也能使用。

## 主要成果

以 Microsoft GUIDE 資料集的 303,220 個測試事件評估，LLM 的部分因為需要付費，只測試其中 150 個。

| 發現 | 結果 |
| :--- | :--- |
| 交出少量事件，就能少漏很多攻擊 | 機率門檻只升級 **9.5%** 的事件，漏報率從 **25.5% 降到 14.9%**；一般的信心門檻要升級 17.5% 才有相近效果 |
| LLM 沒有讓判斷更準 | Macro-F1：GBDT 0.739、只用 LLM 0.127、兩者結合 0.734。它的意見衝突能降低漏報率（27.0% → 18.9%），但不用 LLM 的門檻也做得到。LLM 目前的作用是說明理由和撰寫報告 |
| 新公司只要少量標註就能改善 | 標註 10 個事件，Macro-F1 從 0.447 提高到 0.848，提升主要來自大型公司 |

**限制：** 資料來自單一廠商且已匿名；15% 是平均目標，不保證每家公司都達到；LLM 的樣本較小；報告只由另一個 LLM 評分，沒有真人評分；讓代理自主規劃和反覆蒐證的部分只有設計，尚未實作。

---

## 論文與工作區

本 repo 也是投稿 **ICEIB 2027** 的論文工作區。論文題目：

> **Knowing When to Escalate: An Evidence-Fusion SOC Triage Agent Integrating Gradient-Boosted Classification, MITRE ATT&CK Knowledge, and LLM Reasoning**

論文依 2020 A-Z SOP 撰寫，在 Overleaf 編譯（8 頁，已達上限），每個章節由一個編號的 OpenSpec 變更管理。領域事實整理在 [`my_ref/README.md`](my_ref/README.md)，系統設計見 [`DESIGN.md`](AIOT-DIC3-ProjectRefactor/DESIGN.md)。

<details>
<summary><b>完整實驗結果</b></summary>

所有數字都來自 `AIOT-DIC3-ProjectRefactor/experiments/results/`；LLM 為 `gemini-3.8-flash`（付費層），ATT&CK 為 v20.1。

| 論文編號 | 實驗 | 程式 | 主要結果 |
| :--- | :--- | :--- | :--- |
| E1 | 分級與升級（GUIDE 303k 測試事件；LLM 部分 150 個） | `e1c`–`e1g` | GBDT Macro-F1 0.780；信心升級 MR 25.5% → 18.0%（ER 12.0%）；純 LLM F1 0.127；Agent MR 27.0% → 18.9%（ER 8.0%） |
| E1 補充 | Conformal 升級門檻（單獨的 GBDT，303k 測試事件） | `e1i_conformal.py` | 目標漏報率 10%／15%／20% 時，測試 MR 10.0%／14.9%／20.2%，ER 15.7%／9.5%／4.2%；同目標的信心升級 ER 需 25.6%／17.5%／9.4%。代價是自動處理的正確率較低（目標 15% 時 81.4% vs. 86.5%） |
| E1 補充 | LLM 衝突升級 vs. 不用 LLM 的 Conformal（同 150 個事件） | `e1j_llm_vs_conformal.py` | MR 同為 18.9%，Agent ER 8.0%、Conformal（α = 0.20）ER 6.0%；差異不顯著，沒有證據顯示 LLM 衝突比 p_TP 門檻更好 |
| E1 補充 | 組織歷史特徵（不寫進論文） | `e1k_org_features.py` | Macro-F1：事件 0.780 → 0.946、時間 0.765 → 0.927，但沒見過的公司 0.477 → 0.358 |
| E1 補充 | 新公司少量標註適應（105 家未見過的公司） | `e1l_new_org.py` | 標 10／50／100 起：F1 0.447 → 0.848／0.893／0.900；按公司分組編碼沒有可靠改善 |
| E1 補充 | 新公司的漏報目標（以公司為單位校準） | `e1m_org_conformal.py` | 目標 15%：每家公司平均 MR 14.5–14.6%，平均 ER 29%／24%／20%（標 10／50／100 起）；只保證平均，不保證每家公司 |
| E2 | ATT&CK 對應（365 個警報） | `e2_attack_mapping.py` | Technique F1：LLM 0.307、LLM+RAG 0.248、類別先驗 0.409、detector 查表 0.930；瓶頸是檢索召回 |
| E2 補充 | 檢索器比較（同 365 個警報，只測檢索） | `e2b_hybrid_retrieval.py` | Recall@10：dense 0.432、BM25 0.212、dense+BM25 0.355、相似的已標註歷史警報（不用 detector 當查詢鍵）0.937；接上 LLM 的 F1 尚未測 |
| E3 | 報告品質（50 個事件，LLM judge） | `e4_report_quality.py` | RAG：建議附來源 46% → 91%，但可執行性 −0.40、無根據說法 +0.36；未做人工評分 |
| E4 | 成本 | `e5_cost.py` | Agent 每事件約 US$0.010（2027 年 1 月起；2026 年 12 月底前為 0.005）、12.6 秒；E1–E3 全部 1,368 次呼叫共 US$2.06 |
| 消融 | 移除 ⑤、⑥、升級、LLM | `e1h_ablation.py` | 移除分析模組 F1 0.734 → 0.156；移除規則無影響；移除升級 MR 27.0% |

程式檔名沿用舊編號（`e4_*` = 論文 E3、`e5_*` = 論文 E4）；ExCyTIn-Bench 調查實驗已決定不做（2026-11-27），列為未來工作。詳見 [`AIOT-DIC3-ProjectRefactor/DESIGN.md`](AIOT-DIC3-ProjectRefactor/DESIGN.md) §13。

</details>

<details>
<summary><b>重跑實驗與常用指令</b></summary>

```bash
python3 iceib-paper/check_a2z.py          # 0 = 可投稿；1 = 結構問題；2 = 仍有 [TBD] 或作者佔位文字
cp iceib-paper/main.tex iceib-paper/main.txt   # 修改 main.tex 後同步副本
openspec list                             # 各章節變更的任務進度
openspec validate --all --strict          # 驗證所有規格
```

論文在 Overleaf 編譯（目前 8 頁，已達 ICEIB 4–8 頁的上限）。

重跑實驗（在 `AIOT-DIC3-ProjectRefactor/` 下執行；資料需先放到 `data/`，LLM 實驗需設定環境變數 `GEMINI_API_KEY`，結果會快取，重跑不會重複花費）：

```bash
../.venv/bin/python experiments/e1c_train_eval.py            # E1：GBDT 與基線
bash experiments/run_e1f_paid.sh 50 150                       # E1：LLM 與 Agent（驗證 50、測試 150）
../.venv/bin/python experiments/e1g_agent_eval.py             # E1：Agent 評估
../.venv/bin/python experiments/e1i_conformal.py              # E1 補充：Conformal 升級門檻（不需 LLM）
../.venv/bin/python experiments/e1j_llm_vs_conformal.py       # E1 補充：LLM 衝突升級 vs. Conformal（讀快取，不呼叫 API）
../.venv/bin/python experiments/e1k_org_features.py --stage val        # 組織歷史特徵；選定後 --stage test --split incident|time|org
../.venv/bin/python experiments/e1l_new_org.py --stage val             # 新公司：少量標註適應；選定後 --stage test
../.venv/bin/python experiments/e1m_org_conformal.py --seed 0          # 新公司：以公司為單位的 Conformal（seed 0、1、2）
../.venv/bin/python experiments/e2_attack_mapping.py          # E2：ATT&CK 對應
../.venv/bin/python experiments/e2b_hybrid_retrieval.py       # E2 補充：檢索器比較（不需 LLM；需 rank-bm25）
../.venv/bin/python experiments/e4_report_quality.py          # 論文 E3：報告品質
../.venv/bin/python experiments/e5_cost.py                    # 論文 E4：成本
../.venv/bin/python experiments/e1h_ablation.py               # 消融
../.venv/bin/python experiments/build_demo_data.py            # Demo 網站資料（讀快取，不呼叫 API；會核對論文數字）
```

</details>

<details>
<summary><b>資料夾結構</b></summary>

```text
AIOT-DIC4/
├── README.md                              # 專案總覽與導覽（本檔案）
├── AIOT-DIC3-ProjectRefactor/             # 原始專題（唯讀來源）：Proposal、DESIGN.md、規劃文件、系統實作規格
│   ├── README.md · DESIGN.md
│   ├── docs/ (project-core.md, proposal.md)
│   ├── myplan/ · data/
│   ├── src/soc_agent/                    # 系統實作（分析、知識庫、LLM、融合與升級）
│   ├── experiments/ (+ results/)          # 實驗程式與結果檔（論文數字的唯一來源）
│   └── openspec/changes/build-soc-triage-agent/   # 系統實作與實驗的規格
├── iceib-paper/                           # 論文
│   ├── AI_SOC_Agent_paper.pdf             # 論文草稿 PDF（8 頁）
│   ├── main.tex                           # IEEEtran 論文原始檔（Overleaf 編譯）
│   ├── main.txt                           # main.tex 的逐位元組副本
│   └── check_a2z.py                       # A2Z / 章節 / 引用 / 同步 / 投稿阻礙檢查
├── docs/                                  # Demo 網站（GitHub Pages，從 main 分支的 /docs 發布）
│   ├── index.html                         # 單頁網站，無外部相依套件
│   ├── demo.png                           # README 用的網站截圖
│   └── data.js                            # 由 experiments/build_demo_data.py 產生
├── slides/                                # 9 分鐘簡報（.pptx 含講稿、.pdf）
├── video/VIDEO_BRIEF.md                   # 影片的早期企劃（成品請看 YouTube）
├── my_ref/                                # 寫作依據
│   ├── README.md                          # 領域事實摘要：論文數字與主張的唯一來源
│   ├── A2Z outline example.pdf / .md      # 2020 A-Z SOP
│   └── AI_SOC_Analyst_Agent_overview.png  # 提案階段的總覽圖
└── openspec/
    ├── config.yaml                        # 命名規則 00N_xxxxx、A2Z 大綱、領域事實與誠實性規則
    └── changes/
        ├── 000_abstract/                  # Abstract（A–F）
        ├── 001_introduction/              # I. Introduction（G–L）
        ├── 002_related_work/              # II. Related Work（M–O）
        ├── 003_proposed_design/           # III. Proposed Design（PA–PM）
        ├── 004_experiments/               # IV. Experiment（Q–V）
        ├── 005_conclusion/                # V. Conclusion（W–Z）
        ├── 006_references/                # References 與投稿前整體檢查
        └── archive/2026-11-25-iceib-paper-draft/   # 第一版整體草稿規格（已封存）
```

</details>

<details>
<summary><b>論文章節與 OpenSpec 變更</b></summary>

| 變更 | 章節 | A2Z | Spec | 狀態 |
| :--- | :--- | :---: | :--- | :--- |
| [`000_abstract`](openspec/changes/000_abstract/) | Abstract + Index Terms | A–F | `abstract-a-to-f` | 完成（F 已填入實測數字） |
| [`001_introduction`](openspec/changes/001_introduction/) | I. Introduction | G–L | `introduction-g-to-l` | 完成 |
| [`002_related_work`](openspec/changes/002_related_work/) | II. Related Work | M–O | `related-work-m-to-o` | 完成 |
| [`003_proposed_design`](openspec/changes/003_proposed_design/) | III. Proposed Design | PA–PM | `proposed-design-pa-to-pm` | 待組員檢查證明 |
| [`004_experiments`](openspec/changes/004_experiments/) | IV. Experiment | Q–V | `experiments-q-to-v` | 完成 |
| [`005_conclusion`](openspec/changes/005_conclusion/) | V. Conclusion | W–Z | `conclusion-w-to-z` | 完成 |
| [`006_references`](openspec/changes/006_references/) | References、投稿前檢查 | — | `references-ieee-verification` | 待作者資訊 |

新變更請依 `openspec/config.yaml` 的規則以下一個編號命名（例如 `007_xxx`）。OpenSpec CLI 2.x 的 `openspec new change` 不接受底線，請手動建立資料夾（含 `.openspec.yaml`），`openspec validate` 與 `openspec list` 可正常使用。

</details>

<details>
<summary><b>ICEIB 2027 期限</b></summary>

| 日期 | 項目 |
| :--- | :--- |
| 2027-03-01 | 摘要投稿截止 |
| 2027-03-15 | 摘要接受通知 |
| 2027-04-20 | 全文投稿截止 |
| 2027-04-23–25 | 會議（淡江大學，實體與線上） |
| 2027-06-30 | 最終版截止 |

</details>

<details>
<summary><b>提案階段的總覽圖</b></summary>

這張圖是提案時的規劃，和最後的實作不完全相同（例如 ExCyTIn-Bench 實驗沒有做，自主規劃尚未實作）。目前的內容以上方說明和論文為準。

![提案階段的專題總覽](my_ref/AI_SOC_Analyst_Agent_overview.png)

</details>
