"""Build docs/data.js for the demo site from saved experiment records (no LLM calls).

The site replays the 150 E1f test incidents with the evidence, GBDT output, LLM
judgment, fused decision and (for the 50 E3 incidents) the written report. The
script stops if the replayed decisions do not reproduce the published results.

Usage (run from AIOT-DIC3-ProjectRefactor/; needs data/processed):
    ../.venv/bin/python experiments/build_demo_data.py
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from soc_agent.agent.evidence import load_alert_rows  # noqa: E402
from soc_agent.analytics.explain import Explainer  # noqa: E402
from soc_agent.analytics.features import build_matrix, load_tables, make_splits  # noqa: E402
from soc_agent.analytics.similar import SimilarIncidents  # noqa: E402
from soc_agent.analytics.triage_model import TriageModel  # noqa: E402
from soc_agent.decision.fusion import LLMJudgment, decide, fuse_evidence  # noqa: E402
from soc_agent.knowledge.rules import RuleInput, fired_rules  # noqa: E402

R = Path("experiments/results")
OUT = Path("../docs/data.js")
MODEL, W_ML, TAU, MAX_ALERTS = "gemini-3.8-flash", 0.9, 0.0, 30
load = lambda f: json.loads((R / f).read_text())  # noqa: E731
lines = lambda f: [json.loads(x) for x in (R / f).read_text().splitlines()]  # noqa: E731

s = pd.read_csv(R / "e1f_sample_test.csv")
keys = list(s["incident"])
llm = {c["incident"]: c for c in lines("e1f_llm_cache.jsonl") if c["model"] == MODEL and c["mode"] == "agent"}
reports = {c["incident"]: c for c in lines("e4_report_cache.jsonl") if c["mode"] == "rag"}

inc, alerts = load_tables()
X, y, idx, _, _ = build_matrix(inc, alerts, make_splits(inc)["incident"])
model = TriageModel.load("data/processed/models/e1_gbdt_incident_seed0.pkl")
Xs = X.loc[keys]
p = model.predict_proba(Xs)
assert np.allclose(p, s[["p_tp", "p_bp", "p_fp"]].to_numpy(), atol=1e-6), "model differs from the saved sample"
tops = Explainer(model).top_features(Xs, k=5)
sims = SimilarIncidents(k=5).fit(X.loc[idx["train"]], y[idx["train"]]).query(Xs)
rows = load_alert_rows(keys)
text = lambda v: v if isinstance(v, str) else ""  # noqa: E731

incidents = []
for i, k in enumerate(keys):
    a = rows[rows["kid"] == k]
    t0 = a["ts"].min()
    techs = sorted({t for v in a["techniques"].dropna() for t in v.split(";") if t})
    j = llm[k]
    d = decide(fuse_evidence(p[i], LLMJudgment(j["label"], j["confidence"], j["rationale"]), [], w_ml=W_ML), tau=TAU)
    rep = reports.get(k)
    incidents.append({
        "id": k.split(":", 1)[1], "truth": s["y"][i], "p": [round(float(v), 4) for v in p[i]], "gbdt": s["gbdt"][i],
        "llm": {"label": j["label"], "conf": j["confidence"], "why": j["rationale"]},
        "agent": {"label": d.label, "conf": round(d.conf, 3), "esc": d.status == "NEEDS_HUMAN_REVIEW"},
        "rules": fired_rules(RuleInput.from_categories(a["category"], techs)),
        "n_alerts": len(a), "n_evidence": int(a["n_evidence"].sum()), "techs": techs,
        "alerts": [{"id": str(r["AlertId"]), "min": round((r["ts"] - t0).total_seconds() / 60), "cat": r["category"],
                    "tech": text(r["techniques"]).replace(";", ", "), "ent": text(r["entities"]),
                    "susp": text(r["suspicion"]), "verdict": text(r["verdict"]), "n": int(r["n_evidence"])}
                   for _, r in a.head(MAX_ALERTS).iterrows()],
        "shap": [{"f": f["feature"], "v": float(f"{f['value']:.3g}"), "c": round(f["contribution"], 2),
                  "to": f["toward_class"], "dir": f["direction"]} for f in tops[i]],
        "sims": [{"id": z["incident"].split(":", 1)[1], "label": z["label"], "d": round(z["distance"], 2)} for z in sims[i]],
        "report": {f: rep[f] for f in ["summary", "attack_mapping", "furthest_stage", "evidence_chain",
                                       "recommendations", "escalation_explanation", "limitations"]} if rep else None,
    })

# The replay must reproduce the published agent and conformal results on these 150 incidents.
pub = load("e1j_llm_vs_conformal.json")["methods"]
tp = [q for q in incidents if q["truth"] == "TP"]
assert sum(q["agent"]["esc"] for q in incidents) == pub["agent_conflict"]["escalated"]
assert sum(not q["agent"]["esc"] and q["agent"]["label"] != "TP" for q in tp) == pub["agent_conflict"]["missed_tp"]
crc = [{"alpha": a["alpha"], "lam": a["crc"]["lam"], "mr": a["crc"]["test"]["mr"], "er": a["crc"]["test"]["er"]}
       for a in load("e1i_conformal.json")["full_calibration"]]
for c in crc:
    esc = [q["gbdt"] != "TP" and q["p"][0] >= c["lam"] for q in incidents]
    miss = sum(q["truth"] == "TP" and q["gbdt"] != "TP" and not e for q, e in zip(incidents, esc))
    assert (sum(esc), miss) == (pub[f"conformal_{c['alpha']}"]["escalated"], pub[f"conformal_{c['alpha']}"]["missed_tp"]), c

curve = pd.read_csv(R / "e1i_curve.csv").query("split == 'test' and policy == 'tp_score' and threshold <= 0.5")
data = {
    "incidents": incidents, "crc": crc,
    "curve": [[float(t), float(m), float(e)] for t, m, e in curve[["threshold", "mr", "er"]].to_numpy()],
    "sample": {k: {f: v[f] for f in ["macro_f1", "mr", "er"]} for k, v in load("e1g_agent_eval.json")["test"].items()},
    "quality": {k: {f: v[f] for f in ["correctness", "evidence_completeness", "actionability", "unsupported_claims"]}
                for k, v in load("e4_report_quality.json")["conditions"].items()},
}
OUT.write_text("// Generated by experiments/build_demo_data.py; do not edit.\nconst DATA = "
               + json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + ";\n")
print(f"{OUT}: {OUT.stat().st_size / 1e3:.0f} kB, {len(incidents)} incidents, {sum(bool(q['report']) for q in incidents)} reports")
