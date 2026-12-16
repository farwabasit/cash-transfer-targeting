# Who Can Rise the Most

**Live app: [cash-transfer-targeting.streamlit.app](https://cash-transfer-targeting.streamlit.app)**

Which types of households should get cash to get the biggest rise in living standards for every $100, without leaving the poorest behind?

Final individual project, Data Analyst programme, Hyper Island, Stockholm (Dec 2026).

## The problem
Programmes that give cash (NGOs, UN partners and national governments building social protection systems) have a fixed budget and more poor households than they can reach. The question is which households should get cash to get the biggest rise in living standards for every $100, without leaving the poorest behind. "Living standards" here means monthly consumption per person (PPP $).

The data points that drive the analysis: consumption per person before and after, whether a household was offered cash (by lottery), household size and the amount transferred. This project uses open data from randomised GiveDirectly trials in Kenya (2011-12) and Uganda (2019-22) to group households into four simple types. It measures how much each type gains and what each $100 buys. A graduation programme in 6 countries (Ethiopia, Ghana, Honduras, India, Pakistan, Peru) is added as a comparison.

## What I found
- Cash raised consumption per person by about 17% in Kenya and 13% in Uganda.
- Across 8 places (2 cash trials + 6 graduation countries, 11,522 households) the poorer half gained as much as the less poor half: the combined gap is about 1 point (95% range -6.5 to +4.2). Only Uganda differed clearly, with the less poor gaining more.
- Targeting by type in Uganda was not clearly better: about $8 per $100 against $7.56 for all households, with a wide range (-$3 to $19). It also reached far fewer of the poorest (19%). An earlier version said about $15. That came from one random split of the data. The app now shows the average of 300 splits.
- A model trained on Kenya could not find Uganda's top gainers. Programmes need their own local data.

## How to use the app
Open the [live app](https://cash-transfer-targeting.streamlit.app). It can take about 30 seconds to wake up. Every chart has a short "How to read this" line under it.
- **Overview:** The main question, what "living standards" means, the key results and the data checks.
- **Who gains most, Where the money went, Budget trade-off:** Pick Kenya or Uganda at the top of the page.
- **Lump sum or monthly?:** The payment design question from GiveDirectly (Kenya trial).
- **Eight places compared:** Whether the poorer or the less poor half gains more across 2 cash trials and 6 graduation countries.
- **Check my households:** Upload a CSV with `household_id`, `country` (`KEN` or `UGA`), `consumption_pc` and `hh_size` to see each household's type and expected gain.
- **Analyse my own programme:** Upload your own before and after data (`household_id`, `treated`, `consumption_before`, `consumption_after`, `hh_size`) or use the example file. You get your own household types, gains, return per $100 and budget trade-off.
- **How it's built, Data catalogue:** The pipeline, the tests and the dbt documentation with the lineage graph.

## Architecture
![Pipeline and analysis](app/static/pipeline.png)

```
Dataverse files (.dta, also read from inside zips)
  -> Python loader (Docker) -> Snowflake RAW
World Bank API (PPP, exchange rates, CPI) -> loader with retries -> Snowflake RAW
  -> dbt: bronze -> silver -> gold   (68 tests, contracts on gold)
  -> Python analysis (ANCOVA, causal forest with EconML, budget simulation) -> Snowflake ML
  -> results saved as CSV in app/saved_data -> Streamlit app
CI/CD: GitHub Actions runs dbt build + tests on every branch (CI_ schemas) and on main every Monday
Airflow (Astro + Cosmos): the same pipeline as one DAG, every dbt model and test as its own task
```

The pipeline is built for new survey waves. Every file is loaded once (tracked by hash in `RAW._LOAD_LOG`). New columns in a later wave are added to the table instead of breaking the load.

## Repository layout
| Folder | What |
|---|---|
| `ingestion/` | Loader that lands raw survey files in Snowflake, source list, key-pair helper |
| `snowflake/` | Setup SQL: warehouse, database, roles, service users, cost limit |
| `transform/` | dbt project (bronze / silver / gold), seeds and custom tests |
| `analysis/` | Effects per household type, causal forest, budget simulation, 6 graduation countries |
| `app/` | Streamlit app |
| `airflow/` | Astro project: DAG that runs loader -> dbt (Cosmos) -> analysis |
| `prototypes/` | First Python version of the Uganda consumption total (the dbt model is checked against it) |
| `scripts/` | Save the results for the app, test every page, check that dbt matches the prototype |

## Data
Not included in the repo. Download into `data/raw/`:
- Kenya: Haushofer & Shapiro, GiveDirectly UCT, Harvard Dataverse doi:10.7910/DVN/M2GAZN (CC0)
- Uganda: IDinsight, GiveDirectly Kiryandongo UCT, Harvard Dataverse doi:10.7910/DVN/XBVYXA (CC0)
- Graduation (6 countries incl. Pakistan): Banerjee et al. (2015), Harvard Dataverse doi:10.7910/DVN/NHIXNT (CC0)

## Run it
```bash
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
python ingestion/load_raw.py --dry-run      # check files, no Snowflake needed
python ingestion/load_raw.py                # load into Snowflake RAW
python ingestion/load_worldbank.py          # World Bank prices (slow API: retries built in)
python transform/run_dbt.py build           # dbt models + tests
```
Analysis and app:
```bash
pip install -r requirements-analysis.txt
python analysis/run_analysis.py             # results -> Snowflake ML schema (about 5 minutes)
python scripts/export_app_data.py           # results -> app/saved_data, the files the app reads
pip install -r requirements-app.txt
streamlit run app/streamlit_app.py
```
Airflow (needs Docker Desktop and the Astro CLI):
```bash
python transform/run_dbt.py parse           # fresh dbt manifest for Cosmos
cd airflow && astro dev start               # UI on http://localhost:8080, DAG: cash_transfer_pipeline
```
The repo is mounted into the containers. `airflow/.env` (git-ignored) holds the Snowflake settings.

With Docker:
```bash
docker build -t ct-ingest .
docker run --rm --env-file .env -v "${PWD}/data:/app/data:ro" -v "${PWD}/.secrets:/app/.secrets:ro" ct-ingest
```
Secrets (`.env` and the `.secrets/` key folder) stay on your machine and are git-ignored.

## Limitations
- Small groups: some types have 70-80 households per arm. Every result has a 95% range.
- Kenya and Uganda use different PPP bases. Compare households within a country.
- Kenya's control group is the households in treated villages that did not get cash.
- The graduation programme is different (asset + food stipend + training). It is a comparison only.
