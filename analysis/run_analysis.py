"""Analysis step, reads GOLD from snowflake and writes results to the ML schema.

1. ANCOVA effect per country and household type
2. causal forest (EconML) per household -> do the high gainers fall in my types?
3. train on kenya, predict uganda -> does it carry over to another country?
4. budget simulation: who to give cash to with a fixed budget (average of 300 random splits)

    python analysis/run_analysis.py
"""
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import KFold

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ingestion"))
import load_raw  # noqa: E402

warnings.filterwarnings("ignore")
SEED = 42
N_SPLITS = 300               # budget simulation: random splits to average over
CATE_REPEATS = 20            # causal forest: times the 5 folds are redrawn
BUDGET_SHARE = 0.30          # budget covers 30% of eligible households
POVERTY_LINE = 65.40         # $2.15/day x 30.4, see seeds/poverty_lines.csv

COMMON = ["rel_consumption", "rel_hh_size", "has_children"]
EXTRA = {
    "KEN": ["children_bl", "married_bl", "respondent_age_bl", "respondent_education_years_bl"],
    "UGA": ["female_head_bl", "head_education_level_bl"],
}


def load(conn):
    sql = """
    select o.household_id, o.country, o.treated, o.household_type, o.hh_size_bl,
           o.consumption_pc_bl_w, o.consumption_pc_el_w, o.median_consumption_pc_bl,
           o.median_hh_size_bl, o.transfer_ppp,
           k.children_bl, k.married_bl, k.respondent_age_bl, k.respondent_education_years_bl,
           coalesce(k.has_children_bl, u.has_children_bl) as has_children,
           u.female_head_bl, u.head_education_level_bl
    from GOLD.GLD_HOUSEHOLD_OUTCOMES o
    left join SILVER.SLV_KENYA_HOUSEHOLDS k on o.country = 'KEN' and k.household_id = o.household_id
    left join SILVER.SLV_UGANDA_HOUSEHOLDS u on o.country = 'UGA' and u.household_id = o.household_id
    where o.in_analysis and o.household_type is not null and o.consumption_pc_el_w is not null
    """
    df = pd.read_sql(sql, conn)
    df.columns = [c.lower() for c in df.columns]
    df["rel_consumption"] = df.consumption_pc_bl_w / df.median_consumption_pc_bl
    df["rel_hh_size"] = df.hh_size_bl / df.median_hh_size_bl
    for c in ["has_children", "married_bl", "female_head_bl"]:
        df[c] = df[c].astype(float)
    # snowflake gives no fixed row order and the random splits depend on it
    return df.sort_values(["country", "household_id"]).reset_index(drop=True)


def ancova(d):
    """effect of treatment on endline consumption, controlling for baseline (robust SE)"""
    X = sm.add_constant(d[["treated", "consumption_pc_bl_w"]].astype(float))
    m = sm.OLS(d.consumption_pc_el_w.astype(float), X).fit(cov_type="HC1")
    b, se = m.params["treated"], m.bse["treated"]
    ctrl = d.loc[d.treated == 0, "consumption_pc_el_w"].mean()
    t = d[d.treated == 1]
    per100 = 100 * b * t.hh_size_bl.mean() / t.transfer_ppp.mean()
    gap = lambda x: np.maximum(0, (POVERTY_LINE - x) / POVERTY_LINE).mean()
    return dict(n=len(d), n_treatment=int(d.treated.sum()), effect_pc=b, se=se,
                ci_low=b - 1.96 * se, ci_high=b + 1.96 * se, p_value=m.pvalues["treated"],
                control_mean=ctrl, effect_pct=b / ctrl, monthly_gain_per_100=per100,
                poverty_gap_reduction=gap(d.loc[d.treated == 0, "consumption_pc_el_w"])
                - gap(d.loc[d.treated == 1, "consumption_pc_el_w"]))


def effects_by_type(df):
    rows = []
    for country, g in df.groupby("country"):
        rows.append(dict(country=country, household_type="ALL", **ancova(g)))
        for t, gt in g.groupby("household_type"):
            rows.append(dict(country=country, household_type=t, **ancova(gt)))
    return pd.DataFrame(rows)


def forest(seed=SEED):
    from econml.dml import CausalForestDML
    return CausalForestDML(
        model_y=RandomForestRegressor(n_estimators=200, min_samples_leaf=10, random_state=seed),
        model_t=DummyClassifier(strategy="prior"),   # randomised: treatment can't be predicted
        discrete_treatment=True, n_estimators=400, min_samples_leaf=20,
        max_depth=6, random_state=seed)


