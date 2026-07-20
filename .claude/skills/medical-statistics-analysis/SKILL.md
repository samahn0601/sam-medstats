---
name: medical-statistics-analysis
description: >
  Plan, run, validate, and package reproducible statistical analyses for medical
  research data through a privacy-first, human-in-the-loop workflow. Use for
  requests such as "통계 분석", "분석계획서", "SAP 작성", "데이터 분석",
  "기술통계", "군간 비교", "회귀분석", or when a quantitative study needs a
  prespecified, reproducible analysis. Input is a research question plus a
  codebook and a protected local CSV path; raw rows must not be copied into
  model context or Git. Output is a frozen analysis plan, deterministic results,
  a validation report, and a reproducibility manifest. L3 methods such as mixed
  models, survival, propensity scores, multiple imputation, complex surveys,
  Bayesian analysis, or ML require statistician escalation.
---

# Medical Statistics Analysis

A privacy-first, human-in-the-loop workflow to plan, run, validate, and package
reproducible statistical analyses for medical research data. It is fully local
and deterministic — no external API or network calls.

Use the package root as the working directory. Treat
`shared/templates/statistical-analysis-protocol.md` as the canonical runbook and
`shared/scripts/stat_pipeline.py` as the only component allowed to read the CSV.

Requires **Python 3.11**. Install dependencies once:

```bash
python -m pip install -r shared/requirements-statistics.txt
```

## When to use

1. Use it as a standalone workflow when you have a dataset plus a codebook and
   need a prespecified, reproducible analysis (descriptive tables, group
   comparison, linear/logistic regression).
2. Do not use it merely to compare numbers already present in a finished
   manuscript's abstract and tables — that is a consistency check, not analysis.
3. L3 methods (mixed models, survival, propensity scores, multiple imputation,
   complex surveys, Bayesian analysis, ML) require a qualified statistician. The
   pipeline stops and asks for escalation rather than guessing.

## Protect the data

- Keep non-synthetic raw data **outside this package folder and outside any Git
  repository**.
- Never open, print, sample, or paste raw rows into the conversation.
- Ask for or create a codebook without row values.
- Pass the protected path only to `stat_pipeline.py`.
- Stop on direct identifiers. Require a deidentified derivative; never bypass.
- Keep IRB, institutional AI-processing permission, and deidentification status
  as `CONFIRM` until the human verifies them.

## Execute the workflow

1. Initialize the engagement:

   ```bash
   python shared/scripts/stat_pipeline.py init \
     --project-dir <your-project-folder> \
     --question "{question}" --study-design "{design}" \
     --analysis-level L1|L2|L3 --data-policy local_only
   ```

2. Profile locally without exposing rows:

   ```bash
   python shared/scripts/stat_pipeline.py profile \
     --project-dir <your-project-folder> \
     --data "{protected CSV path}" --id-column "{coded ID column}"
   ```

3. Review `analysis/01_data_contract/data_profile.json` and `codebook.csv`.
   Resolve missing definitions, impossible ranges, duplicate IDs, cohort rules,
   and unit ambiguities before writing the SAP.
4. Edit `analysis/02_sap/analysis_plan.json`. Prespecify outcomes, contrasts,
   covariates, missing-data handling, multiplicity, and sensitivity analyses.
   Do not choose a model after looking at significance.
5. For L3 or unsupported analysis kinds, preserve
   `handoffs/statistics_escalation.md` and stop until a statistician responds.
6. Obtain named human approval, then freeze:

   ```bash
   python shared/scripts/stat_pipeline.py freeze \
     --project-dir <your-project-folder> \
     --approved-by "{human approver}" --confirm-no-outcome-peek
   ```

   Add `--statistician-approved-by` for an L3 plan. Never invent either name.
7. Run, independently rerun, and package:

   ```bash
   python shared/scripts/stat_pipeline.py run --project-dir <your-project-folder> --data "{CSV}"
   python shared/scripts/stat_pipeline.py validate --project-dir <your-project-folder> --data "{CSV}"
   python shared/scripts/stat_pipeline.py package --project-dir <your-project-folder>
   ```

8. Draft Methods/Results only from the locked SAP and validated `results.json`.
   Label generated prose as a draft. Separate statistical significance from
   clinical importance and leave causal interpretation to the investigator.

## Enforce the analysis boundary

- Support only the V1 kinds documented in the protocol.
- Treat a passing rerun as computational reproducibility, not proof that the
  design or model is scientifically correct.
- Record any post-lock change in the plan's `amendments`, obtain new approval,
  and create a new lock with `--force --post-results-amendment`. Never silently
  overwrite a frozen decision or conceal that results had already been seen.
- Do not promise publication, significance, or a favorable result.
- Do not describe the package as statistician-approved unless the named
  statistician actually approved it.
