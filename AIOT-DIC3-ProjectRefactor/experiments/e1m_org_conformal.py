"""E1m: can a new organization keep a target miss rate? Conformal calibration by organization (no LLM).

E1l showed that a threshold calibrated on pooled incidents of other organizations does not
transfer: incidents of one organization are not exchangeable with those of another. Here the
exchangeable unit is the organization. For calibration organizations j = 1..m with TP incidents,
R_j(lambda) is organization j's own miss rate, and
    lambda = max{lambda : (sum_j R_j(lambda) + 1) / (m + 1) <= alpha},
which bounds the EXPECTED miss rate of a new exchangeable organization by alpha
(conformal risk control with loss R_j). Not a bound for every single organization.

Data: the org split of e1l. 25% of the training organizations plus the "sel" half of the
validation organizations are held out for calibration; "es" is used for early stopping; the
few-label model of e1l is refitted on the rest. Calibration and test organizations follow the
same protocol (k labels, later incidents only). Nothing is tuned on the test organizations.
"by_org_resplit" repeats the calibration on 1,000 random divisions of the held-out
organizations, to separate a failure of the method from the noise of one division.

Usage (run from AIOT-DIC3-ProjectRefactor/), one process per seed:
    ../.venv/bin/python experiments/e1m_org_conformal.py --seed 0
Writes experiments/results/e1m_seed<seed>.json.
"""
import argparse
import json

import numpy as np
import pandas as pd

from e1l_new_org import (K, R, base_features, check_split, crc_lambda, fit, global_rates, load_tables, log,
                         make_splits, ordered, org_history, query_blocks, training_blocks)

ALPHAS = [0.05, 0.10, 0.15, 0.20]
GRID = np.unique(np.r_[0.0, np.geomspace(1e-4, 1.0, 2000)])


def org_miss(y, p, org):
    """Matrix (organizations with TPs) x GRID of each organization's miss rate."""
    tp = y == 0
    out = []
    for _, i in pd.Series(np.flatnonzero(tp)).groupby(org[tp]):
        q = p[i.to_numpy()]
        m = np.sort(q[q.argmax(1) != 0, 0])            # missed when p_tp < lambda
        out.append(np.searchsorted(m, GRID, side="left") / len(q))
    return np.array(out)


def org_lambda(miss, alpha):
    ok = (miss.sum(0) + 1) / (len(miss) + 1) <= alpha
    return float(GRID[np.flatnonzero(ok).max()]) if ok.any() else 0.0


def org_escalated(y, p, org):
    """Matrix (organizations with TPs) x GRID of each organization's escalation rate."""
    keep = set(org[y == 0])
    out = []
    for o, i in pd.Series(np.arange(len(y))).groupby(org):
        if o in keep:
            q = p[i.to_numpy()]
            m = np.sort(q[q.argmax(1) != 0, 0])
            out.append((len(m) - np.searchsorted(m, GRID, side="left")) / len(q))
    return np.array(out)


def resplit(miss, esc, n_cal, alpha, runs=1000):
    """Average result over random calibration/test divisions of all held-out organizations."""
    rng, mr, er = np.random.default_rng(0), [], []
    for _ in range(runs):
        i = rng.permutation(len(miss))
        c, t = i[:n_cal], i[n_cal:]
        ok = np.flatnonzero((miss[c].sum(0) + 1) / (n_cal + 1) <= alpha)
        g = ok.max() if len(ok) else 0
        mr.append(miss[t, g].mean())
        er.append(esc[t, g].mean())
    return {"mean_org_mr": round(float(np.mean(mr)), 4), "p5_p95_org_mr": np.percentile(mr, [5, 95]).round(4).tolist(),
            "mean_org_er": round(float(np.mean(er)), 4)}