def crossfit_cate(g, features, folds=5, seed=SEED):
    """predict each household's gain with a model that never saw that household"""
    cate = np.zeros(len(g))
    X, y, T = g[features].fillna(g[features].median()).values, g.consumption_pc_el_w.values, g.treated.values
    W = g[["consumption_pc_bl_w"]].values
    for tr, te in KFold(folds, shuffle=True, random_state=seed).split(X):
        est = forest(seed).fit(y[tr], T[tr], X=X[tr], W=W[tr])
        cate[te] = est.effect(X[te])
    return cate


def household_cate(df):
    """predicted gain per household, averaged over CATE_REPEATS fold splits.
    also returns every single repeat, the budget simulation needs them"""
    out, repeats = [], {}
    for country, g in df.groupby("country"):
        g = g.copy()
        feats = COMMON + EXTRA[country]
        runs = np.column_stack([crossfit_cate(g, feats, seed=SEED + i) for i in range(CATE_REPEATS)])
        repeats[country] = pd.DataFrame(runs, index=g.household_id)
        g["cate_pc"] = runs.mean(axis=1)
        g["cate_rank_pct"] = g.cate_pc.rank(pct=True)
        out.append(g[["household_id", "country", "household_type", "treated", "cate_pc", "cate_rank_pct"]])
    return pd.concat(out), repeats


def type_check(cate):
    """E check: are the model's top 25% gainers concentrated in some types?"""
    rows = []
    for country, g in cate.groupby("country"):
        top = g[g.cate_rank_pct > 0.75]
        for t, gt in g.groupby("household_type"):
            share_all, share_top = len(gt) / len(g), (top.household_type == t).mean()
            rows.append(dict(country=country, household_type=t, mean_cate_pc=gt.cate_pc.mean(),
                             share_of_households=share_all, share_of_top25=share_top,
                             lift=share_top / share_all))
    return pd.DataFrame(rows)


def transfer_check(df):
    """train on kenya (common relative features only), rank uganda, check real gains by predicted group"""
    ken, uga = df[df.country == "KEN"], df[df.country == "UGA"].copy()
    preds = [forest(SEED + i).fit(ken.consumption_pc_el_w.values, ken.treated.values, X=ken[COMMON].values,
                                  W=ken[["consumption_pc_bl_w"]].values).effect(uga[COMMON].values)
             for i in range(CATE_REPEATS)]
    uga["pred"] = np.mean(preds, axis=0)
    uga["pred_group"] = pd.qcut(uga.pred.rank(method="first"), 2, labels=["low predicted gain", "high predicted gain"])
    rows = [dict(trained_on="KEN", tested_on="UGA", group=str(k), **ancova(g)) for k, g in uga.groupby("pred_group")]
    return pd.DataFrame(rows)


def pick(g, score, share, ascending=False):
    n = int(round(share * len(g)))
    return g.sort_values(score, ascending=ascending).head(n)


def budget_simulation(df, repeats):
    """same budget, different rules. the gain is measured on the chosen households,
    treatment vs control (valid because assignment was random). rules that need
    estimates are cross-fitted so they're not judged on the data they learned from.

    one random split is not enough: the gain per $100 moves a lot from split to split.
    so every rule is the average over N_SPLITS splits. ci_* is the average 95% range,
    split_* is where the middle 95% of the splits landed."""
    rng = np.random.default_rng(SEED)
    rows = []
    for country, g in df.groupby("country"):
        g = g.copy()
        poorest_half = g.rel_consumption < 1
        cates = repeats[country].loc[g.household_id].to_numpy()
        runs = []
        for i in range(N_SPLITS):
            g["random"] = rng.random(len(g))
            g["cate_pc"] = cates[:, i % cates.shape[1]]
            # type rule: rank types on one half of the data, select on the other half
            g["fold"] = rng.integers(0, 2, len(g))
            g["type_score"] = np.nan
            for f in (0, 1):
                learn = g[g.fold != f]
                score = {t: ancova(gt)["monthly_gain_per_100"] for t, gt in learn.groupby("household_type")}
                idx = g.fold == f
                g.loc[idx, "type_score"] = g.loc[idx, "household_type"].map(score) + g.loc[idx, "random"] * 1e-6
            rules = {
                "Random (no targeting)": pick(g, "random", BUDGET_SHARE),
                "Poorest first": pick(g, "rel_consumption", BUDGET_SHARE, ascending=True),
                "By household type": pick(g, "type_score", BUDGET_SHARE),
                "By model (predicted gain)": pick(g, "cate_pc", BUDGET_SHARE),
            }
            for rule, sel in rules.items():
                r = ancova(sel)
                per_dollar = r["monthly_gain_per_100"] / r["effect_pc"]
                runs.append(dict(rule=rule, share_poorest_half=poorest_half[sel.index].mean(), n=r["n"],
                                 effect_pc=r["effect_pc"], effect_pct=r["effect_pct"],
                                 monthly_gain_per_100=r["monthly_gain_per_100"],
                                 ci_low=r["ci_low"] * per_dollar, ci_high=r["ci_high"] * per_dollar))
        runs = pd.DataFrame(runs)
        for rule, x in runs.groupby("rule", sort=False):
            rows.append(dict(country=country, rule=rule, budget_share=BUDGET_SHARE, n_splits=N_SPLITS,
                             **x.drop(columns="rule").mean(),
                             split_low=x.monthly_gain_per_100.quantile(0.025),
                             split_high=x.monthly_gain_per_100.quantile(0.975)))
    return pd.DataFrame(rows).astype({"n": int})


