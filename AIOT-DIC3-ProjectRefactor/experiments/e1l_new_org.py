"""E1l: generalizing to unseen organizations - org-grouped encoding and few-label adaptation (no LLM).

Org split of features.make_splits (test organizations never appear in training). The
validation organizations are halved by organization: "es" (early stopping and conformal
calibration) and "sel" (choosing between variants). Test organizations are scored only in
stage "test".

Part 1, zero-shot. Detector/title label rates of the training rows are out-of-fold
  inc  by incident (as in E1), so they include other incidents of the same organization
  grp  by organization, so training rows see what a new organization will see
  +w   organizations weighted by 1/sqrt(number of incidents)
Part 2, few-shot. A new organization labels its k most recent incidents; label rates of the
  organization, organization x detector and organization x title from those k are added as
  features. In training, each organization is cut into time blocks and every block sees only
  a random k in K of the incidents just before it, so the model learns how far to trust a
  short history (organization IDs are never features).
Every k is scored on the same later incidents: those after the first 200 of each organization
with at least 250 incidents. Also reported: a history lookup, and the zero-shot model with a
conformal threshold calibrated on the organization's own k labels.

Usage (run from AIOT-DIC3-ProjectRefactor/):
    ../.venv/bin/python experiments/e1l_new_org.py --stage val
    ../.venv/bin/python experiments/e1l_new_org.py --stage test
Writes experiments/results/e1l_val.json and e1l_test.json.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import f1_score
from sklearn.model_selection import GroupKFold

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from soc_agent.analytics.features import (TE_COLUMNS, base_features, check_split, encode,  # noqa: E402
                                          load_tables, make_splits, rate_table)
from soc_agent.analytics.triage_model import GBDT_PARAMS  # noqa: E402

R = Path("experiments/results")
K = [0, 10, 50, 100, 200]
SKIP, MIN_ORG, S_ORG, ALPHA, B = 200, 250, 5.0, 0.15, 1000
t0 = time.time()


def log(*a):
    print(f"[{time.time() - t0:5.0f}s]", *a, flush=True)


def global_rates(al, y, org, tr, others, prior, grouped):
    """Per-incident detector/title encodings (features.encode); returns also per-alert rates."""
    tr = np.asarray(tr)
    groups = org[tr].to_numpy() if grouped else tr
    parts, rates = [], []

    def one(fit_k, enc_k):
        a_fit, a_enc = al[al["kid"].isin(set(fit_k))], al[al["kid"].isin(set(enc_k))]
        enc = []
        r = pd.DataFrame(index=a_enc.index)
        for c in TE_COLUMNS:
            tab = rate_table(a_fit, c, y, prior)
            enc.append(encode(a_enc, c, tab, prior))
            v = tab.reindex(a_enc[c]).to_numpy()
            v = np.where(np.isnan(v), prior, v)
            r[[f"{c}{j}" for j in range(3)]] = v
        parts.append(pd.concat(enc, axis=1))
        rates.append(r)

    for fi, ei in GroupKFold(n_splits=5).split(tr, groups=groups):
        one(tr[fi], tr[ei])
    one(tr, others)
    return pd.concat(parts).astype("float32"), pd.concat(rates)


def org_history(al, rates, support, block, y, prior):
    """Label rates of each incident's block history. support: DataFrame(block, kid); block: Series kid -> block."""
    a = al[al["kid"].isin(block.index)]
    a = a.assign(block=a["kid"].map(block))
    h = support.assign(y=support["kid"].map(y)).merge(al[["kid", "DetectorId", "AlertTitle"]], on="kid")
    cols = {}
    det, title = (rates.loc[a.index, [f"{c}{j}" for j in range(3)]].to_numpy() for c in TE_COLUMNS)
    for name, keys, parent in [("org", ["block"], np.tile(prior, (len(a), 1))),
                               ("org_det", ["block", "DetectorId"], det), ("org_title", ["block", "AlertTitle"], title)]:
        d = h[keys + ["kid", "y"]].drop_duplicates()
        cnt = d.groupby(keys + ["y"]).size().unstack(fill_value=0).reindex(columns=range(3), fill_value=0)
        cnt = cnt.set_axis(["c0", "c1", "c2"], axis=1).reset_index()
        c = a[keys].merge(cnt, on=keys, how="left")[["c0", "c1", "c2"]].fillna(0).to_numpy()
        n = c.sum(1, keepdims=True)
        r = (c + S_ORG * parent) / (n + S_ORG)
        for j, s in enumerate(["tp", "bp", "fp"]):
            cols[f"{name}__{s}"] = r[:, j]
        cols[f"{name}__logn"] = np.log1p(n[:, 0])
    g = pd.DataFrame(cols, index=a["kid"].to_numpy()).groupby(level=0)
    return pd.concat([g.mean().add_suffix("_mean"), g.max().add_suffix("_max")], axis=1).astype("float32")


