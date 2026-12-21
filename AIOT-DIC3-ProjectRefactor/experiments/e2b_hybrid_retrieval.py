"""E2b: hybrid retrieval for ATT&CK mapping (fixes the E2 bottleneck: retrieval recall).

E2 found that LLM + RAG lost to LLM only because the dense top-10 held a true
technique for only about half of the alerts, and the LLM almost always chose
from the list. This script compares retrievers on the same 365 alerts
(experiments/results/e2_sample.csv), with no LLM call unless --llm is given.

Retrievers (each returns a ranked list of ATT&CK v20.1 technique IDs)
  dense         the E2 list (gemini-embedding-001, cosine), read from e2_sample.csv
  bm25          BM25 over the same technique documents, query = alert description
                with CamelCase split and the category expanded to its tactic name
  dense+bm25    reciprocal rank fusion (RRF, k = 60) of the two
  history       techniques seen on similar past alerts in the training split, by
                frequency: same detector, then same alert profile (category and
                readable fields, no detector), then same category
  hybrid        history first, then the RRF of dense and bm25 to fill the list
  rrf_all       RRF of history, dense and bm25
  history_nodet history without the detector (profile, then category)
  hybrid_nodet  history_nodet top-5, then dense to fill the list
Metrics: technique / parent recall@K (mean share of true techniques in the top K,
as in E2), hit@K (at least one true technique), K in {1, 3, 5, 10}, overall and by
whether the alert's detector appears in train; 95% bootstrap interval of the
recall@10 difference against dense.

--llm reruns the E2 llm_rag prompt with the top-10 of --retriever as candidates
(mode llm_rag_<retriever>, cached in e2_llm_cache.jsonl) and reports the same
F1 metrics as E2. It needs GEMINI_API_KEY; about 365 calls.

Inputs: e2_sample.csv; data/processed/e2b/e2_sample_fields.parquet (the readable
fields of the 365 alerts) and train_alert_groups.parquet (train alerts with
techniques, grouped by detector, fields and technique set, with counts). Both come
from the same aggregation as e2_attack_mapping.py; see build_inputs() for the SQL.

Usage (from AIOT-DIC3-ProjectRefactor/):
    ../.venv/bin/python experiments/e2b_hybrid_retrieval.py
    ../.venv/bin/python experiments/e2b_hybrid_retrieval.py --llm --retriever hybrid
Writes experiments/results/e2b_hybrid_retrieval.json and e2b_retrieved.csv.
"""
import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from rank_bm25 import BM25Okapi

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from soc_agent.knowledge.attack_kb import TECH_RE, AttackKB  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--llm", action="store_true", help="rerun the E2 llm_rag prompt with the chosen retriever")
ap.add_argument("--retriever", default="hybrid")
ap.add_argument("--model", default="gemini-3.8-flash")
ap.add_argument("--workers", type=int, default=8)
args = ap.parse_args()
t0 = time.time()
R = Path("experiments/results")
D = Path("data/processed/e2b")
KS = [1, 3, 5, 10]
RRF_K = 60
B = 2000

AGG = """
  SELECT OrgId, IncidentId, AlertId,
         any_value(Category) AS category, any_value(DetectorId) AS detector,
         string_agg(DISTINCT MitreTechniques, ';') AS techniques_raw,
         count(*) AS n_evidence,
         string_agg(DISTINCT EntityType || '/' || EvidenceRole, ', ') AS entities,
         string_agg(DISTINCT SuspicionLevel, ', ') AS suspicion,
         string_agg(DISTINCT LastVerdict, ', ') FILTER (WHERE LastVerdict NOT LIKE 'DomainPII%') AS verdict,
         string_agg(DISTINCT ThreatFamily, ', ') AS threat_family,
         string_agg(DISTINCT AntispamDirection, ', ') AS mail_direction,
         string_agg(DISTINCT ResourceType, ', ') AS resource_type
  FROM '{path}' WHERE MitreTechniques IS NOT NULL
  GROUP BY OrgId, IncidentId, AlertId"""