def _ols(y, X):
    return sm.OLS(y.astype(float), sm.add_constant(X.astype(float))).fit(cov_type="HC1")


def graduation(conn):
    """6-country graduation programme: effect at ~2 years (end) and ~3 years (fup), all and by poverty half"""
    df = pd.read_sql("select o.*, c.total_cost_ppp, c.direct_transfer_ppp, c.hh_size_end, c.hh_size_fup "
                     "from GOLD.GLD_GRADUATION_OUTCOMES o join SEEDS.GRADUATION_COUNTRIES c using (country)", conn)
    df.columns = [c.lower() for c in df.columns]
    rows = []
    for (country, name), cg in df.groupby(["country", "country_name"]):
        for wave in ["end", "fup"]:
            d = cg[cg[f"consumption_pc_{wave}_w"].notna()]
            size = d[f"hh_size_{wave}"].iloc[0]
            for group, g in [("ALL", d)] + sorted(d.groupby("poverty_group")):
                m = _ols(g[f"consumption_pc_{wave}_w"], g[["treated", "consumption_pc_bl_w"]])
                b, se = m.params["treated"], m.bse["treated"]
                ctrl = g.loc[g.treated == 0, f"consumption_pc_{wave}_w"].mean()
                rows.append(dict(
                    country=country, country_name=name,
                    wave={"end": "about 2 years", "fup": "about 3 years"}[wave], group=group, n=len(g),
                    n_treatment=int(g.treated.sum()), effect_pc=b, se=se, ci_low=b - 1.96 * se, ci_high=b + 1.96 * se,
                    p_value=m.pvalues["treated"], control_mean=ctrl, effect_pct=b / ctrl,
                    gain_per_100_transfer=100 * b * size / d.direct_transfer_ppp.iloc[0],
                    gain_per_100_total_cost=100 * b * size / d.total_cost_ppp.iloc[0]))
    return pd.DataFrame(rows), df


def poorer_vs_less_poor(cash, grad):
    """the headline comparison across all 8 places: does the poorer half gain more than the less poor half?
    one regression per place with an interaction: after ~ treated + poorer + treated x poorer + before"""
    places = []
    for c, g in cash.groupby("country"):
        g = g.assign(poorer=(g.household_type.isin(["A", "B"])).astype(int),
                     after=g.consumption_pc_el_w, before=g.consumption_pc_bl_w)
        places.append(({"KEN": "Kenya", "UGA": "Uganda"}[c], "Cash transfer", g))
    for name, g in grad.groupby("country_name"):
        g = g[g.consumption_pc_end_w.notna()]
        g = g.assign(poorer=(g.poverty_group == "poorer").astype(int),
                     after=g.consumption_pc_end_w, before=g.consumption_pc_bl_w)
        places.append((name, "Graduation", g))
    rows = []
    for place, programme, g in places:
        g = g.assign(treated_x_poorer=g.treated * g.poorer)
        m = _ols(g.after, g[["treated", "poorer", "treated_x_poorer", "before"]])
        b, d, se_d = m.params["treated"], m.params["treated_x_poorer"], m.bse["treated_x_poorer"]
        ctrl_p = g.loc[(g.treated == 0) & (g.poorer == 1), "after"].mean()
        ctrl_l = g.loc[(g.treated == 0) & (g.poorer == 0), "after"].mean()
        rows.append(dict(place=place, programme=programme, n=len(g),
                         gain_pct_poorer=(b + d) / ctrl_p, gain_pct_less_poor=b / ctrl_l,
                         difference_pc=d, difference_ci_low=d - 1.96 * se_d, difference_ci_high=d + 1.96 * se_d,
                         difference_p_value=m.pvalues["treated_x_poorer"],
                         who_gains_more=("poorer half" if d > 0 else "less poor half")
                         + ("" if m.pvalues["treated_x_poorer"] < 0.05 else " (not clear)")))
    return pd.DataFrame(rows)


