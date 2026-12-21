# DESIGN.md — AI SOC Analyst Agent

> 狀態：**Proposal 階段**（v0.8）。本文件從 Proposal 開始建立並隨開發持續更新。
> 文中的文獻編號（例如 [3]）對應 [`docs/proposal.md`](docs/proposal.md) §6 References。
> 標示「（規劃）」的項目尚未實作；標示「（待確認）」的項目需在下載資料或實作後驗證。
>
> **OpenSpec 工作流程**：本文件已轉換為 OpenSpec 變更 [`openspec/changes/build-soc-triage-agent/`](openspec/changes/build-soc-triage-agent/)：
> §1–§2 → `proposal.md` 與 `specs/`（7 個能力的 Requirement / Scenario）；§3–§9、§14 → `design.md`；§11–§12 的實作與時程 → `tasks.md`。
> 之後的需求變更請先在 OpenSpec 建立 change（`/openspec-propose`），再同步回本文件。

## 目錄

1. [Problem](#1-problem)
2. [Requirements](#2-requirements)
3. [System Architecture](#3-system-architecture)
4. [Components](#4-components)
5. [Data](#5-data)
6. [AI / Analytics](#6-ai--analytics)
7. [Domain Knowledge](#7-domain-knowledge)
8. [Flowchart](#8-flowchart)
9. [Algorithm (Pseudocode)](#9-algorithm-pseudocode)
10. [Evaluation Plan](#10-evaluation-plan)
11. [Implementation Mapping](#11-implementation-mapping)
12. [How to Run](#12-how-to-run)
13. [Results](#13-results)
14. [Limitations & Risks](#14-limitations--risks)
15. [Changelog](#15-changelog)

---

## 1. Problem

企業資安維運中心（Security Operations Center, SOC）每天收到大量告警，其中多數為誤報（False Positive）或無害的良性陽性（Benign Positive）。Tier-1 分析師必須逐一判讀告警、查詢相關 log、對照攻擊手法，才能決定是否升級處理，造成：

- **告警疲勞（Alert Fatigue）**：真正的攻擊被淹沒在大量誤報中。
- **判讀不一致**：不同分析師對同一類告警的處置標準不同。
- **知識門檻高**：將零散告警對應到 MITRE ATT&CK 攻擊鏈需要經驗。

**核心問題**：能否設計一個結合 ML 分級、資安領域知識（MITRE ATT&CK、事件應變流程）與 LLM 推理的 AI Agent，對告警／事件提供「**有依據、可解釋、知道何時該交給人**」的分級與處置建議？

## 2. Requirements

### 2.1 Functional Requirements

| ID | 需求 |
|---|---|
| FR1 | 輸入一個事件（Incident ID）或一批告警，輸出分級結果：TP / BP / FP |
| FR2 | 對每個分級提供信心分數與支持證據（關鍵特徵、相似歷史事件、對應 ATT&CK 技術） |
| FR3 | 將事件對應到 MITRE ATT&CK Tactic / Technique，並推估攻擊鏈階段 |
| FR4 | 依事件應變指引（NIST SP 800-61 Rev. 3）產生處置建議 |
| FR5 | 信心不足、結論衝突、高風險或證據不足時，標記為「需人工複核」（Human-in-the-loop） |
| FR6 | 支援自然語言調查問題（例如：「這台主機在告警前後還有哪些可疑行為？」） |
| FR7 | 產出結構化事件報告（JSON + Markdown） |

### 2.2 Non-Functional Requirements

| ID | 需求 |
|---|---|
| NFR1 | **可解釋性**：每個結論都必須能追溯到資料或知識來源 |
| NFR2 | **安全偏好**：寧可多升級，不可漏判真實攻擊（TP 漏判率為首要指標） |
| NFR3 | **可重現**：資料前處理、模型訓練、評估皆以腳本執行並固定 random seed |
| NFR4 | **成本可控**：記錄每個事件的 LLM token 用量與延遲 |

---

## 3. System Architecture

```mermaid
flowchart LR
    U["① User / Scenario<br/>SOC Tier-1 Analyst<br/>Alert Queue"] --> Q["② Query / Input<br/>Incident ID / Alert Batch<br/>NL Question"]
    Q --> P["③ Planner & Reasoning Agent<br/>LLM + Tool Use"]

    P <--> D["④ Data Acquisition / Retrieval<br/>Incident Evidence Store<br/>Log Query Tool (SQL)"]
    P <--> A["⑤ Analytics Engine<br/>Triage Classifier (GBDT)<br/>SHAP / Similar Incidents"]
    P <--> K["⑥ Domain Knowledge<br/>MITRE ATT&CK KB (Vector DB)<br/>NIST IR Playbooks / Rules"]

    D --> DS[("GUIDE CSV<br/>ExCyTIn Logs<br/>BOTS Logs")]
    K --> KB[("ATT&CK STIX<br/>D3FEND<br/>SP 800-61 Rev. 3")]

    P --> R["⑦ Decision / Recommendation<br/>Evidence Fusion<br/>Confidence & Escalation"]
    R --> O["⑧ Output & Interaction<br/>Incident Report<br/>Dashboard"]
    O -- "Analyst Feedback" --> P
```

> Proposal 簡報第 11 頁的架構圖依此 Mermaid 繪製。

## 4. Components

### ① User / Application Scenario
- **使用者**：SOC Tier-1 / Tier-2 分析師。
- **情境**：分析師從告警佇列中選取事件，請 Agent 進行初步分級與調查，再由分析師決定最終處置。

### ② Query / Input
- **結構化輸入**：Incident ID、告警批次（來自 GUIDE 或 log 環境）。
- **自然語言輸入**：調查問題（FR6）。
- 輸入經 schema 驗證後轉為統一的 `TriageRequest` 物件。

### ③ Planner & Reasoning Agent
- 以 LLM 搭配 tool use，採 ReAct 式「思考 → 呼叫工具 → 觀察」迴圈。
- 負責：意圖判斷、子任務拆解、選擇工具、整合各模組結果、決定是否需要更多證據。
- 設定**最大工具呼叫次數**與 token 預算，避免無限迴圈（NFR4）。
- **Planner 的決策點**：每個事件的執行路徑會依證據而不同，不是固定流程。

| 決策點 | 依據 | 不同的路徑 |
|---|---|---|
| 選擇資料來源 | 輸入型態 | Incident ID → Evidence Store（GUIDE）；自然語言問題 → Log Query Tool（ExCyTIn，自行產生並執行 SQL） |
| 擴大查詢的方向 | `IsSufficient(E)` 哪一項未滿足 | 缺帳號上下文 → 查該帳號的登入紀錄；缺主機上下文 → 查程序與網路紀錄；查詢為空 → 先確認 log 是否中斷 |
| 擴大查詢的範圍 | 已對應到的攻擊鏈階段 | 出現 Lateral Movement 等技術時，把相關主機納入下一輪查詢 |
| 何時停止 | `IsSufficient(E)` 或用完預算 B | 證據足夠就進入分析；用完預算仍不足就標記「證據不足」並升級 |

- 在 GUIDE 上，欄位已匿名化，Planner 的選擇主要是「查哪些實體、擴大到哪裡」；在 ExCyTIn 上，Planner 要自行撰寫 SQL、多步追蹤證據，這是 E3 評估的重點。

### ④ Data Acquisition / Retrieval
- **Incident Evidence Store**：將 GUIDE 的 alert / evidence 以 DuckDB 聚合成事件層級的資料。
- **Log Query Tool**：在 ExCyTIn-Bench 的 SQL log 環境中執行查詢（僅允許唯讀 `SELECT`）。
- 工具輸出一律附上來源（資料表、欄位、列 ID），以滿足 NFR1。

### ⑤ Analytics Engine
- **Triage Classifier**：以 Gradient Boosted Trees 預測 P(TP)、P(BP)、P(FP)。實作使用 scikit-learn `HistGradientBoostingClassifier`（與 LightGBM 同類的直方圖 GBDT）；LightGBM / XGBoost 在 macOS 需要 Homebrew 的 libomp，本機沒有。
- **特徵**：告警數、Detector 歷史誤報率、實體類型分布、ATT&CK 技術數量與 Tactic 覆蓋、時間特徵等。
- **可解釋性**：SHAP 值列出影響最大的特徵。
- **相似事件檢索**：以特徵向量找出 k 個歷史相似事件及其標籤。

### ⑥ Domain Knowledge Integration
- **MITRE ATT&CK KB**：將 ATT&CK STIX 資料（Technique 描述、偵測方式、緩解措施）切塊後存入 Vector DB（Chroma），供 RAG 檢索。
- **事件應變流程**：NIST SP 800-61 Rev. 3（事件應變）與 MITRE D3FEND（防禦技術）整理為處置 playbook。
- **高風險攻擊鏈規則**（`Rules(T)`，觸發時標記 `high_risk`，見 Algorithm 2 第 06–08 行）：依據事件中出現的 ATT&CK 戰術與技術判斷，攻擊鏈越後段風險越高 [10][11]：

| 規則 | 條件（同一事件內） | 理由 |
|---|---|---|
| R1 攻擊鏈後段 | 出現 Exfiltration 或 Impact 戰術，或 GUIDE 的 `Category` 為 Ransomware | 資料可能已外洩或系統已受損 |
| R2 憑證加橫向移動 | 同時出現 Credential Access 與 Lateral Movement | 攻擊者已取得憑證並在內網擴散 |
| R3 入侵後站穩 | Initial Access 與 Execution、Persistence、Privilege Escalation 任一同時出現 | 攻擊已從入口推進到控制主機（GUIDE 的時間戳記有雜訊，因此不要求先後順序） |
| R4 清除痕跡 | 出現 T1070（Indicator Removal，例如清除 log） | 刪除紀錄本身就是攻擊訊號，也會讓「查無紀錄」不可信（M1） |
| R5 多階段攻擊 | 涵蓋 4 個以上不同的戰術 | 單一誤報很少同時觸發多個攻擊階段 |

規則只負責「標記高風險、偏向升級」，不單獨決定分級；R5 的門檻在驗證集上確認。

### ⑦ Decision / Recommendation
- **Evidence Fusion**：整合 ML 機率、LLM 推理、規則判斷，產生最終分級。
- **不確定性處理**：ML 與 LLM 結論衝突、信心低於門檻、觸發高風險規則，或用完工具呼叫上限仍證據不足時 → 標記「需人工複核」。
- **處置建議**：依分級與 ATT&CK 階段，從 playbook 產生建議動作（隔離主機、重設帳號、封鎖 IOC 等）。

### ⑧ Output & Interaction
- **事件報告**：分級、信心、證據鏈、ATT&CK 對應、建議動作、不確定性說明。
- **Dashboard**（規劃）：Streamlit 介面，顯示事件佇列、報告與 SHAP 圖。
- **Feedback**：分析師的修正會（1）立即加入相似事件檢索的歷史庫，之後遇到類似事件時可參考修正後的標籤；（2）累積一定數量後，用於重新調整門檻 τ 與重新訓練分級模型。

---

## 5. Data

| 資料集 | 年份 | 用途 | 授權 | 狀態 |
|---|---|---|---|---|
| Microsoft GUIDE（Kaggle: *Microsoft Security Incident Prediction*） | 2024 | 主資料集：分級模型訓練與評估（E1、E2、E4、Ablation）；`GUIDE_Test_Queue_Rankings.csv` 可做優先排序延伸實驗 | CDLA-2.0 | 已下載至 `data/archive/` |
| ExCyTIn-Bench（[microsoft/SecRL](https://github.com/microsoft/SecRL)） | 2025 | Agent 調查推理能力評估（E3、E5） | 程式為 MIT | 待下載（需 Docker + MySQL，約 10 GB） |
| CyberSOCEval | 2025 | LLM 威脅情資推理能力參考評估（選用） | 依官方 repo | 待評估 |
| Splunk BOTS v3 | 2020 | Demo 用真實格式 log 情境（選用） | CC0 | 待評估 |
| MITRE ATT&CK（STIX 2.1） | 實作時鎖定版本 | 領域知識庫 | MITRE ToU | 待下載 |

**GUIDE 規模**（根據原始論文）：約 1,300 萬筆 evidence、160 萬筆告警、100 萬起事件，涵蓋 6.1k 個組織、441 種 ATT&CK 技術；train / test = 70% / 30%。

**GUIDE_Train.csv 實際檢查結果**（2026-11-02，`experiments/e0_profile_guide.py`，完整輸出見 `experiments/results/guide_train_profile.json`）：

| 項目 | 結果 |
|---|---|
| 檔案大小 | Train 2.4 GB、Test 1.1 GB |
| 列數 | 9,516,837 列（每列是一筆告警中的一個證據實體） |
| 事件數 | 707,108 起（以 `OrgId` + `IncidentId` 為鍵；`IncidentId` 只在組織內唯一） |
| 組織數 | 5,769 |
| 事件層級標籤分布 | BP 346,598（49.0%）、FP 214,924（30.4%）、**TP 145,586（20.6%）** |
| 缺少標籤的列 | 51,340（0.54%） |
| 時間範圍 | 2023-11-20 至 2024-06-17（論文說明時間戳記已加入雜訊） |

**欄位可讀性**（決定 LLM 能讀懂什麼）：

| 類型 | 欄位 |
|---|---|
| **可讀文字** | `Category`（20 類，如 InitialAccess、Exfiltration）、`MitreTechniques`（如 T1078;T1078.004，432 種技術）、`EntityType`（33 種）、`EvidenceRole`、`ThreatFamily`、`ResourceType`、`Roles`、`AntispamDirection`、`SuspicionLevel`、`LastVerdict`、`ActionGranular` |
| **匿名化數字 ID** | `AlertTitle`（86,149 種）、`DetectorId`、所有實體欄位（IP、帳號、裝置、檔名、URL、Registry 等）、`OSFamily`、`OSVersion`、`CountryCode`、`State`、`City` |

**其他重要發現**：
- `MitreTechniques` 只在 42.5% 的列有值，E2 只能評估有標註的告警。
- `ActionGrouped` / `ActionGranular`（處置標籤）有 99.4% 缺值，**無法用 GUIDE 量化評估處置建議**，改以 E4 報告品質評分評估。
- 實體欄位沒有空值，「沒有該實體」以每欄一個固定 ID 表示（例如 `IpAddress` 的 360606、`DeviceId` 的 98799）：在不屬於該實體類型的列上，這個值佔 94%–100%。前處理把它視為缺值（`experiments/e1a_check_guide.py`，結果見 `experiments/results/e1a_guide_checks.json`）。
- 同一事件內各列的 `IncidentGrade` 完全一致（0 個事件有衝突）；另有 23,670 個事件完全沒有標籤，已排除。官方 train 與 test 沒有共用任何事件鍵（`OrgId` + `IncidentId`），因此 E1 的事件切分直接使用官方 test（303,220 起事件）；4,400 個 test 組織中有 4,054 個也出現在 train。

**資料前處理**（規劃）：
1. Evidence → Alert → Incident 三層聚合。
2. 以事件（`OrgId` + `IncidentId`）為單位切分，避免同一事件的告警同時出現在訓練集和驗證集（data leakage）；另做以組織（OrgId）或時間切分的評估，檢驗對新客戶、新時段的泛化能力。
3. 分類別不平衡處理：class weight，必要時對 TP 加權。

下載與放置方式見 [`data/README.md`](data/README.md)。

## 6. AI / Analytics

| 元件 | 方法 | 角色 |
|---|---|---|
| 分級模型 | Histogram GBDT（scikit-learn；LightGBM 同類） | 對大量結構化特徵做快速、穩定的機率預測 |
| 解釋 | SHAP | 將模型判斷轉成分析師可讀的證據 |
| 知識檢索 | Embedding + Vector DB（Chroma） | RAG：取回相關 ATT&CK 技術與 playbook |
| 推理與報告 | LLM（tool use） | 整合證據、處理衝突、產生報告 |
| 決策融合 | 規則 + 加權機率 + 門檻 | 最終分級與是否升級 |

**設計理由**：實際檢查確認 GUIDE 的告警標題與所有實體欄位都是匿名化數字 ID（見 §5），LLM 無法從中讀出語意，因此分級的主力是 ML 模型。不過 `Category`、`MitreTechniques`、`EntityType` 等欄位是可讀文字，足以讓 LLM 結合 ATT&CK 知識推理攻擊鏈。LLM 的價值在於「整合 ML 結果與 ATT&CK 知識、處理衝突、產生可解釋報告」，以及在有原始 log 的環境（ExCyTIn）中進行調查。

## 7. Domain Knowledge

| 知識來源 | 內容 | 在系統中的用途 |
|---|---|---|
| MITRE ATT&CK | 14 個 Tactic、Technique / Sub-technique、偵測與緩解 | 告警對應、攻擊鏈推估、RAG 知識 |
| Cyber Kill Chain | 攻擊階段模型 | 判斷事件處於攻擊鏈哪一段，越後段風險越高 |
| NIST SP 800-61 Rev. 3 | 事件應變建議，以 CSF 2.0 六大功能（Govern、Identify、Protect、Detect、Respond、Recover）組織 | 處置建議的流程依據 |
| MITRE D3FEND | 防禦技術對應 | 由 ATT&CK 技術推導對應的防禦動作 |
| SOC 分級實務 | TP / BP / FP 定義（BP 與 FP 的區分見 [24]）、升級準則 | 輸出分類定義與人工複核的升級規則 |

### 7.1 設計原則（來自 Deep Research）

| 領域思維模式 | 對應的設計決策 | 實作位置 |
|---|---|---|
| M1 Assume Breach | 「查無紀錄」不可直接結案；擴大查詢，預算用完仍不確定就升級 | Flowchart「資料足夠？」迴圈；Algorithm 1 第 05–09、18 行 |
| M2 事件與攻擊鏈脈絡 | 以事件為分析單位；攻擊鏈階段作為特徵與高風險規則 | ④ Evidence Store；⑥ 領域規則 |
| M3 錯誤成本不對稱 | TP 漏判率為首要指標；高風險時偏向升級；同時報告升級率 | Algorithm 2 第 06–08 行；§10 E1 |
| M4 看 TTPs 而非 IOCs | 以 ATT&CK 技術為知識單位；避免模型過度依賴 IP、hash | ⑥ ATT&CK KB；⑤ 特徵選擇 |
| M5 自動化要可驗證 | 每個結論附證據鏈；衝突時明確標示；「需人工複核」狀態 | ⑦ Decision；⑧ 報告格式 |

詳細的領域研究（5 個核心思維模式、3 個專業爭論、10 個深度理解問題）見 [`docs/proposal.md`](docs/proposal.md) 第 4 節。

---

## 8. Flowchart

```mermaid
flowchart TD
    S([Start]) --> I[/接收 Incident ID / 告警批次 / NL 問題/]
    I --> V{輸入格式有效？}
    V -- 否 --> E1[回傳錯誤訊息並要求補充] --> I
    V -- 是 --> PL[Planner：判斷意圖、拆解子任務]

    PL --> G[取得事件證據<br/>Evidence Store / Log Query]
    G --> GC{資料足夠？}
    GC -- 否，且未超過工具呼叫上限 --> G2[擴大查詢範圍<br/>相關主機 / 帳號 / 時間窗] --> G
    GC -- 否，已超過上限 --> GAP[標記「證據不足」] --> ML

    GC -- 是 --> ML[Analytics：分級模型<br/>P TP / BP / FP + SHAP]
    ML --> KB[Domain Knowledge：檢索 ATT&CK 技術<br/>與 playbook]
    KB --> RS[LLM 推理：整合證據<br/>推估攻擊鏈階段]
    RS --> F[Evidence Fusion：ML + LLM + 規則]

    F --> C{信心 ≥ 門檻<br/>且 ML 與 LLM 結論一致<br/>且未觸發高風險規則<br/>且證據足夠？}
    C -- 否 --> HR[標記「需人工複核」<br/>附上衝突點與不確定性]
    C -- 是 --> REC[產生分級與處置建議]

    HR --> OUT[/輸出事件報告/]
    REC --> OUT
    OUT --> FB{分析師是否修正？}
    FB -- 是 --> LOG[記錄回饋<br/>供後續重新訓練] --> END([End])
    FB -- 否 --> END
```

## 9. Algorithm (Pseudocode)

### Algorithm 1: SOC Triage Agent

```text
Algorithm 1: SOC Triage Agent
Input : Incident request Q (incident ID, alert batch, or NL question)
        Triage model M, ATT&CK knowledge base KB, playbook set PB
        Confidence threshold τ, tool-call budget B
Output: Triage report R

01: req ← ValidateAndParse(Q)
02: if req is invalid then return ErrorReport("missing or malformed input")
03: plan ← Planner.Decompose(req)                 ▷ subtasks: gather, classify, map, recommend
04: E ← ∅ ; calls ← 0
05: repeat                                         ▷ evidence gathering loop
06:     tool ← Planner.SelectTool(plan, E)
07:     E ← E ∪ tool.Execute(req, E)               ▷ every item carries its source reference
08:     calls ← calls + 1
09: until Planner.IsSufficient(E) or calls ≥ B
10: x ← ExtractFeatures(E)
11: p ← M.PredictProba(x)                          ▷ p = (p_TP, p_BP, p_FP)
12: φ ← SHAP(M, x)                                 ▷ top contributing features
13: S ← RetrieveSimilarIncidents(x, k)
14: T ← MapToATTACK(E, KB)                         ▷ techniques, tactics, kill-chain stage
15: K ← KB.Retrieve(T) ∪ PB.Retrieve(T)            ▷ RAG context
16: llm ← LLM.Reason(E, p, φ, S, T, K)             ▷ returns label, rationale, confidence
17: (label, conf, flags) ← FuseEvidence(p, llm, Rules(T))      ▷ Algorithm 2
18: if conf < τ or "conflict" ∈ flags or "high_risk" ∈ flags or not Planner.IsSufficient(E) then
19:     R.status ← "NEEDS_HUMAN_REVIEW"
20: else
21:     R.status ← "AUTO_TRIAGED"
22: R.actions ← PB.Recommend(label, T)
23: R ← R ∪ {label, conf, evidence: E, shap: φ, similar: S, attack: T, rationale: llm.rationale, flags}
24: return R
```

### Algorithm 2: Evidence Fusion

```text
Algorithm 2: FuseEvidence
Input : ML probabilities p, LLM output llm, rule results U
        Weights w_ml, w_llm (w_ml + w_llm = 1)
Output: label, confidence conf, flag set flags

01: flags ← ∅
02: q ← OneHotWithConfidence(llm.label, llm.confidence)
03: s ← w_ml · p + w_llm · q                      ▷ weighted class scores
04: label ← argmax(s) ; conf ← max(s)
05: if argmax(p) ≠ llm.label then flags ← flags ∪ {"conflict"}
06: if U contains a high-risk pattern then        ▷ e.g. late kill-chain stage
07:     flags ← flags ∪ {"high_risk"}
08:     if label ≠ TP and p_TP ≥ τ_safety then label ← TP    ▷ NFR2: prefer escalation
09: return (label, conf, flags)
```

**`IsSufficient(E)` 的判斷方式**：採規則判斷，不交給 LLM 自行決定，以避免 [3] 發現的過早結案；[25] 也觀察到，最後需要升級的告警，分析師會蒐集更多種類的資訊。三項都成立才算證據足夠：

1. 事件中每一筆告警都已取得對應的證據（evidence）。
2. 事件涉及的主要實體（帳號、主機）都至少有一筆上下文紀錄，例如登入、程序或網路活動。
3. 任一查詢回傳空結果時，必須確認同一資料來源在該時間窗內仍有其他紀錄，也就是 log 沒有中斷；無法確認時視為證據不足，而不是「沒有可疑活動」。

自然語言調查問題沒有告警清單，第 1 項改為「問題涉及的每個實體都已查詢過」。GUIDE 沒有原始 log，因此在 GUIDE 上第 3 項改為：檢查每筆告警的證據列是否齊全，並把代表「無此實體」的固定 ID 視為缺值，而不是一個真的實體（見 §5，已確認）。

**`OneHotWithConfidence` 的轉換方式**：LLM 自行回報的數值信心通常不可靠，因此只要求 LLM 回報「低／中／高」三級信心，分別對應 c = 0.5、0.7、0.9（實際數值在驗證集上調整）。LLM 判斷的類別得到 c，其餘兩類平分 1 − c。例如 LLM 判斷為 TP、信心「中」，則 q = (0.7, 0.15, 0.15)。

> 權重 `w_ml`、`w_llm` 與門檻 `τ`、`τ_safety` 將在驗證集上調整，不使用測試集調參。

---

## 10. Evaluation Plan

| 實驗 | 目的 | 資料 | Baselines | Metrics |
|---|---|---|---|---|
| E1 分級準確度 | Agent 分級是否優於單一方法 | GUIDE（依事件切分；另做依組織、時間切分） | ① 多數類別 ② Detector 歷史誤報率規則 ③ GBDT only ④ LLM only（無 KB） | Macro-F1、各類 Precision / Recall、**TP 漏判率**、**人工升級率**（兩者的取捨參考 [3] AIDA） |
| E2 ATT&CK 對應 | 知識整合是否正確 | GUIDE 中有 `MitreTechniques` 標註的告警（約 42.5% 的列） | LLM only vs. LLM + RAG | Technique / Tactic 層級 Precision、Recall |
| E3 調查推理 | Agent 是否能查 log 回答調查問題 | ExCyTIn-Bench | 論文公布的模型分數、無規劃的單輪 LLM | Benchmark reward / accuracy |
| E4 報告品質 | 報告是否有用、可信 | 抽樣 50 個事件 | 無 RAG 的報告 | 評分表（正確性、證據完整性、可執行性）：人工 + LLM-as-judge |
| E5 成本 | 實務可行性 | E1 / E3 | — | 每事件 token 數、延遲、工具呼叫次數 |
| Ablation | 各模組貢獻 | GUIDE | 分別移除 ⑤、⑥ 或升級規則 | 同 E1 |

## 11. Implementation Mapping

（規劃）目錄與模組對應：

| 架構模組 | 程式位置 |
|---|---|
| ② Input | `src/soc_agent/schemas.py` |
| ③ Planner | `src/soc_agent/agent/planner.py` |
| ④ Retrieval | `src/soc_agent/data/evidence_store.py`、`src/soc_agent/tools/log_query.py` |
| ⑤ Analytics | `src/soc_agent/analytics/triage_model.py`、`explain.py` |
| ⑥ Knowledge | `src/soc_agent/knowledge/attack_kb.py`、`playbooks/` |
| ⑦ Decision | `src/soc_agent/decision/fusion.py` |
| ⑧ Output | `src/soc_agent/report.py`、`app/dashboard.py` |
| 資料檢查（已完成） | `experiments/e0_profile_guide.py` |
| 實驗 | `experiments/e1_triage.py` … `e5_cost.py` |

## 12. How to Run

Agent 本體尚未實作，實作後更新本節。目前可執行的是 GUIDE 資料檢查：

```bash
python experiments/e0_profile_guide.py data/archive/GUIDE_Train.csv > experiments/results/guide_train_profile.json
```

## 13. Results

### E1（非 LLM 部分，2026-11-26）

由 `experiments/e1c_train_eval.py` 產生，完整結果見 `experiments/results/e1_results.md` 與 `e1_results.json`。測試集指標；GBDT 為 3 個 seed 的平均（標準差 ≤ 0.013）。這些方法不會升級，因此 ER = 0、MR = 1 − TP recall。

| 切分 | 方法 | Macro-F1 | TP recall | MR |
|---|---|---|---|---|
| 事件（官方 test，303,220 起） | 多數類別 | 0.219 | 0.000 | 1.000 |
| | Detector 歷史誤報率規則 | 0.675 | 0.421 | 0.579 |
| | GBDT | 0.780 | 0.747 | 0.253 |
| 組織（測試組織不在訓練集） | Detector 規則 | 0.426 | 0.122 | 0.878 |
| | GBDT | 0.477 | 0.683 | 0.317 |
| 時間（最晚 20%） | Detector 規則 | 0.704 | 0.429 | 0.571 |
| | GBDT | 0.765 | 0.740 | 0.260 |

觀察：GBDT 在事件與時間切分上明顯優於規則；但對**未見過的組織**泛化困難（Macro-F1 0.78 → 0.48），支持 T3 的疑慮。純 LLM baseline、完整 Agent（含升級）與 E2–E5 尚未執行。

### SHAP 與相似事件（2026-11-26）

由 `experiments/e1d_explain_similar.py` 產生（事件切分、seed 0；結果見 `experiments/results/e1d_summary.json`、`e1d_shap_importance.csv`、`e1d_triage_samples.jsonl`）。程式模組：`src/soc_agent/analytics/`（`features`、`triage_model`、`explain`、`similar`、`triage`），單元測試 `tests/test_analytics.py`（9 項通過）。

- 300 個測試事件的分級結果**全部**附有前 5 名 SHAP 特徵與 5 個相似歷史事件。
- 在 6,000 個類別平衡的測試事件上，**75%** 的 SHAP 貢獻來自 Detector 與 AlertTitle 的歷史標籤率；Tactic 數、攻擊鏈最遠階段只排第 29–34 名（共 81 個特徵）。模型主要判斷「像不像過去的事件」，而不是攻擊鏈位置，這支持把 R1–R5 放在模型之外作為硬性約束（M2、T2）。
- 5 個最近鄰訓練事件中，平均 **74%** 與查詢事件的真實標籤相同；最近鄰多數決正確率 78.3%，同一樣本上 GBDT 為 79.0%。

### 規則 R1–R5 與信心升級（不含 LLM，2026-11-26）

由 `experiments/e1e_rules_escalation.py` 產生（事件切分、GBDT seed 0；結果見 `experiments/results/e1e_rules_escalation.json`、`e1e_curve.csv`）。程式：`src/soc_agent/knowledge/rules.py`、`src/soc_agent/decision/fusion.py`；單元測試 `tests/test_rules_fusion.py`（全部 26 項測試通過）。沒有 LLM 時 s = p，不會有 conflict；GUIDE 沒有原始 log，這裡不套用 `IsSufficient`。

| 規則（驗證集） | 觸發比例 | 觸發時 TP 比例（基準 20.4%） |
|---|---|---|
| R1 Exfiltration／Impact／Ransomware | 15.0% | **7.0%** |
| R2 Credential Access + Lateral Movement | 0.03% | 52.2% |
| R3 Initial Access + Execution／Persistence／PrivEsc | 0.04% | 7.7% |
| R4 T1070 | 0.04% | 13.3% |
| R5 ≥ 3／4／5 個戰術 | 0.15%／0.06%／0.03% | 19.8%／13.3%／9.1% |

| 測試集 | τ | MR | ER |
|---|---|---|---|
| GBDT 不升級 | — | 25.5% | 0% |
| GBDT + 信心升級（驗證集在 ER ≤ 20% 下選出） | 0.50 | **18.0%** | 12.0% |
| GBDT + 信心升級 | 0.60 | 8.1% | 28.8% |
| GBDT + 信心 + R1–R5 | 0.50 | 17.8% | 26.7% |

觀察：
- 信心升級本身就能有效以人力換安全；曲線隨 τ 單調，符合 Proposition 1。
- **R1 在 GUIDE 上不是好的風險訊號**：GUIDE 的 Exfiltration 類別多為良性或誤報告警，R1 觸發的事件 TP 比例（7%）反而低於基準。加入 R1–R5 讓每個 τ 的 ER 增加 13–15 個百分點，MR 最多只降 0.3 個百分點。
- R2 是唯一明顯富含 TP 的規則（52%），但極少觸發。
- **決定（2026-11-26）**：R1–R5 維持不變，以便與設計一致比較；把「類別式攻擊鏈規則在 GUIDE 上精確度低」寫進論文 IV-F 與 V（限制與未來工作：每條規則先以環境標籤校準，才允許強制升級）。若日後要修改規則，需先建立 OpenSpec change。

### LLM 基準與 Agent 融合（E1f/E1g，2026-11-27）

- 模型：`gemini-3.8-flash`（付費層，temperature 0、low thinking、JSON schema 輸出）；400 次呼叫、0 次解析錯誤；Agent 平均 754 輸入 / 104 輸出 token、4.9 秒。
- 樣本：驗證 50 個（seed 101）調參，測試 150 個（seed 202；37 TP / 73 BP / 40 FP）只報告一次。其他方法在同一批 150 個事件上重新計分。
- Agent 尚未接 ATT&CK 檢索（without RAG）；LLM 看到證據摘要、GBDT 機率、SHAP 前 5、5 個相似事件、觸發的規則。
- 驗證集選出：w_ml = 0.9、τ = 0（只在 ML–LLM 衝突時升級）、規則不強制升級。

| 方法（150 個測試事件） | Macro-F1 | TP recall | MR | ER |
|---|---|---|---|---|
| GBDT only | 0.739 | 0.730 | 0.270 | – |
| GBDT + 信心升級（τ = 0.50） | 0.739 | 0.730 | 0.162 | 0.173 |
| LLM only | 0.127 | 0.946 | 0.054 | – |
| Agent 中 LLM 自己的標籤 | 0.735 | 0.730 | 0.270 | – |
| **Agent（融合 + 衝突升級）** | 0.734 | 0.730 | 0.189 | 0.080 |

發現：
1. 純 LLM 把 147/150 判為 TP、0 個 BP（匿名化證據 + assume breach 指示），無法單獨分級。
2. 有 ML 資訊時 LLM 幾乎跟隨 GBDT（138/150 一致；12 個分歧中 LLM 對 3、GBDT 對 4）。
3. LLM 的價值在於「分歧」是便宜的升級訊號：ER 8.0% 就把 MR 從 27.0% 降到 18.9%；GBDT 信心升級需 ER 17.3% 才到 MR 16.2%。提高 τ 後 Agent 曲線與 GBDT 相當或略好。
4. 95% bootstrap 區間重疊（Agent MR 6.9–32.4%，GBDT 12.8–41.7%），37 個 TP 下只能說是趨勢，不顯著。
5. 仍漏掉 7 個 GBDT 與 LLM 都給同一個非 TP 標籤的 TP 事件。

結果檔：`experiments/results/e1g_agent_eval.json`、`e1g_val_grid.csv`、`e1f_llm_cache.jsonl`。

### E2 ATT&CK 對應（2026-11-27）

- 知識庫：ATT&CK Enterprise v20.1 STIX（706 個技術、44 個緩解措施），`gemini-embedding-001` 向量 + cosine 檢索；GUIDE 標籤正規化到 v20.1（revoked 對應到取代者，deprecated 與 ICS 的 T08xx 刪除）。
- 樣本：測試集有標註的告警，每個 Category 最多 20 個（365 個、19 類，seed 303）。LLM 看不到標籤、告警標題、DetectorId。

| 方法 | Technique F1 | Parent F1 | Tactic F1 |
|---|---|---|---|
| Category prior（train） | 0.409 | 0.458 | 0.711 |
| Detector lookup（train） | 0.930 | 0.941 | 0.973 |
| LLM only | 0.307 | 0.371 | 0.705 |
| LLM + RAG（K=10） | 0.248 | 0.342 | 0.654 |

發現：GUIDE 的技術幾乎是 detector 的固定屬性（每個 detector 1.13 組）；檢索前 10 名只有 52% 含正確技術，而 RAG 有 94% 只從清單中選 → 檢索沒命中時 F1 掉到 0.029（LLM only 0.178）；命中時兩者相近（0.430 vs 0.415）。兩者都沒有產生不存在的技術 ID。結論：瓶頸是檢索召回率，檢索結果不應限制 LLM 的答案。

### E4 報告品質（2026-11-27）

- 50 個事件（取自 E1 的 150 個測試事件，seed 404），報告撰寫 `gemini-3.8-flash`，評分 `gemini-4-hydrogen`（不同模型、不知道條件），看得到證據與真實標籤。
- RAG 條件：事件的 ATT&CK 技術（沒有時取最相似的 5 個）與對應的緩解措施，附來源 ID。

| 指標 | 無 RAG | RAG |
|---|---|---|
| Correctness | 3.52 | 3.50 |
| Evidence completeness | 4.46 | 4.56 |
| Actionability | 4.16 | 3.76（−0.40，CI −0.66~−0.16） |
| Unsupported claims | 0.54 | 0.90（+0.36，CI 0.18~0.56） |
| 建議附來源 | 46% | 91% |
| 緩解措施 ID（有效率） | 0 | 2.7（100%） |

發現：正確性取決於決策本身（決策對的報告約 4.5、錯的約 1.7）；RAG 讓建議可追溯，但通用的緩解措施取代了針對事件的處置（被判為 BP/FP 的 37 個事件 actionability 4.22 → 3.73），沒有記錄技術的事件也被引導出無根據的對應。人工評分表已產生（`e4_human_review.md`、`e4_human_scores.csv`），待填。

### E5 成本（2026-11-27）

- Agent 每個事件的 LLM 成本：推理 1 次 + RAG 報告 1 次 = 0.005 美元（2027 起 0.010 美元），12.6 秒；付費層沒有任何重試。
- E1、E2、E4 全部 1,368 次呼叫（含評分）共 2.06 美元。ReAct 工具呼叫次數待 E3。

### 消融實驗（2026-11-27）

150 個測試事件，各版本都在 50 個驗證事件上重新調參（`experiments/results/e1h_ablation.json`）。

| 版本 | Macro-F1 | MR | ER |
|---|---|---|---|
| 完整 Agent | 0.734 | 0.189 | 0.080 |
| 移除 ⑤ 分析模組（GBDT、SHAP、相似事件） | 0.156 | 0.162 | 0.000 |
| 移除 ⑥ 知識模組（規則） | 0.734 | 0.189 | 0.093 |
| 移除升級機制 | 0.734 | 0.270 | 0.000 |
| 移除 LLM 推理（GBDT + 信心升級） | 0.739 | 0.162 | 0.173 |

發現：分類器決定標籤（移除後 LLM 把 132/150 判為 TP）；LLM 的分歧讓升級更省（ER 8.0% 時 MR 18.9%；GBDT 信心升級 ER 17.3% 時 MR 16.2%）；在 GUIDE 上規則沒有額外貢獻。

### E3 調查推理：不做（2026-11-27 決定）

ExCyTIn-Bench 需要 Docker + MySQL 與約 NT$80–150 的 API 費用，且論文已達 8 頁上限，因此不做；論文中實驗重新編號（報告品質改為 E3、成本改為 E4），Planner 的多步調查列為未來工作。

### E1i Conformal 升級：有保證的漏判率（2026-12-09）

由 `experiments/e1i_conformal.py` 產生（事件切分、GBDT seed 0，與 e1e 同一模型與切分；重建的機率與 e1e 數字一致：不升級 MR 25.5%，τ = 0.50 時 MR 18.0%、ER 12.0%）。結果見 `experiments/results/e1i_conformal.json`、`e1i_curve.csv`。不需 LLM，約 1 分鐘。

- **升級策略（TP 分數）**：GBDT 標成非 TP 的事件，若 `p_tp ≥ λ` 就升級。漏判 = 真實 TP、標成非 TP 且未升級。
- **門檻**：Conformal Risk Control（Angelopoulos 等，ICLR 2024），以驗證集的 TP 事件校準（n = 14,445），`λ̂ = max{λ : (n·R̂(λ) + 1)/(n + 1) ≤ α}`。若校準與測試的 TP 事件可交換，保證 **E[測試 MR] ≤ α**。對照組：「empirical」（不加 +1 修正，等同在驗證曲線上挑）與 e1e 的信心升級（在驗證集調到同一個 α）。

**完整驗證集校準（303,220 個測試事件）**

| α | λ̂ | 測試 MR | 測試 ER | 信心升級在同 α 的測試 MR / ER |
|---|---|---|---|---|
| 0.05 | 0.166 | 4.9% | 23.5% | 4.8% / 39.9% |
| 0.10 | 0.273 | 10.0% | 15.7% | 9.9% / 25.6% |
| 0.15 | 0.313 | 14.9% | 9.5% | 14.8% / 17.5% |
| 0.20 | 0.369 | 20.2% | 4.2% | 19.7% / 9.4% |
| 0.25 | 0.461 | 24.9% | 0.5% | 25.0% / 1.4% |

在 e1e 的操作點（MR 18.0%）上，信心升級需要 ER 12.0%，TP 分數策略只要約 6.8%（`e1i_curve.csv`）。

**少量標註校準（從驗證集抽 n 個 TP 事件，各 1,000 次）**：模擬新環境只有少量分析師標註的情況。

| n | α | CRC 平均測試 MR | empirical 平均測試 MR | CRC 平均 ER | empirical 平均 ER |
|---|---|---|---|---|---|
| 50 | 0.10 | **9.8%** | 11.9%（超過 α） | 16.3% | 13.6% |
| 100 | 0.10 | **9.9%** | 10.9%（超過 α） | 15.9% | 14.6% |
| 300 | 0.10 | **10.0%** | 10.3% | 15.7% | 15.3% |
| 1000 | 0.10 | 10.0% | 10.1% | 15.7% | 15.5% |

觀察：
- **同樣的漏判率，升級量約少四成**（漏判率 10%、15%、18% 時分別少 39%、46%、43%）：信心升級把 BP↔FP 之間的猶豫也送給人；TP 分數策略只在「可能漏掉真實攻擊」時升級，直接對準 NFR2 的首要指標。代價是自動處理事件的整體正確率較低（α = 0.15 時 81.4% vs. 86.5%），因為 BP 與 FP 互相誤判的事件不升級；兩者都不是 TP，不影響 MR。
- **少量標註時，CRC 的修正有作用**：n ≤ 100 時 empirical 門檻的平均 MR 在 α ≤ 0.20 都超過目標，CRC 在所有 α 都在目標內。n ≥ 1,000 時兩者幾乎相同。
- **保證是「平均」不是「每次」**：單次抽樣的 MR 超過 α 的比例約 25–63%。若需要高機率保證，可改用 RCPS / Learn-then-Test。
- **可交換性的限制**：驗證集來自 GUIDE train 檔、測試集來自 test 檔。α = 0.20 時測試 MR 為 20.2%，略高於 α，顯示兩者有輕微分布差異。換到新組織（org 切分）時可交換性不成立，需要用新組織的標註重新校準（見 Limitations）。

### E1j LLM 衝突升級 vs. Conformal 門檻（2026-12-21）

由 `experiments/e1j_llm_vs_conformal.py` 產生，在 E1f 同一批 150 個測試事件（37 個 TP）上比較，不呼叫 API。λ 取自 E1i，以完整驗證集校準。結果見 `experiments/results/e1j_llm_vs_conformal.json`。

| 升級方式 | MR | ER |
|---|---|---|
| Agent（ML/LLM 衝突，E1g 選出的設定） | 18.9% | 8.0% |
| Conformal，α = 0.20（不用 LLM） | 18.9% | 6.0% |
| Conformal，α = 0.15（不用 LLM） | 8.1% | 12.7% |
| p_TP 最高的 12 個非 TP 標籤（與 Agent 同樣件數，事後比較） | 16.2% | 8.0% |

觀察：
- 與 α = 0.20 及同件數版本相比，配對 bootstrap 95% 區間都包含 0，差異不顯著；**沒有證據顯示 LLM 衝突比 p_TP 門檻更適合用來升級**。LLM 的角色定位為解釋與報告。
- 實測的 Agent 關閉 R1–R5，也沒有 Planner 與 `IsSufficient`（視為成立），因此命題 2 不適用於這個操作點。論文已照此修正。

### E1k–E1m 組織歷史、新公司適應與漏判目標（2026-12-21）

不呼叫 LLM；3 個 seed 平均。結果見 `experiments/results/e1k_*.json`、`e1l_*.json`、`e1m_seed*.json`。

**E1k 組織歷史特徵**：加入公司、公司 × detector、公司 × 標題的歷史標籤率（只用訓練資料，訓練列為 out-of-fold；組織 ID 不是特徵）。

| 切分 | 原版 F1 / MR | 加組織歷史 F1 / MR |
|---|---|---|
| 事件 | 0.780 / 25.3% | 0.946 / 5.8% |
| 時間 | 0.765 / 26.0% | 0.927 / 7.7% |
| 組織（未見過的公司） | 0.477 / 31.7% | 0.358 / 26.6% |

- 進步來自同一家公司對同類警報的判定很一致，不代表更會辨認攻擊；換到新公司反而更差。因此不取代論文的分類器。

**E1l 少量標註適應**：105 家至少有 250 起事件的未見過公司，每種 k 都在同一批後續事件（153,684 起）上評分。

| 標註數 k | F1 | MR（全部事件） | 查公司過去判定的 F1 |
|---|---|---|---|
| 0（原版模型） | 0.447 | 32.1% | — |
| 10 | 0.848 | 18.7% | 0.698 |
| 50 | 0.893 | 12.4% | 0.849 |
| 100 | 0.900 | 10.9% | 0.859 |
| 200 | 0.900 | 9.2% | 0.896 |

- 按公司分組的 out-of-fold 編碼在驗證公司有改善，但測試公司沒有重現（F1 0.473 → 0.490，MR 31.9% → 38.9%），不採用。

**E1m 以公司為單位的 Conformal**：把每家公司的 MR 當作損失，可交換單位由事件改為公司。以每家公司平均計算，目標 α = 0.15：

| k | 不升級 MR | 用事件校準 MR | 用公司校準 MR / ER（1,000 次隨機分組平均） |
|---|---|---|---|
| 0 | 41.1% | 25.3% | 14.3% / 28.2% |
| 10 | 51.6% | 44.0% | 14.6% / 29.2% |
| 50 | 46.5% | 40.2% | 14.5% / 23.9% |
| 100 | 43.1% | 38.3% | 14.6% / 20.4% |
| 200 | 38.5% | 35.3% | 14.6% / 19.9% |

- 全部事件的 MR 主要反映大公司；每家公司平均的 MR 高很多，兩者都要報告。
- 保證的是平均：單次分組的平均 MR 約落在 8–22%，單次測試分組為 14.8–19.4%。只涵蓋至少 250 起事件且有 TP 的 191 家公司。
- 標籤是分析師的判定，MR 是與判定的一致程度，不是與真實攻擊相比。

### E2b 混合檢索：ATT&CK 對應的召回率（2026-12-09）

由 `experiments/e2b_hybrid_retrieval.py` 產生，在 E2 同一批 365 個告警上比較檢索器（不呼叫 LLM）。結果見 `experiments/results/e2b_hybrid_retrieval.json`、`e2b_retrieved.csv`。Dense 結果直接讀 `e2_sample.csv`，Recall@10 = 0.4316，與 E2 相同。

| 檢索器 | Recall@1 | Recall@5 | Recall@10 | Hit@10 | 與 dense 的 Recall@10 差（95% CI） |
|---|---|---|---|---|---|
| dense（E2，gemini-embedding-001） | 0.130 | 0.307 | 0.432 | 0.523 | — |
| BM25（技術文件） | 0.022 | 0.124 | 0.212 | 0.323 | −0.27 ~ −0.17 |
| dense + BM25（RRF） | 0.095 | 0.233 | 0.355 | 0.477 | −0.11 ~ −0.05 |
| 歷史對應（detector → 告警特徵 → 類別） | 0.715 | 0.976 | 0.995 | 0.997 | +0.52 ~ +0.61 |
| hybrid（歷史前 5 + dense/BM25 補足） | 0.715 | 0.976 | 0.982 | 0.995 | +0.50 ~ +0.59 |
| RRF（歷史、dense、BM25） | 0.267 | 0.636 | 0.907 | 0.975 | +0.43 ~ +0.52 |
| **歷史對應，不用 detector** | 0.573 | 0.879 | **0.937** | 0.959 | +0.46 ~ +0.55 |
| hybrid，不用 detector | 0.573 | 0.879 | 0.904 | 0.945 | +0.42 ~ +0.51 |

觀察：
- **文字檢索幫不上忙**：GUIDE 的告警只有類別、實體類型等欄位，標題已匿名化，關鍵字太少；BM25 與 dense 融合後反而比 dense 差。
- **「過去類似告警被標成什麼技術」才是有效的檢索來源**：即使不用 detector，只用告警類別與可讀欄位（實體類型、判定、威脅家族等）的訓練集統計，Recall@10 也從 0.43 提高到 0.94。用 detector 時接近 1.0，但這和 E2 的 detector 查表是同一個現象（98% 的樣本 detector 出現在訓練集）。
- 這是以案例為基礎的檢索（case-based retrieval），需要有標註的歷史告警；「不用 detector」只是不拿 detector 當查詢鍵，歷史資料裡仍有同一個 detector 的告警，因此 0.94 不能代表全新的 detector；新組織或新 detector 剛上線時只能退回類別統計。
- **端到端 LLM F1 尚未跑**：執行 `--llm --retriever history_nodet`（及 `hybrid`），約 365 次呼叫，需 `GEMINI_API_KEY`。
- 本機 cross-encoder reranker 未測：實驗環境無法下載 Hugging Face 模型。

## 14. Limitations & Risks

| 風險 | 影響 | 對策 |
|---|---|---|
| GUIDE 告警標題與實體欄位為匿名化 ID（已確認） | LLM 難以從語意理解告警 | 分級以 ML 為主；LLM 負責知識整合與報告；原始 log 推理改用 ExCyTIn |
| GUIDE 依論文只涵蓋兩週、來自單一廠商生態系 | 泛化能力有限 | 在 Limitations 中說明；以 ExCyTIn / BOTS 做跨資料集展示 |
| 類別不平衡 | TP 召回率偏低 | class weight、以 TP 漏判率為首要指標 |
| LLM 幻覺 | 錯誤的 ATT&CK 對應或建議 | RAG、要求引用來源、與 ML 結果交叉檢查、衝突時交給人工 |
| LLM 成本與延遲 | 無法處理大量告警；實驗花費上限約 550 美元（以 [3] 每告警 0.109 美元、5 次 × 1,000 事件估算） | 工具呼叫上限 B 與 token 預算；先用 200 個事件的小樣本開發；若 E5 顯示成本過高，改為只對 ML 不確定的事件呼叫 LLM（可選優化） |
| 開發時程只有 6 週 | 實驗可能無法全部完成 | 依優先順序執行：E1 → E2 → E5 → E3 → E4；第 5 週 ExCyTIn 仍無法運作就改用 BOTS v3 |

## 15. Changelog

| 版本 | 日期 | 內容 |
|---|---|---|
| v0.1 | 2026-11-02 | Proposal 階段初版：Problem、Requirements、Architecture、Flowchart、Pseudocode、Evaluation Plan |
| v0.2 | 2026-11-02 | 加入 GUIDE_Train.csv 實際檢查結果：確認匿名化欄位、標籤分布、`MitreTechniques` 覆蓋率、處置標籤缺值 |
| v0.3 | 2026-11-03 | 證據不足（用完工具呼叫上限）改為標記後繼續分析，並列入升級條件（Flowchart、Algorithm 1 第 18 行）；LLM 成本對策改為工具與 token 預算，「只對不確定事件呼叫 LLM」列為可選優化 |
| v0.4 | 2026-11-03 | 定義 `IsSufficient(E)` 與 `OneHotWithConfidence`；補充 Planner 決策點、回饋的用途、LLM 成本估算與時程風險 |
| v0.5 | 2026-11-03 | 新增 SOC 實務文獻 [24]–[26]，`IsSufficient` 的設計依據加入 [25] |
| v0.6 | 2026-11-03 | 補上 ExCyTIn-Bench 官方 repo 與授權；資料切分改以 `OrgId` + `IncidentId` 為鍵；How to Run 加入資料檢查指令 |
| v0.7 | 2026-11-03 | 列出高風險攻擊鏈規則 R1–R5；說明 `IsSufficient` 第 3 項在 GUIDE 上的檢查方式 |
| v0.8 | 2026-11-03 | R3 改為不要求先後順序（GUIDE 時間戳記有雜訊） |
| v0.9 | 2026-11-26 | §5 待確認項目完成；GBDT 改用 scikit-learn 直方圖 GBDT；§13 加入 E1 非 LLM 結果、SHAP 與相似事件、R1–R5 與信心升級；決定 R1 不修改、作為發現報告 |
| v1.0 | 2026-11-27 | §13 加入 LLM 基準與 Agent 融合結果（gemini-3.8-flash，150 個測試事件）；e1f 支援平行呼叫（付費層） |
| v1.1 | 2026-11-27 | §13 加入 E2（ATT&CK v20.1 知識庫與對應）、E4（報告品質，LLM judge）、E5（成本） |
| v1.2 | 2026-11-27 | §13 加入消融實驗；決定不做 E3（ExCyTIn），論文實驗重新編號 |
| v1.3 | 2026-12-09 | §13 加入 E1i（Conformal Risk Control 升級）與 E2b（混合檢索，不含 LLM）；requirements 加入 rank-bm25 |
| v1.4 | 2026-12-21 | §13 加入 E1j（LLM 衝突升級 vs. Conformal）；論文註明 Planner 與 `IsSufficient` 未實作、命題 2 需啟用規則 |
| v1.5 | 2026-12-21 | §13 加入 E1k（組織歷史特徵）、E1l（新公司少量標註適應）、E1m（以公司為單位的 Conformal）；論文加入新公司結果 |