def ordered(inc, kids):
    d = inc[inc["kid"].isin(set(kids))].sort_values(["OrgId", "first_ts", "kid"])[["kid", "OrgId"]]
    return d.assign(pos=d.groupby("OrgId").cumcount())


def make_support(d, starts):
    """starts: DataFrame(block, OrgId, start, k) -> (block, kid) for the k incidents before start."""
    m = starts[starts["k"] > 0].merge(d, on="OrgId")
    m = m[(m["pos"] < m["start"]) & (m["pos"] >= m["start"] - m["k"])]
    return m[["block", "kid"]].reset_index(drop=True)


def training_blocks(d, seed):
    """Cut every organization into time blocks and draw a history size k for each."""
    edges = np.array([0, 10, 50, 100, 200] + list(range(500, int(d["pos"].max()) + 501, 500)))
    d = d.assign(b=np.searchsorted(edges, d["pos"], side="right") - 1)
    s = d[["OrgId", "b"]].drop_duplicates().reset_index(drop=True)
    s["start"] = edges[s["b"]]
    s["k"] = np.minimum(np.random.default_rng(seed).choice(K, len(s)), s["start"])
    s["block"] = np.arange(len(s))
    block = d.merge(s, on=["OrgId", "b"]).set_index("kid")["block"]
    return make_support(d, s), block


def query_blocks(d, k):
    n = d.groupby("OrgId")["pos"].max() + 1
    d = d[d["OrgId"].isin(n.index[n >= MIN_ORG])]
    s = pd.DataFrame({"OrgId": np.sort(d["OrgId"].unique())})
    s["block"], s["start"], s["k"] = s["OrgId"], SKIP, k
    q = d[d["pos"] >= SKIP]
    return make_support(d, s), q.set_index("kid")["OrgId"]


def fit(X, y, tr, es, seed, w=None):
    m = HistGradientBoostingClassifier(random_state=seed, **GBDT_PARAMS)
    return m.fit(X.loc[tr], y[tr], sample_weight=w, X_val=X.loc[es], y_val=y[es])


def crc_lambda(y, p, alpha=ALPHA):
    """Largest lambda with (misses + 1)/(n + 1) <= alpha; 0 (escalate every non-TP label) if too few TPs."""
    m = np.sort(p[(y == 0) & (p.argmax(1) != 0), 0])
    kmax = int(np.floor(alpha * ((y == 0).sum() + 1) - 1 + 1e-9))
    return 0.0 if kmax < 0 else (1.0 if len(m) <= kmax else float(m[kmax]))


def score(y, lab, esc=None):
    tp = y == 0
    esc = np.zeros(len(y), bool) if esc is None else esc
    return {"macro_f1": round(float(f1_score(y, lab, average="macro")), 4),
            "mr": round(float((tp & ~esc & (lab != 0)).sum() / tp.sum()), 4), "er": round(float(esc.mean()), 4)}