def _places(cash, grad):
    """all 8 places in one shape: after, before, treated, poorer"""
    out = []
    for c, g in cash.groupby("country"):
        out.append(({"KEN": "Kenya", "UGA": "Uganda"}[c], "Cash transfer",
                    pd.DataFrame({"after": g.consumption_pc_el_w, "before": g.consumption_pc_bl_w, "treated": g.treated,
                                  "poorer": g.household_type.isin(["A", "B"]).astype(int)})))
    for name, g in grad.groupby("country_name"):
        g = g[g.consumption_pc_end_w.notna()]
        out.append((name, "Graduation", pd.DataFrame({"after": g.consumption_pc_end_w, "before": g.consumption_pc_bl_w,
                                                      "treated": g.treated, "poorer": (g.poverty_group == "poorer").astype(int)})))
    return out


def _meta(est, se):
    """inverse-variance meta-analysis: fixed effect + DerSimonian-Laird random effects + I2"""
    est, se = np.asarray(est, float), np.asarray(se, float)
    w = 1 / se**2
    fe = (w * est).sum() / w.sum()
    fe_se = np.sqrt(1 / w.sum())
    q = (w * (est - fe) ** 2).sum()
    k = len(est)
    tau2 = max(0.0, (q - (k - 1)) / (w.sum() - (w**2).sum() / w.sum()))
    wr = 1 / (se**2 + tau2)
    re = (wr * est).sum() / wr.sum()
    re_se = np.sqrt(1 / wr.sum())
    i2 = max(0.0, (q - (k - 1)) / q) if q > 0 else 0.0
    from scipy import stats
    return dict(fixed=fe, fixed_se=fe_se, random=re, random_se=re_se,
                random_p=2 * (1 - stats.norm.cdf(abs(re / re_se))), i2=i2, tau=np.sqrt(tau2), k=k)


def pooled(cash, grad):
    """put every place on the same scale (share of its own control group's consumption) then combine.
    per place: overall gain, and the gap 'poorer half minus less poor half' from one regression"""
    rows = []
    for place, programme, g in _places(cash, grad):
        scale = g.loc[g.treated == 0, "after"].mean()
        g = g.assign(after=g.after / scale, before=g.before / scale)
        m_all = _ols(g.after, g[["treated", "before"]])
        g = g.assign(treated_x_poorer=g.treated * g.poorer)
        m_int = _ols(g.after, g[["treated", "poorer", "treated_x_poorer", "before"]])
        rows.append(dict(place=place, programme=programme, n=len(g),
                         gain=m_all.params["treated"], gain_se=m_all.bse["treated"],
                         gap=m_int.params["treated_x_poorer"], gap_se=m_int.bse["treated_x_poorer"]))
    by_place = pd.DataFrame(rows)
    meta = []
    for subset, d in [("All 8 places", by_place), ("Cash (2)", by_place[by_place.programme == "Cash transfer"]),
                      ("Graduation (6)", by_place[by_place.programme == "Graduation"])]:
        for what, col in [("Overall gain", "gain"), ("Poorer minus less poor", "gap")]:
            r = _meta(d[col], d[col + "_se"])
            meta.append(dict(subset=subset, measure=what, households=int(d.n.sum()), **r,
                             ci_low=r["random"] - 1.96 * r["random_se"], ci_high=r["random"] + 1.96 * r["random_se"]))
    return by_place, pd.DataFrame(meta)