FIELDS = ["entities", "suspicion", "verdict", "threat_family", "mail_direction", "resource_type"]


def build_inputs(sample: pd.DataFrame) -> None:
    """Create the two input files from the GUIDE parquet files (needs about 2 GB of memory)."""
    import duckdb
    D.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    k = sample["key"].str.split(":", expand=True)
    con.register("keys", pd.DataFrame({"OrgId": k[1].astype("int64"), "IncidentId": k[2].astype("int64"),
                                       "AlertId": k[3].astype("int64")}))
    q = AGG.format(path="data/processed/guide_test.parquet").replace(
        "WHERE MitreTechniques IS NOT NULL",
        "WHERE MitreTechniques IS NOT NULL AND (OrgId, IncidentId, AlertId) IN "
        "(SELECT (OrgId, IncidentId, AlertId) FROM keys)")
    con.execute(q).df().to_parquet(D / "e2_sample_fields.parquet")
    con.execute(f"""SELECT category, detector, {', '.join(FIELDS)}, techniques_raw, count(*) AS n
                    FROM ({AGG.format(path='data/processed/guide_train.parquet')}) GROUP BY ALL""").df() \
        .to_parquet(D / "train_alert_groups.parquet")


kb = AttackKB()
sample = pd.read_csv(R / "e2_sample.csv")
if not (D / "train_alert_groups.parquet").exists():
    build_inputs(sample)
fields = pd.read_parquet(D / "e2_sample_fields.parquet")
fields["key"] = "test:" + fields["OrgId"].astype(str) + ":" + fields["IncidentId"].astype(str) + ":" + \
    fields["AlertId"].astype(str)
sample = sample.merge(fields.drop(columns=["category", "techniques_raw"]), on="key", how="left", validate="1:1")
assert sample["detector"].notna().all(), "sample alerts missing from e2_sample_fields.parquet"
sample["truth"] = sample["truth"].str.split(";")
sample["dense"] = sample["retrieved"].str.split(";")


def norm_set(raw) -> list[str]:
    ids = {x for s in str(raw).split(";") for x in [s.strip()] if x}
    return sorted({n for x in ids if (n := kb.normalize(x))})


def describe(r) -> str:          # identical to e2_attack_mapping.describe
    lines = [f"Alert category: {r['category']}. Evidence rows: {r['n_evidence']}.",
             f"Entities (type/role): {r['entities']}."]
    for col, name in [("suspicion", "Suspicion level"), ("verdict", "Last verdict"), ("threat_family", "Threat family"),
                      ("mail_direction", "Mail direction"), ("resource_type", "Resource type")]:
        if isinstance(r[col], str) and r[col]:
            lines.append(f"{name}: {r[col]}.")
    return "\n".join(lines)


sample["description"] = [describe(r) for _, r in sample.iterrows()]

# ----- BM25 over the technique documents -----


def tokens(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text))          # CredentialAccess -> Credential Access
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1]


docs = [tokens(kb.document(t)) for t in kb.ids]
bm25 = BM25Okapi(docs)
STOP = {"alert", "category", "evidence", "rows", "entities", "type", "role", "related", "impacted", "level",
        "last", "verdict", "family", "direction", "resource", "null", "nan", "none"}


def bm25_rank(r, k=20) -> list[str]:
    q = [t for t in tokens(r["description"]) if t not in STOP and not t.isdigit()]
    s = bm25.get_scores(q)
    return [kb.ids[j] for j in np.argsort(-s)[:k]]


sample["bm25"] = [bm25_rank(r) for _, r in sample.iterrows()]

# ----- history priors from the training split -----
tr = pd.read_parquet(D / "train_alert_groups.parquet")
tr["truth"] = tr["techniques_raw"].map(norm_set)
tr = tr[tr["truth"].map(len) > 0]
for c in FIELDS:
    tr[c] = tr[c].fillna("")
    sample[c] = sample[c].fillna("")
tr["profile"] = tr[["category"] + FIELDS].astype(str).agg("|".join, axis=1)
sample["profile"] = sample[["category"] + FIELDS].astype(str).agg("|".join, axis=1)