def with_crc(y, p, lam, org):
    """org_mean_acc weights every organization equally."""
    lab = p.argmax(1)
    esc = (lab != 0) & (p[:, 0] >= lam)
    a, b = score(y, lab), score(y, lab, esc)
    return {"macro_f1": a["macro_f1"], "mr_no_esc": a["mr"], "mr_crc": b["mr"], "er_crc": b["er"],
            "org_mean_acc": round(float(pd.Series(lab == y).groupby(np.asarray(org)).mean().mean()), 4)}


def f1_diff_ci(y, a, b, org):
    """95% interval of macro-F1(b) - macro-F1(a), resampling organizations."""
    def conf(lab):
        o = pd.factorize(org)[0]
        c = np.zeros((o.max() + 1, 9))
        np.add.at(c, (o, y * 3 + lab), 1)
        return c
    ca, cb = conf(a), conf(b)
    i = np.random.default_rng(0).integers(0, len(ca), (B, len(ca)))

    def f1(c):
        m = c[i].sum(1).reshape(B, 3, 3)
        d = np.diagonal(m, axis1=1, axis2=2)
        return (2 * d / np.maximum(1, m.sum(1) + m.sum(2))).mean(1)
    return np.percentile(f1(cb) - f1(ca), [2.5, 97.5]).round(4).tolist()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["val", "test"], required=True)
    args = ap.parse_args()
    inc, al = load_tables()
    lab = make_splits(inc)["org"]
    check_split(inc, "org", lab)
    y, org = inc.set_index("kid")["y"], inc.set_index("kid")["OrgId"]
    val_orgs = np.sort(org[lab.index[lab == "val"]].unique())
    es_orgs = set(np.random.default_rng(1).choice(val_orgs, len(val_orgs) // 2, replace=False))
    is_es = org[lab.index].isin(es_orgs).to_numpy()
    tr = lab.index[lab == "train"]
    es, sel = lab.index[(lab == "val") & is_es], lab.index[(lab == "val") & ~is_es]
    ev = sel if args.stage == "val" else lab.index[lab == "test"]
    use = tr.append(es).append(ev)
    inc, al = inc[inc["kid"].isin(set(use))], al[al["kid"].isin(set(use))].reset_index(drop=True)
    prior = np.bincount(y[tr], minlength=3) / len(tr)
    base = inc.set_index("kid")[base_features(inc)].astype("float32")
    wt = org[tr].map(1 / np.sqrt(org[tr].value_counts())).to_numpy()
    wt = wt / wt.mean()
    sizes = {k: [len(v), int(org[v].nunique())] for k, v in {"train": tr, "es": es, args.stage: ev}.items()}
    log("incidents/orgs", sizes)
    d_es, d_ev, d_tr = ordered(inc, es), ordered(inc, ev), ordered(inc, tr)
    q_es, q_ev = query_blocks(d_es, 0)[1].index, query_blocks(d_ev, 0)[1].index
    log("query incidents/orgs", len(q_ev), org[q_ev].nunique())
    yv, ye = y[q_ev].to_numpy(), y[q_es].to_numpy()
    G, RT = {}, {}
    for name, grouped in [("inc", False), ("grp", True)]:
        G[name], RT[name] = global_rates(al, y, org, tr, es.append(ev), prior, grouped)
        G[name] = base.join(G[name]).fillna(0)
        log("encoded", name)

    out = {"sizes": sizes, "query": [len(q_ev), int(org[q_ev].nunique())], "alpha": ALPHA, "zero_shot": {}, "few_shot": {}}
    OUT = R / f"e1l_{args.stage}.json"
    if args.stage == "val":
        seeds, zs, fs = [0], ["inc", "inc+w", "grp", "grp+w"], [False, True]
    else:
        v = json.load(open(R / "e1l_val.json"))
        best = max(v["zero_shot"], key=lambda n: v["zero_shot"][n][0]["all"]["macro_f1"])
        few = max(v["few_shot"], key=lambda n: np.mean([r["macro_f1"] for r in v["few_shot"][n][0]["k"].values()]))
        seeds, zs, fs = [0, 1, 2], list(dict.fromkeys(["inc", best])), [few == "fewshot+w"]
        out["selected_on_val"] = {"zero_shot": best, "few_shot": few}

    zp = {}
    for name in zs:
        X, w = G[name[:3]], wt if name.endswith("+w") else None
        out["zero_shot"][name] = []
        for s in seeds:
            m = fit(X, y, tr, es, s, w)
            pa = m.predict_proba(X.loc[ev])
            p, pe = m.predict_proba(X.loc[q_ev]), m.predict_proba(X.loc[q_es])
            zp[name, s] = p
            r = {"seed": s, "n_iter": int(m.n_iter_),
                 "all": with_crc(y[ev].to_numpy(), pa, crc_lambda(y[es].to_numpy(), m.predict_proba(X.loc[es])), org[ev]),
                 "query": with_crc(yv, p, crc_lambda(ye, pe), org[q_ev]), "local_crc": {}}
            allp = pd.DataFrame(pa, index=ev)
            for k in K[1:]:                                 # threshold from the organization's own k labels
                sup, blk = query_blocks(d_ev, k)
                lam = {o: crc_lambda(y[g["kid"]].to_numpy(), allp.loc[g["kid"]].to_numpy()) for o, g in sup.groupby("block")}
                r["local_crc"][k] = with_crc(yv, p, blk.loc[q_ev].map(lam).to_numpy(), org[q_ev])
            out["zero_shot"][name].append(r)
            log(name, s, r["n_iter"], "all", r["all"], "query", r["query"], "local", r["local_crc"])
            json.dump(out, open(OUT, "w"), indent=1)

    ref = max(zs, key=lambda n: out["zero_shot"][n][0]["all"]["macro_f1"]) if args.stage == "val" else best
    Hq = {}
    for k in K:
        Hq[k] = []
        for d, q in [(d_ev, q_ev), (d_es, q_es)]:
            sup, blk = query_blocks(d, k)
            Hq[k].append(G["grp"].loc[q].join(org_history(al, RT["grp"], sup, blk, y, prior)))
        X = Hq[k][0]                                       # lookup: smoothed organization x detector rate
        look = X[["org_det__tp_mean", "org_det__bp_mean", "org_det__fp_mean"]].to_numpy().argmax(1)
        out.setdefault("lookup", {})[k] = {**score(yv, look), "org_mean_acc": round(float(
            pd.Series(look == yv).groupby(org[q_ev].to_numpy()).mean().mean()), 4)}
    log("lookup", out["lookup"])
    for weighted in fs:
        name = "fewshot+w" if weighted else "fewshot"
        out["few_shot"][name] = []
        for s in seeds:
            parts = []
            for d, q in [(d_tr, tr), (d_es, es)]:
                sup, blk = training_blocks(d, s)
                parts.append(G["grp"].loc[q].join(org_history(al, RT["grp"], sup, blk, y, prior)))
            X = pd.concat(parts)
            m = fit(X, y, tr, es, s, wt if weighted else None)
            r = {"seed": s, "n_iter": int(m.n_iter_), "k": {}}
            for k in K:
                p, pe = m.predict_proba(Hq[k][0][X.columns]), m.predict_proba(Hq[k][1][X.columns])
                r["k"][k] = {**with_crc(yv, p, crc_lambda(ye, pe), org[q_ev]),
                             "f1_minus_zero_shot_ci95": f1_diff_ci(yv, zp[ref, s].argmax(1), p.argmax(1), org[q_ev].to_numpy())}
                log(name, s, m.n_iter_, "k", k, r["k"][k])
            out["few_shot"][name].append(r)
            json.dump(out, open(OUT, "w"), indent=1)


if __name__ == "__main__":
    main()
