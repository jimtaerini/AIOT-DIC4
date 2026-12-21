"""E1j: does LLM-conflict escalation beat LLM-free escalation on the same 150 incidents?

No LLM calls. Compares, on the E1f test sample:
  agent_conflict   the selected E1g agent (w_ml = 0.9, tau = 0, no rules): escalate on ML/LLM conflict
  conformal        GBDT label; escalate non-TP labels with p_tp >= lambda, lambda from
                   e1i_conformal.json (calibrated on the full validation split, never on this sample)
  ptp_same_er      as conformal, but escalating exactly as many incidents as the agent (post hoc)

Usage (run from AIOT-DIC3-ProjectRefactor/):
    ../.venv/bin/python experiments/e1j_llm_vs_conformal.py
Writes experiments/results/e1j_llm_vs_conformal.json.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

R = Path("experiments/results")
MODEL, W_ML, B = "gemini-3.8-flash", 0.9, 2000
CONF = {"low": 0.5, "medium": 0.7, "high": 0.9}
L = np.array(["TP", "BP", "FP"])

s = pd.read_csv(R / "e1f_sample_test.csv")
cache = [json.loads(x) for x in (R / "e1f_llm_cache.jsonl").read_text().splitlines()]
llm = {c["incident"]: c for c in cache if c["model"] == MODEL and c["mode"] == "agent"}
p = s[["p_tp", "p_bp", "p_fp"]].to_numpy()
llm_label = s["incident"].map(lambda i: llm[i]["label"]).to_numpy()
c = s["incident"].map(lambda i: CONF[llm[i]["confidence"]]).to_numpy()
q = np.where(llm_label[:, None] == L, c[:, None], (1 - c[:, None]) / 2)
fused = L[(W_ML * p + (1 - W_ML) * q).argmax(1)]
gbdt, tp = s["gbdt"].to_numpy(), (s["y"] == "TP").to_numpy()


def score(label, esc):
    miss = tp & ~esc & (label != "TP")
    return miss, {"mr": round(float(miss.sum() / tp.sum()), 4), "er": round(float(esc.mean()), 4),
                  "missed_tp": int(miss.sum()), "escalated": int(esc.sum())}


agent_esc = llm_label != gbdt
runs = {"agent_conflict": (fused, agent_esc)}
for a in json.load(open(R / "e1i_conformal.json"))["full_calibration"]:
    runs[f"conformal_{a['alpha']}"] = (gbdt, (gbdt != "TP") & (s["p_tp"].to_numpy() >= a["crc"]["lam"]))
rank = np.argsort(-np.where(gbdt != "TP", s["p_tp"], -1), kind="stable")[:agent_esc.sum()]
same = np.zeros(len(s), bool)
same[rank] = True
runs["ptp_same_er"] = (gbdt, same)

out = {"n": len(s), "n_tp": int(tp.sum()), "methods": {}, "paired_diff_vs_agent": {}}
miss = {}
for k, (lab, esc) in runs.items():
    miss[k], out["methods"][k] = score(lab, esc)
rng = np.random.default_rng(0)
idx = rng.integers(0, len(s), (B, len(s)))
for k, (_, esc) in runs.items():
    if k == "agent_conflict":
        continue
    dm = [(miss[k][i].sum() - miss["agent_conflict"][i].sum()) / max(1, tp[i].sum()) for i in idx]
    de = [esc[i].mean() - agent_esc[i].mean() for i in idx]
    out["paired_diff_vs_agent"][k] = {"mr_ci95": np.percentile(dm, [2.5, 97.5]).round(4).tolist(),
                                      "er_ci95": np.percentile(de, [2.5, 97.5]).round(4).tolist()}
json.dump(out, open(R / "e1j_llm_vs_conformal.json", "w"), indent=1)
print(json.dumps(out, indent=1))