def evaluate(y, p, org, lam):
    lab = p.argmax(1)
    esc = (lab != 0) & (p[:, 0] >= lam)
    tp, miss = y == 0, (y == 0) & ~esc & (lab != 0)
    per = pd.Series(miss[tp]).groupby(org[tp]).mean()
    return {"lam": round(lam, 5), "org_mean_mr": round(float(per.mean()), 4), "pooled_mr": round(float(miss.sum() / tp.sum()), 4),
            "er": round(float(esc.mean()), 4), "org_mean_er": round(float(pd.Series(esc).groupby(org).mean().mean()), 4),
            "auto_accuracy": round(float((lab[~esc] == y[~esc]).mean()), 4)}, per


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    seed = ap.parse_args().seed
    inc, al = load_tables()
    al = al.reset_index(drop=True)
    lab = make_splits(inc)["org"]
    check_split(inc, "org", lab)
    y, org = inc.set_index("kid")["y"], inc.set_index("kid")["OrgId"]
    val_orgs = np.sort(org[lab.index[lab == "val"]].unique())
    es_orgs = set(np.random.default_rng(1).choice(val_orgs, len(val_orgs) // 2, replace=False))
    tr_orgs = np.sort(org[lab.index[lab == "train"]].unique())
    cal_orgs = set(np.random.default_rng(2).choice(tr_orgs, len(tr_orgs) // 4, replace=False)) | (set(val_orgs) - es_orgs)
    o = org[lab.index]
    es, cal = lab.index[o.isin(es_orgs)], lab.index[o.isin(cal_orgs)]
    te = lab.index[lab == "test"]
    tr = lab.index[(lab == "train").to_numpy() & ~o.isin(cal_orgs).to_numpy()]
    prior = np.bincount(y[tr], minlength=3) / len(tr)
    enc, rates = global_rates(al, y, org, tr, es.append(cal).append(te), prior, True)
    G = inc.set_index("kid")[base_features(inc)].astype("float32").join(enc).fillna(0)
    log("encoded", {"train": len(tr), "es": len(es), "cal": len(cal), "test": len(te)})
    parts = []
    for q in (tr, es):
        sup, blk = training_blocks(ordered(inc, q), seed)
        parts.append(G.loc[q].join(org_history(al, rates, sup, blk, y, prior)))
    X = pd.concat(parts)
    m = fit(X, y, tr, es, seed)
    log("fitted", m.n_iter_)
    out = {"seed": seed, "n_iter": int(m.n_iter_), "k": {}}
    d = {"cal": ordered(inc, cal), "test": ordered(inc, te)}
    for k in K:
        P = {}
        for s in d:
            sup, blk = query_blocks(d[s], k)
            q = blk.index
            P[s] = (y[q].to_numpy(), m.predict_proba(G.loc[q].join(org_history(al, rates, sup, blk, y, prior))[X.columns]),
                    org[q].to_numpy())
        miss = org_miss(*P["cal"])
        all_miss = np.vstack([miss, org_miss(*P["test"])])
        all_esc = np.vstack([org_escalated(*P["cal"]), org_escalated(*P["test"])])
        res = {"cal_orgs_with_tp": len(miss), "test_orgs_with_tp": int(pd.Series(P["test"][2][P["test"][0] == 0]).nunique()),
               "no_escalation": evaluate(*P["test"], 1.1)[0]}
        for a in ALPHAS:
            r = {}
            for name, lam in [("pooled", crc_lambda(P["cal"][0], P["cal"][1], a)), ("by_org", org_lambda(miss, a))]:
                r[name], per = evaluate(*P["test"], lam)
                b = np.random.default_rng(0).choice(per.to_numpy(), (2000, len(per))).mean(1)
                r[name]["org_mean_mr_ci95"] = np.percentile(b, [2.5, 97.5]).round(4).tolist()
                r[name]["share_orgs_over_alpha"] = round(float((per > a).mean()), 4)
            r["by_org_resplit"] = resplit(all_miss, all_esc, len(miss), a)
            res[a] = r
        out["k"][k] = res
        log("k", k, json.dumps({a: res[a] for a in (0.1, 0.15)}))
    json.dump(out, open(R / f"e1m_seed{seed}.json", "w"), indent=1)


if __name__ == "__main__":
    main()