def freq_table(key: str) -> dict:
    out = {}
    for kv, g in tr.groupby(key):
        c = Counter()
        for ids, n in zip(g["truth"], g["n"]):
            for t in ids:
                c[t] += n
        out[kv] = [t for t, _ in c.most_common()]
    return out


by_det, by_prof, by_cat = freq_table("detector"), freq_table("profile"), freq_table("category")


def dedupe(*lists, k=20) -> list[str]:
    out = []
    for lst in lists:
        for t in lst:
            if t not in out:
                out.append(t)
    return out[:k]


sample["detector_seen"] = sample["detector"].isin(by_det.keys())
sample["history"] = [dedupe(by_det.get(d, []), by_prof.get(p, []), by_cat.get(c, []))
                     for d, p, c in zip(sample["detector"], sample["profile"], sample["category"])]


def rrf(*lists, k=20) -> list[str]:
    s = Counter()
    for lst in lists:
        for rank, t in enumerate(lst):
            s[t] += 1.0 / (RRF_K + rank + 1)
    return [t for t, _ in s.most_common(k)]


sample["dense+bm25"] = [rrf(a, b) for a, b in zip(sample["dense"], sample["bm25"])]
sample["hybrid"] = [dedupe(h[:5], f) for h, f in zip(sample["history"], sample["dense+bm25"])]
sample["rrf_all"] = [rrf(h, a, b) for h, a, b in zip(sample["history"], sample["dense"], sample["bm25"])]
# the detector is not used as a key (profile, then category); its past alerts still count in the tables
sample["history_nodet"] = [dedupe(by_prof.get(p, []), by_cat.get(c, []))
                           for p, c in zip(sample["profile"], sample["category"])]
sample["hybrid_nodet"] = [dedupe(h[:5], f) for h, f in zip(sample["history_nodet"], sample["dense"])]
RETRIEVERS = ["dense", "bm25", "dense+bm25", "history", "hybrid", "rrf_all", "history_nodet", "hybrid_nodet"]
print(f"[{time.time() - t0:5.0f}s] {len(sample)} alerts; detector seen in train: {sample['detector_seen'].mean():.3f}",
      flush=True)


def parent(ids):
    return {x.split(".")[0] for x in ids}


def recall_at(lists, truths, k, level="technique"):
    f = (lambda x: set(x)) if level == "technique" else parent
    return np.array([len(f(lst[:k]) & f(t)) / len(f(t)) for lst, t in zip(lists, truths)])


def hit_at(lists, truths, k):
    return np.array([float(bool(set(lst[:k]) & set(t))) for lst, t in zip(lists, truths)])


res = {"n_alerts": len(sample), "detector_seen_share": round(float(sample["detector_seen"].mean()), 4),
       "rrf_k": RRF_K, "hybrid": "history top-5, then RRF(dense, bm25)", "retrievers": {}, "by_detector_seen": {}}
rng = np.random.default_rng(0)
boot = [rng.integers(0, len(sample), len(sample)) for _ in range(B)]
dense10 = recall_at(sample["dense"], sample["truth"], 10)
for m in RETRIEVERS:
    r = {}
    for k in KS:
        r[f"recall@{k}"] = round(float(recall_at(sample[m], sample["truth"], k).mean()), 4)
        r[f"parent_recall@{k}"] = round(float(recall_at(sample[m], sample["truth"], k, "parent").mean()), 4)
        r[f"hit@{k}"] = round(float(hit_at(sample[m], sample["truth"], k).mean()), 4)
    d = recall_at(sample[m], sample["truth"], 10) - dense10
    diffs = np.sort([d[i].mean() for i in boot])
    r["recall@10_minus_dense_ci95"] = [round(float(diffs[int(0.025 * B)]), 4), round(float(diffs[int(0.975 * B)]), 4)]
    res["retrievers"][m] = r
    for seen in [True, False]:
        g = sample[sample["detector_seen"] == seen]
        res["by_detector_seen"].setdefault(str(seen), {"n": len(g)})[m] = {
            "recall@10": round(float(recall_at(g[m], g["truth"], 10).mean()), 4) if len(g) else None,
            "hit@10": round(float(hit_at(g[m], g["truth"], 10).mean()), 4) if len(g) else None}

