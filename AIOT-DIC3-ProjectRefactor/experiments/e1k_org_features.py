"""E1k: can organization-level history improve the GBDT triage classifier? (no LLM)

New target encodings, all from TRAINING incidents only (5-fold out-of-fold for
training rows, as in features.py), smoothed toward a broader rate:
  org      label rates of the organization (-> prior), of organization x detector
           (-> detector rate) and organization x alert title (-> title rate),
           plus log counts of the history behind each rate
  combo    label rates of detector x alert title (-> title rate)
Organization IDs themselves are never features.

Stage "val" fits every variant (seed 0) on the incident split and scores the
VALIDATION set only. Stage "test" takes the variant with the fewest features among
those within 0.001 of the best validation macro-F1, and scores it on the test set of
one split (3 seeds), next to the baseline retrained in the same run. The splits are
independent, so they can run at the same time (limit OMP_NUM_THREADS).

Usage (run from AIOT-DIC3-ProjectRefactor/):
    ../.venv/bin/python experiments/e1k_org_features.py --stage val
    ../.venv/bin/python experiments/e1k_org_features.py --stage test --split incident|time|org
Writes experiments/results/e1k_val.json and e1k_test_<split>.json.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, recall_score
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from soc_agent.analytics.features import SMOOTH, build_matrix, check_split, load_tables, make_splits  # noqa: E402
from soc_agent.analytics.triage_model import GBDT_PARAMS, TriageModel  # noqa: E402

R = Path("experiments/results")
# name -> (key columns, parent whose rate it is smoothed toward)
ENC = {"org": (["OrgId"], None), "det": (["DetectorId"], None), "title": (["AlertTitle"], None),
       "org_det": (["OrgId", "DetectorId"], "det"), "org_title": (["OrgId", "AlertTitle"], "title"),
       "det_title": (["DetectorId", "AlertTitle"], "title")}
ORG, COMBO = ["org", "org_det", "org_title"], ["det_title"]
VARIANTS = {"base": ([], {}), "base_long": ([], {"max_iter": 2000}),
            "combo": (COMBO, {}), "org": (ORG, {}), "org+combo": (ORG + COMBO, {}),
            "org+combo_long": (ORG + COMBO, {"max_iter": 2000})}
CONF_ALPHA = 0.15
t0 = time.time()


def log(*a):
    print(f"[{time.time() - t0:6.0f}s]", *a, flush=True)


def encode_alerts(a_fit, a_enc, y_by_kid, prior):
    """Per-incident mean/max of smoothed label rates and mean log history size."""
    rate, cols = {None: np.tile(prior, (len(a_enc), 1))}, {}
    for name in ["org", "det", "title", "org_det", "org_title", "det_title"]:
        keys, parent = ENC[name]
        d = a_fit[keys + ["kid"]].drop_duplicates()
        d = pd.concat([d[keys], pd.get_dummies(d["kid"].map(y_by_kid)).reindex(columns=range(3), fill_value=0)
                       .astype(float).set_axis(["c0", "c1", "c2"], axis=1)], axis=1)
        cnt = d.groupby(keys, as_index=False)[["c0", "c1", "c2"]].sum()
        c = a_enc[keys].merge(cnt, on=keys, how="left")[["c0", "c1", "c2"]].fillna(0).to_numpy()
        n = c.sum(1, keepdims=True)
        rate[name] = (c + SMOOTH * rate[parent]) / (n + SMOOTH)
        for j, k in enumerate(["tp", "bp", "fp"]):
            cols[f"{name}__{k}"] = rate[name][:, j]
        cols[f"{name}__logn"] = np.log1p(n[:, 0])
    g = pd.DataFrame(cols, index=a_enc["kid"].to_numpy()).groupby(level=0)
    return pd.concat([g.mean().add_suffix("_mean"), g.max().add_suffix("_max")], axis=1).astype("float32")


def extra_features(inc, alerts, lab):
    y_by_kid = inc.set_index("kid")["y"]
    tr = lab.index[lab == "train"]
    prior = np.bincount(y_by_kid[tr], minlength=3) / len(tr)
    is_tr = alerts["kid"].isin(set(tr))
    a_tr, a_other = alerts[is_tr], alerts[~is_tr]
    kids = np.array(sorted(set(a_tr["kid"])))
    parts = []
    for fi, ei in GroupKFold(n_splits=5).split(kids, groups=kids):
        parts.append(encode_alerts(a_tr[a_tr["kid"].isin(set(kids[fi]))], a_tr[a_tr["kid"].isin(set(kids[ei]))],
                                   y_by_kid, prior))
    parts.append(encode_alerts(a_tr, a_other, y_by_kid, prior))
    return pd.concat(parts)


def pick(E, names):
    return E[[c for c in E.columns if c.split("__")[0] in names]]


def scores(y, p):
    lab = p.argmax(1)
    tp = y == 0
    out = {"macro_f1": f1_score(y, lab, average="macro"), "accuracy": (lab == y).mean(),
           "mr": 1 - recall_score(y, lab, labels=[0], average="macro"),
           "tp_precision": float((tp & (lab == 0)).sum() / max(1, (lab == 0).sum()))}
    conf = p.max(1)                                   # MR at a fixed escalation budget (tie-free ranking)
    ptp = np.where(lab != 0, p[:, 0], -1.0)
    for er in (0.05, 0.095, 0.12):
        k = int(er * len(y))
        for name, order in (("conf", np.argsort(conf, kind="stable")), ("ptp", np.argsort(-ptp, kind="stable"))):
            esc = np.zeros(len(y), bool)
            esc[order[:k]] = True
            out[f"mr_{name}_er{er}"] = (tp & ~esc & (lab != 0)).sum() / tp.sum()
    return {k: round(float(v), 4) for k, v in out.items()}


def crc(y_val, p_val, y, p, alpha=CONF_ALPHA):
    """Conformal threshold calibrated on validation TPs (as e1i), applied to test."""
    m = p_val[(y_val == 0) & (p_val.argmax(1) != 0), 0]
    n = int((y_val == 0).sum())
    kmax = int(np.floor(alpha * (n + 1) - 1))
    lam = 1.0 if len(m) <= kmax else float(np.sort(m)[kmax])
    lab = p.argmax(1)
    esc = (lab != 0) & (p[:, 0] >= lam)
    tp = y == 0
    return {"alpha": alpha, "lam": round(lam, 5), "mr": round(float((tp & ~esc & (lab != 0)).sum() / tp.sum()), 4),
            "er": round(float(esc.mean()), 4), "auto_accuracy": round(float((lab[~esc] == y[~esc]).mean()), 4)}


def fit(X, y, idx, seed, extra):
    m = TriageModel(seed=seed, params={**GBDT_PARAMS, **extra})
    return m.fit(X.loc[idx["train"]], y[idx["train"]], X_val=X.loc[idx["val"]], y_val=y[idx["val"]])


ap = argparse.ArgumentParser()
ap.add_argument("--stage", choices=["val", "test"], required=True)
ap.add_argument("--split", choices=["incident", "time", "org"], default="incident")
args = ap.parse_args()
inc, alerts = load_tables()
splits = make_splits(inc)

if args.stage == "val":
    lab = splits["incident"]
    check_split(inc, "incident", lab)
    X, y, idx, _, _ = build_matrix(inc, alerts, lab)
    keep = set(idx["train"]) | set(idx["val"])          # the test incidents are not even encoded here
    E = extra_features(inc[inc["kid"].isin(keep)], alerts[alerts["kid"].isin(keep)], lab[lab != "test"])
    log("features", E.shape)
    out, yv = {}, y[idx["val"]].to_numpy()
    for name, (enc, extra) in VARIANTS.items():
        Xv = X.loc[idx["train"].append(idx["val"])]
        Xv = Xv.join(pick(E, enc)) if enc else Xv
        m = fit(Xv, y, idx, 0, extra)
        out[name] = {"n_features": Xv.shape[1], "n_iter": int(m.clf.n_iter_),
                     **scores(yv, m.predict_proba(Xv.loc[idx["val"]]))}
        log(name, out[name])
        json.dump(out, open(R / "e1k_val.json", "w"), indent=1)
else:
    val = json.load(open(R / "e1k_val.json"))
    top = max(v["macro_f1"] for v in val.values())
    best = min((k for k in val if val[k]["macro_f1"] >= top - 0.001),
               key=lambda k: (val[k]["n_features"], val[k]["n_iter"]))
    out = {"selected_on_val": best, "splits": {}}
    for s, lab in [(args.split, splits[args.split])]:
        check_split(inc, s, lab)
        X, y, idx, _, _ = build_matrix(inc, alerts, lab)
        E = extra_features(inc, alerts, lab)
        yt, yv = y[idx["test"]].to_numpy(), y[idx["val"]].to_numpy()
        out["splits"][s] = {}
        for name in ["base", best]:
            enc, extra = VARIANTS[name]
            Xs = X.join(pick(E, enc)) if enc else X
            runs = []
            for seed in (0, 1, 2):
                m = fit(Xs, y, idx, seed, extra)
                pv, pt = m.predict_proba(Xs.loc[idx["val"]]), m.predict_proba(Xs.loc[idx["test"]])
                runs.append({"seed": seed, "n_iter": int(m.clf.n_iter_), **scores(yt, pt), "crc": crc(yv, pv, yt, pt)})
                log(s, name, runs[-1])
            out["splits"][s][name] = runs
            json.dump(out, open(R / f"e1k_test_{s}.json", "w"), indent=1)
