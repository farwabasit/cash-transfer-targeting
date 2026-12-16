import altair as alt
import streamlit as st

import data

st.title("Which Rule Gives the Most per Dollar?")
st.markdown(
    "Imagine the budget covers **30% of the eligible households**. Which rule should decide who gets cash? "
    "Each rule picks its 30% and we measure the real gain for those households (treatment vs control, "
    "which works because the trials were randomised). Rules that use estimates were learned on one part "
    "of the data and tested on another. We repeat this with 300 random splits and show the average, because one "
    "split can be lucky or unlucky."
)

country = st.segmented_control("Country", ["Kenya", "Uganda"], default="Uganda")
code = {v: k for k, v in data.COUNTRY_NAMES.items()}[country]
b = data.budget()
b = b[b.country == code].copy()

tooltip = [alt.Tooltip("rule:N", title="Rule"),
           alt.Tooltip("monthly_gain_per_100:Q", title="Gain per $100", format="$.2f"),
           alt.Tooltip("ci_low:Q", title="Range from", format="$.2f"),
           alt.Tooltip("ci_high:Q", title="Range to", format="$.2f"),
           alt.Tooltip("share_poorest_half:Q", title="Poorest half reached", format=".0%"),
           alt.Tooltip("effect_pct:Q", title="Gain", format="+.0%")]
base = alt.Chart(b).encode(
    x=alt.X("share_poorest_half:Q", scale=alt.Scale(domain=[0, 1.05]),
            axis=alt.Axis(format="%", title="Share of chosen households from the poorest half")),
    y=alt.Y("monthly_gain_per_100:Q", title="Extra monthly consumption per $100 given"),
    tooltip=tooltip)
pts = base.mark_circle(size=160, color=data.COUNTRY_COLORS[country], opacity=1)
ranges = base.mark_rule(strokeWidth=2, color=data.COUNTRY_COLORS[country]).encode(y="ci_low:Q", y2="ci_high:Q")
# labels go left of points near the right edge so they don't get cut off
labels = (base.transform_filter("datum.share_poorest_half <= 0.75").mark_text(align="left", dx=10, fontSize=13).encode(text="rule:N")
          + base.transform_filter("datum.share_poorest_half > 0.75").mark_text(align="right", dx=-10, fontSize=13).encode(text="rule:N"))
zero = alt.Chart().mark_rule(color=data.CONTROL_GREY, strokeDash=[4, 4]).encode(y=alt.datum(0))
st.altair_chart((zero + ranges + pts + labels).properties(height=380), width="stretch")
data.how_to_read("Each dot is one way of choosing who gets cash. Higher up = more extra consumption for every $100 "
                 "given. Further right = more of the chosen households come from the poorest half. The best rule "
                 "would sit top right. The line is the 95% range. When the lines overlap a lot we can't say that "
                 "one rule is better than another.")

st.dataframe(b[["rule", "monthly_gain_per_100", "ci_low", "ci_high", "split_low", "split_high", "share_poorest_half", "n"]],
             hide_index=True, width="stretch", column_config={
                 "rule": "Rule",
                 "monthly_gain_per_100": st.column_config.NumberColumn("Per $100 given", format="$%.2f"),
                 "ci_low": st.column_config.NumberColumn("Range from", format="$%.2f", help="95% range of the gain per $100"),
                 "ci_high": st.column_config.NumberColumn("Range to", format="$%.2f", help="95% range of the gain per $100"),
                 "split_low": st.column_config.NumberColumn(
                     "Splits from", format="$%.2f", help="The middle 95% of the 300 random splits landed in this range"),
                 "split_high": st.column_config.NumberColumn(
                     "Splits to", format="$%.2f", help="The middle 95% of the 300 random splits landed in this range"),
                 "share_poorest_half": st.column_config.NumberColumn("Poorest half reached", format="percent"),
                 "n": "Households"})

st.caption("Splits from/to: How much the answer moves when the data is split in another way. Poorest first needs no "
           "split. An earlier version of this page used one split and showed about $15 for household types in Uganda. "
           "The average of 300 splits is much lower.")
avg = data.effects().query("country == @code and household_type == 'ALL'").monthly_gain_per_100.iloc[0]
rules = b.set_index("rule")
by_type, model = rules.loc["By household type"], rules.loc["By model (predicted gain)"]


def usd(x):
    return f"-${abs(x):.0f}" if round(x) < 0 else f"${x:.0f}"


if code == "UGA":
    data.key_point(
        f"In Uganda, choosing by household type gives ${by_type.monthly_gain_per_100:.2f} per $100, close to the average "
        f"of ${avg:.2f} for all households. The range is wide ({usd(by_type.ci_low)} to {usd(by_type.ci_high)}). We can't "
        f"say it is better. The machine learning model looks higher (${model.monthly_gain_per_100:.2f}), but its range is "
        f"wide too ({usd(model.ci_low)} to {usd(model.ci_high)}) and only {model.share_poorest_half:.0%} of its households "
        "come from the poorest half. More impact or reaching the poorest: That is a values choice for the programme."
    )
else:
    data.key_point(
        f"In Kenya there is no sign of a trade-off: Giving to the poorest first had the highest gain "
        f"(${rules.loc['Poorest first'].monthly_gain_per_100:.2f} per $100). The ranges overlap. The other rules could "
        "be just as good.")

with st.expander("Does a model from one country work in another?"):
    tr = data.transfer_check()
    st.markdown(
        "We trained the model on Kenya and used it to rank Uganda households. The households it expected to "
        "gain most did **not** gain more:"
    )
    st.dataframe(tr[["group", "effect_pct", "monthly_gain_per_100", "n"]], hide_index=True,
                 width="stretch", column_config={
                     "group": "Kenya model's prediction for Uganda",
                     "effect_pct": st.column_config.NumberColumn("Real gain", format="percent"),
                     "monthly_gain_per_100": st.column_config.NumberColumn("Per $100", format="$%.2f"),
                     "n": "Households"})
    st.markdown("So who benefits most depends on the context. Each programme needs its own local data.")