def lump_vs_monthly(conn):
    """GiveDirectly asked: lump sum or monthly payments, for which households?
    kenya randomised this among the $404 transfers (the large transfers were all monthly, so left out).
    compared with the control group and with each other, for consumption and assets, all and by poverty half"""
    df = pd.read_sql("""
        select o.household_id, o.treated, o.household_type, o.consumption_pc_bl_w, o.consumption_pc_el_w,
               h.lump_sum, h.large_transfer, h.asset_value_bl, h.asset_value_el
        from GOLD.GLD_HOUSEHOLD_OUTCOMES o
        join SILVER.SLV_KENYA_HOUSEHOLDS h on h.household_id = o.household_id
        where o.country = 'KEN' and o.in_analysis and o.household_type is not null
          and o.consumption_pc_el_w is not null
          and (o.treated = 0 or not h.large_transfer)""", conn)
    df.columns = [c.lower() for c in df.columns]
    df["lump"] = ((df.treated == 1) & (df.lump_sum == True)).astype(int)  # noqa: E712
    df["monthly"] = ((df.treated == 1) & (df.lump_sum == False)).astype(int)  # noqa: E712
    df["poorer"] = df.household_type.isin(["A", "B"])
    for c in ["asset_value_bl", "asset_value_el"]:
        df[c] = df[c].clip(upper=df[c].quantile(0.99))
    outcomes = {"Consumption per person per month": ("consumption_pc_el_w", "consumption_pc_bl_w"),
                "Household assets": ("asset_value_el", "asset_value_bl")}
    rows = []
    for outcome, (y, ybl) in outcomes.items():
        for group, g in [("All households", df), ("Poorer half", df[df.poorer]), ("Less poor half", df[~df.poorer])]:
            g = g.dropna(subset=[y, ybl])
            m = _ols(g[y], g[["lump", "monthly", ybl]])
            V = m.cov_params()
            bl, bm = m.params["lump"], m.params["monthly"]
            diff = bl - bm
            se_diff = np.sqrt(V.loc["lump", "lump"] + V.loc["monthly", "monthly"] - 2 * V.loc["lump", "monthly"])
            ctrl = g.loc[g.treated == 0, y].mean()
            from scipy import stats
            rows.append(dict(
                outcome=outcome, group=group, n_lump=int(g.lump.sum()), n_monthly=int(g.monthly.sum()),
                n_control=int((g.treated == 0).sum()), control_mean=ctrl,
                lump_effect=bl, lump_pct=bl / ctrl, lump_ci_low=bl - 1.96 * m.bse["lump"], lump_ci_high=bl + 1.96 * m.bse["lump"],
                monthly_effect=bm, monthly_pct=bm / ctrl,
                monthly_ci_low=bm - 1.96 * m.bse["monthly"], monthly_ci_high=bm + 1.96 * m.bse["monthly"],
                lump_minus_monthly=diff, diff_ci_low=diff - 1.96 * se_diff, diff_ci_high=diff + 1.96 * se_diff,
                diff_p_value=2 * (1 - stats.norm.cdf(abs(diff / se_diff)))))
    return pd.DataFrame(rows)


def write(conn, tables):
    from snowflake.connector.pandas_tools import write_pandas
    conn.cursor().execute("create schema if not exists ML")
    for name, df in tables.items():
        df = df.copy()
        df.columns = [c.upper() for c in df.columns]
        df["RUN_AT"] = pd.Timestamp.now("UTC").tz_localize(None)
        write_pandas(conn, df, name, schema="ML", auto_create_table=True, overwrite=True,
                     quote_identifiers=True, use_logical_type=True)
        print(f"ML.{name}: {len(df)} rows")


def main():
    load_raw.load_dotenv(ROOT / ".env")
    conn = load_raw.connect()
    df = load(conn)
    print(df.groupby(["country", "treated"]).size().unstack())

    eff = effects_by_type(df)
    cate, repeats = household_cate(df)
    tables = {
        "EFFECTS_ANCOVA": eff,
        "HOUSEHOLD_CATE": cate,
        "TYPE_CHECK": type_check(cate),
        "TRANSFER_CHECK": transfer_check(df),
        "BUDGET_SIMULATION": budget_simulation(df, repeats),
    }
    grad_effects, grad = graduation(conn)
    tables["GRADUATION_EFFECTS"] = grad_effects
    tables["POORER_VS_LESS_POOR"] = poorer_vs_less_poor(df, grad)
    tables["POOLED_BY_PLACE"], tables["POOLED_META"] = pooled(df, grad)
    tables["LUMP_VS_MONTHLY"] = lump_vs_monthly(conn)
    pd.set_option("display.width", 220)
    for k, v in tables.items():
        if k != "HOUSEHOLD_CATE":
            print(f"\n{k}\n", v.round(3).to_string(index=False))
    write(conn, tables)
    conn.close()


if __name__ == "__main__":
    main()
