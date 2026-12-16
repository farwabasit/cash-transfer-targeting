"""data for the app. reads the saved results in app/saved_data (made by scripts/export_app_data.py)."""
from pathlib import Path

import pandas as pd
import streamlit as st

SAVED = Path(__file__).resolve().parent / "saved_data"

COUNTRY_NAMES = {"KEN": "Kenya", "UGA": "Uganda"}
COUNTRY_COLORS = {"Kenya": "#3f8a5a", "Uganda": "#d4a72c"}  # dull flag colours: Kenya green, Uganda yellow
TEAL = "#31849B"  # same teal as my documents
PAIR_COLORS = ["#b0544b", "#7b5e9a"]  # dull red and dull purple for two groups that are not countries
CONTROL_GREY = "#9a9893"


def currency_inputs(key):
    """lets an NGO work in its own currency. returns (currency label, local units per PPP $)"""
    mode = st.radio("Money in my file is in", ["PPP dollars", "Local currency"], horizontal=True, key=f"{key}_mode",
                    help="PPP dollars make prices comparable between countries. If your data is in SEK, KES, UGX "
                         "etc, pick local currency and give the conversion rate.")
    if mode == "PPP dollars":
        return "PPP $", 1.0
    c1, c2 = st.columns(2)
    code = c1.text_input("Currency", value="KES", max_chars=5, key=f"{key}_cur").strip().upper() or "LCU"
    rate = c2.number_input(f"{code} per PPP dollar", min_value=0.0001, value=45.0, step=1.0, key=f"{key}_rate",
                           help="The World Bank publishes this as 'PPP conversion factor, private consumption' "
                                "(PA.NUS.PRVT.PP) for every country and year.")
    return code, float(rate)


def how_to_read(text):
    # short plain-words guide under each chart (Pritha: make it more understandable)
    st.caption(f":material/lightbulb: **How to read this:** {text}")


def key_point(text, icon=":material/push_pin:"):
    # one dull yellow style for every note box (the lightbulb is kept for "How to read this")
    st.warning(text, icon=icon)


def question_box(text):
    # the "stakeholder question" box, teal like my documents
    st.markdown(
        f"<div style='background:#31849B;color:#ffffff;border-radius:14px;padding:18px 22px;"
        f"font-size:1.25rem;line-height:1.45;margin:6px 0 18px 0'>{text}</div>",
        unsafe_allow_html=True)


@st.cache_data(show_spinner=False)
def load(name: str) -> pd.DataFrame:
    df = pd.read_csv(SAVED / f"{name}.csv")
    if "country" in df:
        df["country_name"] = df.country.map(COUNTRY_NAMES).fillna(df.country)
    return df


def effects():
    df = load("effects_ancova")
    types = household_types()[["household_type", "label"]]
    df = df.merge(types, on="household_type", how="left")
    df["label"] = df.label.fillna("All households")
    for c in ["ci_low", "ci_high"]:
        df[c + "_pct"] = df[c] / df.control_mean
    return df


def household_types():
    return load("household_types")


def medians():
    return load("medians")


def spending():
    return load("spending_by_type")


def budget():
    return load("budget_simulation")


def type_check():
    return load("type_check")


def transfer_check():
    return load("transfer_check")


def transfer_amounts():
    return load("transfer_amounts")


def example_programme():
    # real Uganda trial households in the format the "own programme" page expects
    return load("example_programme")


def sample_households():
    # real households from the trials (baseline values only), as an example upload file
    return load("sample_households").drop(columns="country_name")
