"""E1i: conformal risk control for escalation (miss rate with a finite-sample guarantee).

Incident split, GBDT seed 0 (same model and splits as e1d/e1e). Escalation by
confidence (e1e) picks tau on validation by looking at the curve, so nothing
guarantees the test miss rate. Here the threshold is set by conformal risk
control (CRC; Angelopoulos et al., ICLR 2024) so that the expected miss rate
on new incidents is at most alpha.

Policy (TP-score escalation):
    the GBDT label is argmax p; an incident whose label is not TP is escalated
    when p_tp >= lam. A TP incident is missed when its label is not TP and it is
    not escalated, i.e. argmax p != TP and p_tp < lam.
Loss on a TP incident: L_i(lam) = 1[missed]; it is non-decreasing in lam and
bounded by B = 1. With n calibration TP incidents, CRC takes
    lam_hat = max{lam : (n * R_n(lam) + B) / (n + 1) <= alpha},
where R_n is the miss rate on the calibration TPs. If calibration and test TP
incidents are exchangeable, E[test miss rate] <= alpha (class-conditional, so
the guarantee is on MR exactly as e1e defines it). "Empirical" uses
R_n(lam) <= alpha with no correction (what tuning on a validation curve does).

Experiments
  1. full validation as calibration, alpha in ALPHAS: lam_hat, test MR and ER,
     compared with confidence escalation tuned on validation to the same MR.
  2. small calibration sets (n TP incidents drawn from validation, REPEATS
     times): mean test MR, the share of draws with test MR > alpha, mean ER,
     for CRC and for the empirical threshold. This is the setting of a new
     environment with few analyst labels.
  3. curves of both policies on test (for plotting with e1e_curve.csv).

Usage (run from AIOT-DIC3-ProjectRefactor/, after e1d):
    ../.venv/bin/python experiments/e1i_conformal.py
Writes experiments/results/e1i_conformal.json and e1i_curve.csv.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from soc_agent.analytics.features import build_matrix, load_tables, make_splits  # noqa: E402
from soc_agent.analytics.triage_model import TriageModel  # noqa: E402

ALPHAS = [0.05, 0.10, 0.15, 0.20, 0.25]
CAL_SIZES = [50, 100, 300, 1000, 3000]
REPEATS = 1000
SEED = 7
t0 = time.time()

inc, alerts = load_tables()
lab = make_splits(inc)["incident"]
X, y, idx, _, _ = build_matrix(inc, alerts, lab)
model = TriageModel.load("data/processed/models/e1_gbdt_incident_seed0.pkl")
P = {s: model.predict_proba(X.loc[idx[s]]) for s in ["val", "test"]}
Y = {s: y[idx[s]].to_numpy() for s in ["val", "test"]}
print(f"[{time.time() - t0:5.0f}s] probabilities for val {len(Y['val'])}, test {len(Y['test'])}", flush=True)


def tp_score_policy(p, lam):
    """Escalate incidents labelled non-TP whose p_tp >= lam."""
    return (p.argmax(axis=1) != 0) & (p[:, 0] >= lam)


def conf_policy(p, tau):
    """e1e confidence escalation: escalate when max p < tau."""
    return p.max(axis=1) < tau


def metrics(p, yy, esc):
    tp = yy == 0
    auto = ~esc
    mr = float((tp & auto & (p.argmax(axis=1) != 0)).sum() / tp.sum())
    acc = float((p.argmax(axis=1)[auto] == yy[auto]).mean()) if auto.any() else None
    return {"mr": mr, "er": float(esc.mean()), "auto_accuracy": acc}


def r4(m):
    return {k: (round(v, 4) if v is not None else None) for k, v in m.items()}


def missed_scores(p, yy):
    """p_tp of calibration TP incidents that GBDT labels non-TP (missed unless p_tp >= lam).
    TP incidents labelled TP are never missed and enter only through n."""
    tp = yy == 0
    return np.sort(p[tp & (p.argmax(axis=1) != 0), 0]), int(tp.sum())


def threshold(scores, n, alpha, crc=True):
    """Largest lam whose (corrected) calibration miss rate is <= alpha.

    R_n(lam) = #{scores < lam} / n. Candidate thresholds are the scores themselves
    (lam = s_k gives k misses) plus 1 + eps (everything labelled non-TP is missed
    unless p_tp >= 1, i.e. no escalation)."""
    m = len(scores)
    k = np.arange(m + 1)                       # number of missed calibration TPs
    risk = (k + 1) / (n + 1) if crc else k / n  # B = 1
    ok = np.nonzero(risk <= alpha)[0]
    if len(ok) == 0:
        return 0.0                              # escalate every non-TP label
    k_max = ok.max()
    return float(scores[k_max]) if k_max < m else 1.0 + 1e-9


out = {"alphas": ALPHAS, "policy": "escalate non-TP labels with p_tp >= lam",
       "method": "conformal risk control, class-conditional on TP, B = 1",
       "full_calibration": [], "small_calibration": [], "seconds": None}

# --- 1. full validation as calibration ---
s_val, n_val = missed_scores(P["val"], Y["val"])
conf_val = pd.DataFrame([{"tau": t, **metrics(P["val"], Y["val"], conf_policy(P["val"], t))}
                         for t in np.round(np.arange(0.34, 1.0001, 0.005), 3)])
for a in ALPHAS:
    row = {"alpha": a, "n_cal_tp": n_val}
    for name, crc in [("crc", True), ("empirical", False)]:
        lam = threshold(s_val, n_val, a, crc)
        row[name] = {"lam": round(lam, 5),
                     "val": r4(metrics(P["val"], Y["val"], tp_score_policy(P["val"], lam))),
                     "test": r4(metrics(P["test"], Y["test"], tp_score_policy(P["test"], lam)))}
    # confidence escalation tuned on validation to the same target: smallest tau with val MR <= alpha
    ok = conf_val[conf_val.mr <= a]
    if len(ok):
        tau = float(ok.tau.min())
        row["conf_tuned"] = {"tau": tau, "test": {k: round(v, 4) for k, v in
                                                   metrics(P["test"], Y["test"], conf_policy(P["test"], tau)).items()}}
    out["full_calibration"].append(row)
print(f"[{time.time() - t0:5.0f}s] full calibration done", flush=True)

# --- 2. small calibration sets drawn from validation ---
rng = np.random.default_rng(SEED)
val_tp = np.nonzero(Y["val"] == 0)[0]
pt, yt = P["test"], Y["test"]
test_missable = np.sort(pt[(yt == 0) & (pt.argmax(axis=1) != 0), 0])     # for fast test MR
n_test_tp = int((yt == 0).sum())
nontp_label_ptp = np.sort(pt[pt.argmax(axis=1) != 0, 0])                 # for fast test ER
n_test = len(yt)
for n in CAL_SIZES:
    for a in ALPHAS:
        res = {"crc": [], "empirical": []}
        for _ in range(REPEATS):
            pick = rng.choice(val_tp, size=n, replace=False)
            pc = P["val"][pick]
            sc = np.sort(pc[pc.argmax(axis=1) != 0, 0])
            for name, crc in [("crc", True), ("empirical", False)]:
                lam = threshold(sc, n, a, crc)
                mr = np.searchsorted(test_missable, lam, side="left") / n_test_tp
                er = (len(nontp_label_ptp) - np.searchsorted(nontp_label_ptp, lam, side="left")) / n_test
                res[name].append((mr, er))
        row = {"n_cal_tp": n, "alpha": a}
        for name, v in res.items():
            v = np.array(v)
            row[name] = {"mean_test_mr": round(float(v[:, 0].mean()), 4),
                         "p_test_mr_gt_alpha": round(float((v[:, 0] > a).mean()), 4),
                         "q90_test_mr": round(float(np.quantile(v[:, 0], 0.9)), 4),
                         "mean_test_er": round(float(v[:, 1].mean()), 4)}
        out["small_calibration"].append(row)
print(f"[{time.time() - t0:5.0f}s] small calibration done", flush=True)

# --- 3. curves on test ---
curve = []
for lam in np.round(np.arange(0.0, 0.501, 0.01), 3):
    for split in ["val", "test"]:
        curve.append({"split": split, "policy": "tp_score", "threshold": float(lam),
                      **r4(metrics(P[split], Y[split], tp_score_policy(P[split], lam)))})
for tau in np.round(np.arange(0.34, 1.0001, 0.02), 3):
    for split in ["val", "test"]:
        curve.append({"split": split, "policy": "conf", "threshold": float(tau),
                      **r4(metrics(P[split], Y[split], conf_policy(P[split], tau)))})
pd.DataFrame(curve).to_csv("experiments/results/e1i_curve.csv", index=False)

out["seconds"] = round(time.time() - t0)
json.dump(out, open("experiments/results/e1i_conformal.json", "w"), indent=1)
print(json.dumps(out["full_calibration"], indent=1))
print(pd.json_normalize(out["small_calibration"]).to_string(index=False))