sample[["key", "category", "detector_seen"]].assign(
    truth=sample["truth"].map(";".join), **{m: sample[m].map(lambda x: ";".join(x[:10])) for m in RETRIEVERS}
).to_csv(R / "e2b_retrieved.csv", index=False)

# ----- optional: rerun the LLM with the new candidates -----
if args.llm:
    from pydantic import BaseModel, Field
    from concurrent.futures import ThreadPoolExecutor
    from soc_agent.agent.llm import GeminiJudge, ModelUnavailable, QuotaExhausted

    class Mapping(BaseModel):
        techniques: list[str] = Field(description="1 to 5 ATT&CK technique IDs such as T1566 or T1566.001, most likely first")
        rationale: str = Field(description="At most two sentences citing the alert fields used")

    SYSTEM = """You are a SOC analyst mapping a security alert to MITRE ATT&CK Enterprise (v20.1) techniques.
Return 1 to 5 technique IDs (format T1234 or T1234.001), most likely first. Use sub-techniques
only when the evidence supports them. Include only techniques the evidence supports.
Alert titles, account names, hosts and IPs are anonymized, so rely on the fields shown."""
    mode = f"llm_rag_{args.retriever.replace('+', '_')}"
    judge = GeminiJudge(model=args.model, min_interval_s=0.2, cache_path=R / "e2_llm_cache.jsonl", schema=Mapping)

    def block(ids):
        return "\n".join(f"- [source: ATT&CK v{kb.version} {t}] {t} {kb.techniques[t]['full_name']} "
                         f"(tactics: {', '.join(kb.techniques[t]['tactics'])}): {kb.techniques[t]['description'][:220]}"
                         for t in ids if t in kb.techniques)

    def run(i):
        r = sample.iloc[i]
        judge.judge(mode, r["key"], SYSTEM,
                    f"Map this alert to ATT&CK techniques.\n\n{r['description']}\n\n"
                    f"Candidate techniques retrieved from the ATT&CK v{kb.version} knowledge base "
                    f"(most similar first):\n{block(r[args.retriever][:10])}\n\n"
                    "Prefer techniques the evidence supports; you may choose techniques outside the list. "
                    "Return the technique IDs and a short rationale that cites the sources used.")
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for f in [ex.submit(run, i) for i in range(len(sample))]:
                f.result()
    except (QuotaExhausted, ModelUnavailable) as e:
        print(f"Stopped; rerun to resume. {e}", flush=True)

    def clean(pred):
        out = []
        for x in pred[:5]:
            x = str(x).strip().upper()
            n = kb.normalize(x) if TECH_RE.match(x) else None
            if (n or x) not in out:
                out.append(n or x)
        return out

    def f1(rows, lv):
        g = {"technique": set, "parent": parent, "tactic": kb.tactics_of}[lv]
        tp = sum(len(g(p) & g(t)) for p, t in rows)
        pr = tp / max(1, sum(len(g(p)) for p, _ in rows))
        rc = tp / max(1, sum(len(g(t)) for _, t in rows))
        return round(2 * pr * rc / max(1e-9, pr + rc), 4)

    recs = {k[2]: v for k, v in judge.cache.items() if k[0] == mode and k[1] == args.model}
    rows = [(clean(recs[k]["techniques"]), t) for k, t in zip(sample["key"], sample["truth"]) if k in recs]
    res["llm"] = {"mode": mode, "retriever": args.retriever, "n": len(rows),
                  **{f"{lv}_f1": f1(rows, lv) for lv in ["technique", "parent", "tactic"]}}

res["seconds"] = round(time.time() - t0)
json.dump(res, open(R / "e2b_hybrid_retrieval.json", "w"), indent=1)
print(json.dumps(res, indent=1))
