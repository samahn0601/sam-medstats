#!/usr/bin/env python3
"""Deterministic, privacy-first medical-statistics pipeline (human-in-the-loop).

The language model may help define the question and draft a plan, but this
module owns data access, plan locking, calculations, reproducibility checks,
and privacy-safe artifacts. Raw data paths and row-level values are never
written to the project workspace or reproducibility ledger.

V1 supports CSV input and four L1/L2 analysis kinds:
  - descriptive
  - mean_change (two-group follow-up minus baseline, Welch inference)
  - binary_group (two-group risk comparison, Fisher/chi-square)
  - linear_regression / logistic_regression (numeric predictors)

L3 plans are routed to a statistician checkpoint before they can be frozen.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

jsonschema = None
np = None
pd = None
scipy = None
stats = None
statsmodels = None
sm = None
_IMPORT_ERROR: ImportError | None = None

from reproducibility_ledger import append_event, ensure_ledger


SCHEMA = "sam-ai/stat-analysis/v1.0"
REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_SCHEMA = REPO_ROOT / "shared" / "schemas" / "stat_analysis_plan.schema.json"
MANIFEST_SCHEMA = REPO_ROOT / "shared" / "schemas" / "stat_analysis_manifest.schema.json"
ANALYSIS_DIRS = (
    "00_intake",
    "01_data_contract",
    "02_sap",
    "03_code",
    "04_results/tables",
    "04_results/figures",
    "05_validation",
    "06_reproducibility",
)
SUPPORTED_KINDS = {
    "descriptive",
    "mean_change",
    "binary_group",
    "linear_regression",
    "logistic_regression",
}
DIRECT_IDENTIFIER_NAMES = {
    "name", "patient_name", "full_name", "성명", "이름",
    "resident_registration_number", "rrn", "ssn", "주민등록번호",
    "phone", "phone_number", "mobile", "휴대전화", "전화번호",
    "email", "email_address", "이메일",
    "address", "street_address", "주소",
    "date_of_birth", "birth_date", "birthday", "생년월일",
    "mrn", "medical_record_number", "hospital_number", "환자번호",
}
DIRECT_IDENTIFIER_PATTERNS = (
    re.compile(r"(^|_)(patient_name|patient_full_name|full_name)($|_)"),
    re.compile(r"(^|_)(phone|mobile|email|address|ssn|rrn|mrn)($|_)"),
    re.compile(r"(^|_)(date_of_birth|birth_date|birthday|resident_registration)($|_)"),
)


class StatPipelineError(RuntimeError):
    exit_code = 2


class SafetyError(StatPipelineError):
    """Fail-closed privacy or data-location error."""


class PlanError(StatPipelineError):
    """Invalid, unfrozen, or modified analysis plan."""


class EscalationRequired(StatPipelineError):
    """L3 or otherwise unsupported work that needs a statistician."""

    exit_code = 3


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def require_dependencies() -> None:
    global jsonschema, np, pd, scipy, stats, statsmodels, sm, _IMPORT_ERROR
    if all(module is not None for module in
           (jsonschema, np, pd, scipy, stats, statsmodels, sm)):
        return
    try:
        jsonschema = importlib.import_module("jsonschema")
        np = importlib.import_module("numpy")
        pd = importlib.import_module("pandas")
        scipy = importlib.import_module("scipy")
        stats = importlib.import_module("scipy.stats")
        statsmodels = importlib.import_module("statsmodels")
        sm = importlib.import_module("statsmodels.api")
        _IMPORT_ERROR = None
    except ImportError as exc:  # pragma: no cover - deployment-specific
        _IMPORT_ERROR = exc
        raise StatPipelineError(
            "Statistics dependencies are unavailable. Install with: "
            "python -m pip install -r shared/requirements-statistics.txt"
        ) from _IMPORT_ERROR


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def _json_sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_sanitize(v) for v in value]
    if np is not None and isinstance(value, np.generic):
        return _json_sanitize(value.item())
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(
        _json_sanitize(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def sha256_json(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise StatPipelineError(f"Required artifact is missing: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StatPipelineError(f"Cannot read JSON artifact {path}: {exc}") from exc


def write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_json_sanitize(value), ensure_ascii=False, indent=2,
                   sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return path


def analysis_root(project_dir: Path | str) -> Path:
    return Path(project_dir).resolve() / "analysis"


def ensure_layout(project_dir: Path | str) -> Path:
    project = Path(project_dir).resolve()
    project.mkdir(parents=True, exist_ok=True)
    root = analysis_root(project)
    for rel in ANALYSIS_DIRS:
        (root / rel).mkdir(parents=True, exist_ok=True)
    ensure_ledger(project, project_id=project.name, pipeline_mode="statistics")
    return root


def _artifact_rel(project_dir: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(project_dir.resolve()).as_posix()
    except ValueError:
        return path.name


def log_event(project_dir: Path, event_type: str, purpose: str,
              payload: dict[str, Any], artifacts: Iterable[Path] = ()) -> None:
    ledger = ensure_ledger(
        project_dir, project_id=project_dir.name, pipeline_mode="statistics"
    )
    append_event(
        ledger,
        project_id=project_dir.name,
        event_type=event_type,
        actor="stat_pipeline.py",
        source_tool="python",
        purpose=purpose,
        payload=payload,
        related_artifacts=[_artifact_rel(project_dir, p) for p in artifacts],
    )


def _software_versions() -> dict[str, str]:
    require_dependencies()
    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": scipy.__version__,
        "statsmodels": statsmodels.__version__,
    }


def init_analysis(project_dir: Path | str, *, question: str, study_design: str,
                  analysis_level: str, data_policy: str,
                  primary_outcome: str = "", group_column: str = "",
                  id_column: str = "", population: str = "",
                  small_cell_threshold: int = 5, force: bool = False) -> dict[str, Any]:
    if small_cell_threshold < 3:
        raise SafetyError("small_cell_threshold must be at least 3 (default: 5).")
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    intake_path = root / "00_intake" / "intake.json"
    plan_path = root / "02_sap" / "analysis_plan.json"
    if intake_path.exists() and not force:
        raise StatPipelineError(
            f"Analysis already initialized at {root}; use --force only after review."
        )
    intake = {
        "schema": SCHEMA,
        "created_at": utc_now(),
        "project_id": project.name,
        "research_question": question,
        "study_design": study_design,
        "analysis_level": analysis_level,
        "data_policy": data_policy,
        "small_cell_threshold": small_cell_threshold,
        "privacy_rules": {
            "raw_data_in_repo": False,
            "model_may_read_raw_rows": False,
            "codebook_and_aggregates_only": True,
            "direct_identifiers_allowed": False,
        },
        "irb_status": "CONFIRM",
        "deidentification_status": "CONFIRM" if data_policy != "synthetic" else "synthetic",
    }
    plan = {
        "schema": SCHEMA,
        "status": "draft",
        "analysis_level": analysis_level,
        "research_question": question,
        "study_design": study_design,
        "population": population,
        "primary_outcome": primary_outcome,
        "group_column": group_column,
        "id_column": id_column,
        "analyses": [],
        "missing_data_policy": "complete-case per analysis; revise before freeze",
        "multiplicity_policy": "report all prespecified outcomes; revise before freeze",
        "sensitivity_analyses": [],
        "clinical_interpretation_owner": "human investigator",
        "amendments": [],
    }
    write_json(intake_path, intake)
    write_json(plan_path, plan)
    log_event(
        project, "stat_intake_initialized", "statistics_intake",
        {
            "analysis_level": analysis_level,
            "data_policy": data_policy,
            "study_design": study_design,
            "small_cell_threshold": small_cell_threshold,
        },
        (intake_path, plan_path),
    )
    return {"intake": intake_path, "plan": plan_path, "analysis_root": root}


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _normalized_column(name: str) -> str:
    return re.sub(r"[^0-9a-zA-Z가-힣]+", "_", str(name).strip().lower()).strip("_")


def detect_direct_identifiers(columns: Iterable[str]) -> list[str]:
    found: list[str] = []
    for column in columns:
        normalized = _normalized_column(column)
        if (normalized in DIRECT_IDENTIFIER_NAMES or
                any(pattern.search(normalized) for pattern in DIRECT_IDENTIFIER_PATTERNS)):
            found.append(str(column))
    return sorted(found)


def _inside_git_repository(path: Path) -> bool:
    path = path.resolve()
    start = path if path.is_dir() else path.parent
    return any(parent.joinpath(".git").exists() for parent in (start, *start.parents))


def _load_intake(project_dir: Path) -> dict[str, Any]:
    return read_json(analysis_root(project_dir) / "00_intake" / "intake.json")


def _read_csv_checked(project_dir: Path, data_path: Path) -> tuple[Any, str]:
    require_dependencies()
    data_path = data_path.resolve()
    if not data_path.exists():
        raise SafetyError(f"Data file does not exist: {data_path}")
    if data_path.suffix.lower() != ".csv":
        raise SafetyError("V1 accepts CSV only. Convert locally and preserve the source separately.")

    intake = _load_intake(project_dir)
    policy = intake.get("data_policy")
    privacy_path = analysis_root(project_dir) / "00_intake" / "privacy_screen.json"
    if policy != "synthetic" and (_is_within(data_path, REPO_ROOT) or
                                   _inside_git_repository(data_path)):
        write_json(privacy_path, {
            "schema": SCHEMA,
            "screened_at": utc_now(),
            "status": "BLOCKED",
            "reason": "non-synthetic raw data is inside the git repository",
        })
        raise SafetyError(
            "Non-synthetic raw data must remain outside the repository. Move the CSV to "
            "a protected local path and rerun; do not use --force."
        )

    header = pd.read_csv(data_path, nrows=0, encoding="utf-8-sig")
    direct = detect_direct_identifiers(header.columns)
    if direct and policy != "synthetic":
        write_json(privacy_path, {
            "schema": SCHEMA,
            "screened_at": utc_now(),
            "status": "BLOCKED",
            "direct_identifier_columns": direct,
            "reason": "direct identifiers detected; create a deidentified derivative",
        })
        raise SafetyError(
            "Direct identifier columns detected: " + ", ".join(direct) +
            ". Create a deidentified derivative before analysis."
        )

    write_json(privacy_path, {
        "schema": SCHEMA,
        "screened_at": utc_now(),
        "status": "PASS",
        "data_policy": policy,
        "direct_identifier_columns": direct,
        "raw_path_recorded": False,
    })
    df = pd.read_csv(data_path, encoding="utf-8-sig", low_memory=False)
    return df, sha256_file(data_path)


def profile_data(project_dir: Path | str, data_path: Path | str,
                 *, id_column: str = "") -> Path:
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    df, data_hash = _read_csv_checked(project, Path(data_path))
    if df.empty:
        raise StatPipelineError("Dataset has zero rows.")
    if len(set(map(str, df.columns))) != len(df.columns):
        raise StatPipelineError("Dataset contains duplicate column names.")
    if id_column and id_column not in df.columns:
        raise StatPipelineError(f"id_column {id_column!r} is not present in the dataset.")

    columns: list[dict[str, Any]] = []
    for name in df.columns:
        series = df[name]
        item: dict[str, Any] = {
            "name": str(name),
            "dtype": str(series.dtype),
            "non_missing_n": int(series.notna().sum()),
            "missing_n": int(series.isna().sum()),
            "missing_pct": round(float(series.isna().mean() * 100), 4),
            "unique_n": int(series.nunique(dropna=True)),
        }
        if pd.api.types.is_numeric_dtype(series):
            numeric = pd.to_numeric(series, errors="coerce").dropna()
            item["numeric_range"] = {
                "min": float(numeric.min()) if not numeric.empty else None,
                "max": float(numeric.max()) if not numeric.empty else None,
            }
        columns.append(item)

    profile = {
        "schema": SCHEMA,
        "generated_at": utc_now(),
        "dataset": {
            "sha256": data_hash,
            "rows": int(len(df)),
            "columns": int(len(df.columns)),
            "source_path_recorded": False,
        },
        "id_column": id_column,
        "duplicate_id_n": (
            int(df[id_column].duplicated().sum()) if id_column else None
        ),
        "columns": columns,
    }
    profile_path = write_json(root / "01_data_contract" / "data_profile.json", profile)
    codebook_path = root / "01_data_contract" / "codebook.csv"
    if not codebook_path.exists():
        codebook = pd.DataFrame([
            {
                "variable": item["name"],
                "label": "",
                "role": "",
                "type": item["dtype"],
                "units": "",
                "allowed_values": "",
                "missing_codes": "",
                "notes": "",
            }
            for item in columns
        ])
        codebook.to_csv(codebook_path, index=False, encoding="utf-8-sig")
    log_event(
        project, "stat_data_profiled", "statistics_data_contract",
        {
            "dataset_sha256": data_hash,
            "rows": len(df),
            "columns": len(df.columns),
            "duplicate_id_n": profile["duplicate_id_n"],
        },
        (profile_path, codebook_path),
    )
    return profile_path


def _analysis_columns(analysis: dict[str, Any]) -> set[str]:
    kind = analysis.get("kind")
    cols: set[str] = set()
    if kind == "descriptive":
        cols.update(analysis.get("columns") or [])
        if analysis.get("group_column"):
            cols.add(analysis["group_column"])
    elif kind == "mean_change":
        cols.update((analysis.get("baseline"), analysis.get("followup"),
                     analysis.get("group_column")))
    elif kind == "binary_group":
        cols.update((analysis.get("outcome"), analysis.get("group_column")))
    elif kind in {"linear_regression", "logistic_regression"}:
        cols.add(analysis.get("outcome"))
        cols.update(analysis.get("predictors") or [])
    return {c for c in cols if c}


def validate_plan(plan: dict[str, Any], profile: dict[str, Any]) -> None:
    require_dependencies()
    if not PLAN_SCHEMA.exists():
        raise PlanError(f"Plan schema is missing: {PLAN_SCHEMA}")
    schema = read_json(PLAN_SCHEMA)
    try:
        jsonschema.validate(plan, schema)
    except jsonschema.ValidationError as exc:
        loc = ".".join(str(p) for p in exc.absolute_path) or "<root>"
        raise PlanError(f"Analysis plan schema error at {loc}: {exc.message}") from exc

    if plan.get("status") != "ready_for_approval":
        raise PlanError("Set plan status to 'ready_for_approval' only after completing the SAP.")
    for field in ("missing_data_policy", "multiplicity_policy"):
        value = str(plan.get(field, "")).lower()
        if "revise before freeze" in value or "confirm" == value.strip():
            raise PlanError(f"{field} still contains an unresolved placeholder.")

    analyses = plan.get("analyses") or []
    ids = [a.get("analysis_id") for a in analyses]
    if len(ids) != len(set(ids)):
        raise PlanError("analysis_id values must be unique.")
    unknown = sorted({a.get("kind") for a in analyses} - SUPPORTED_KINDS)
    if unknown:
        raise EscalationRequired(
            "Unsupported/L3 analysis kinds require statistician review: " + ", ".join(unknown)
        )
    available = {c["name"] for c in profile.get("columns", [])}
    required = set().union(*(_analysis_columns(a) for a in analyses)) if analyses else set()
    missing = sorted(required - available)
    if missing:
        raise PlanError("Plan references missing dataset columns: " + ", ".join(missing))


def _write_escalation(project: Path, plan: dict[str, Any], reason: str) -> Path:
    out = project / "handoffs" / "statistics_escalation.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "# Statistics Escalation Packet\n\n"
        f"- Project: {project.name}\n"
        f"- Analysis level: {plan.get('analysis_level')}\n"
        f"- Research question: {plan.get('research_question')}\n"
        f"- Reason: {reason}\n\n"
        "## Statistician decision required\n\n"
        "- Confirm estimand and model family.\n"
        "- Confirm clustering/repeated-measure structure.\n"
        "- Confirm missing-data and multiplicity strategy.\n"
        "- Record approval or requested amendment before freezing the SAP.\n",
        encoding="utf-8",
    )
    return out


def freeze_plan(project_dir: Path | str, *, approved_by: str,
                statistician_approved_by: str = "",
                confirm_no_outcome_peek: bool = False,
                post_results_amendment: bool = False,
                force: bool = False) -> Path:
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    plan_path = root / "02_sap" / "analysis_plan.json"
    profile_path = root / "01_data_contract" / "data_profile.json"
    plan = read_json(plan_path)
    profile = read_json(profile_path)
    try:
        validate_plan(plan, profile)
    except EscalationRequired as exc:
        escalation = _write_escalation(project, plan, str(exc))
        log_event(
            project, "stat_escalation_required", "statistics_l3_escalation",
            {"analysis_level": plan.get("analysis_level"), "reason": str(exc)},
            (escalation,),
        )
        raise
    if plan.get("analysis_level") == "L3" and not statistician_approved_by.strip():
        reason = "L3 plan cannot be frozen without named statistician approval."
        escalation = _write_escalation(project, plan, reason)
        log_event(
            project, "stat_escalation_required", "statistics_l3_escalation",
            {"analysis_level": "L3", "reason": reason}, (escalation,),
        )
        raise EscalationRequired(reason)
    if not approved_by.strip():
        raise PlanError("--approved-by is required and must name the human approver.")

    lock_path = root / "02_sap" / "analysis_plan.lock.json"
    plan_hash = sha256_file(plan_path)
    data_hash = profile["dataset"]["sha256"]
    if lock_path.exists() and not force:
        old = read_json(lock_path)
        if old.get("plan_sha256") == plan_hash and old.get("dataset_sha256") == data_hash:
            return lock_path
        raise PlanError(
            "An existing SAP lock differs from the current plan/data. Record an amendment "
            "and use --force only after explicit human review."
        )
    if lock_path.exists() and force:
        amendments = plan.get("amendments") or []
        latest = amendments[-1] if amendments else {}
        if not str(latest.get("reason", "")).strip():
            raise PlanError(
                "Overwriting an existing SAP lock requires a documented amendment with reason."
            )
        if confirm_no_outcome_peek == post_results_amendment:
            raise PlanError(
                "For an amended lock, declare exactly one of --confirm-no-outcome-peek "
                "or --post-results-amendment."
            )
    elif post_results_amendment:
        raise PlanError("--post-results-amendment is valid only with --force on an existing lock.")
    elif not confirm_no_outcome_peek:
        raise PlanError(
            "Refusing the first freeze without explicit confirmation that outcome results were "
            "not used to choose the plan. Pass --confirm-no-outcome-peek after human review."
        )
    lock = {
        "schema": SCHEMA,
        "locked_at": utc_now(),
        "plan_sha256": plan_hash,
        "dataset_sha256": data_hash,
        "analysis_level": plan["analysis_level"],
        "approved_by": approved_by.strip(),
        "statistician_approved_by": statistician_approved_by.strip(),
        "outcome_results_seen_before_lock": bool(post_results_amendment),
        "amendment": (plan.get("amendments") or [])[-1]
                     if post_results_amendment else None,
    }
    write_json(lock_path, lock)
    log_event(
        project, "stat_analysis_plan_frozen", "statistics_sap_lock",
        {
            "plan_sha256": plan_hash,
            "dataset_sha256": data_hash,
            "analysis_level": plan["analysis_level"],
            "approved_by": approved_by.strip(),
            "statistician_approved_by": statistician_approved_by.strip(),
            "outcome_results_seen_before_lock": bool(post_results_amendment),
            "amendment": (plan.get("amendments") or [])[-1]
                         if post_results_amendment else None,
        },
        (plan_path, lock_path),
    )
    return lock_path


def _load_locked_plan(project: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    root = analysis_root(project)
    plan_path = root / "02_sap" / "analysis_plan.json"
    plan = read_json(plan_path)
    lock = read_json(root / "02_sap" / "analysis_plan.lock.json")
    profile = read_json(root / "01_data_contract" / "data_profile.json")
    current_plan_hash = sha256_file(plan_path)
    if current_plan_hash != lock.get("plan_sha256"):
        raise PlanError(
            "SAP changed after freeze. Do not run. Record the amendment, obtain approval, "
            "and create a new lock."
        )
    if profile.get("dataset", {}).get("sha256") != lock.get("dataset_sha256"):
        raise PlanError("Data profile no longer matches the frozen SAP lock.")
    validate_plan(plan, profile)
    return plan, lock, profile


def _numeric_summary(series: Any) -> dict[str, Any]:
    x = pd.to_numeric(series, errors="coerce").dropna().astype(float)
    if x.empty:
        return {"n": 0}
    return {
        "n": int(x.size),
        "mean": float(x.mean()),
        "sd": float(x.std(ddof=1)) if x.size > 1 else None,
        "median": float(x.median()),
        "q1": float(x.quantile(0.25)),
        "q3": float(x.quantile(0.75)),
        "min": float(x.min()),
        "max": float(x.max()),
    }


def _run_descriptive(df: Any, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    columns = spec.get("columns") or []
    group = spec.get("group_column")
    output: dict[str, Any] = {"kind": "descriptive", "columns": {}, "group_column": group}
    frames: list[tuple[str, Any]]
    if group:
        frames = [(str(label), frame) for label, frame in df.groupby(group, dropna=False)]
    else:
        frames = [("overall", df)]
    for label, frame in frames:
        group_out: dict[str, Any] = {"row_n": int(len(frame)), "variables": {}}
        if len(frame) < threshold:
            group_out["suppressed"] = True
            output["columns"][label] = group_out
            continue
        for col in columns:
            s = frame[col]
            if pd.api.types.is_numeric_dtype(s):
                group_out["variables"][col] = _numeric_summary(s)
            else:
                counts = s.astype("string").fillna("<missing>").value_counts(dropna=False)
                group_out["variables"][col] = {
                    "n": int(s.notna().sum()),
                    "counts": {
                        str(k): (int(v) if int(v) >= threshold else f"<{threshold}")
                        for k, v in counts.items()
                    },
                }
        output["columns"][label] = group_out
    return output


def _two_group_order(values: list[Any], spec: dict[str, Any]) -> tuple[Any, Any]:
    if len(values) != 2:
        raise StatPipelineError(f"Two-group analysis requires exactly 2 groups; found {values!r}.")
    reference = spec.get("reference_group")
    comparison = spec.get("comparison_group")
    by_text = {str(v): v for v in values}
    if reference is not None or comparison is not None:
        if str(reference) not in by_text or str(comparison) not in by_text:
            raise PlanError(
                f"reference_group/comparison_group must match observed groups {list(by_text)}."
            )
        return by_text[str(comparison)], by_text[str(reference)]
    ordered = sorted(values, key=lambda x: str(x))
    return ordered[1], ordered[0]


def _run_mean_change(df: Any, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    baseline, followup, group = spec["baseline"], spec["followup"], spec["group_column"]
    work = df[[baseline, followup, group]].copy()
    work[baseline] = pd.to_numeric(work[baseline], errors="coerce")
    work[followup] = pd.to_numeric(work[followup], errors="coerce")
    work = work.dropna()
    work["__change"] = work[followup] - work[baseline]
    values = list(work[group].dropna().unique())
    comparison, reference = _two_group_order(values, spec)
    comp = work.loc[work[group] == comparison, "__change"].astype(float)
    ref = work.loc[work[group] == reference, "__change"].astype(float)
    if min(len(comp), len(ref)) < max(2, threshold):
        raise StatPipelineError(
            f"Each group needs at least {max(2, threshold)} complete observations; "
            f"found comparison={len(comp)}, reference={len(ref)}."
        )
    test = stats.ttest_ind(comp, ref, equal_var=False, nan_policy="omit")
    var_c, var_r = comp.var(ddof=1), ref.var(ddof=1)
    se = math.sqrt(var_c / len(comp) + var_r / len(ref))
    if not math.isfinite(se) or se == 0 or not math.isfinite(float(test.pvalue)):
        raise EscalationRequired(
            "Welch inference is undefined because the change scores have insufficient variance."
        )
    numerator = (var_c / len(comp) + var_r / len(ref)) ** 2
    denominator = ((var_c / len(comp)) ** 2 / (len(comp) - 1) +
                   (var_r / len(ref)) ** 2 / (len(ref) - 1))
    df_welch = numerator / denominator if denominator else float("inf")
    crit = stats.t.ppf(0.975, df_welch) if math.isfinite(df_welch) else 1.9599639845
    diff = float(comp.mean() - ref.mean())
    return {
        "kind": "mean_change",
        "change_definition": f"{followup} - {baseline}",
        "comparison_group": str(comparison),
        "reference_group": str(reference),
        "group_summaries": {
            str(comparison): _numeric_summary(comp),
            str(reference): _numeric_summary(ref),
        },
        "contrast": f"{comparison} - {reference}",
        "mean_difference": diff,
        "ci95": [diff - crit * se, diff + crit * se],
        "welch_t": float(test.statistic),
        "welch_df": float(df_welch),
        "p_value": float(test.pvalue),
        "complete_case_n": int(len(work)),
    }


def _coerce_binary(series: Any, column: str) -> Any:
    values = set(series.dropna().unique())
    if values.issubset({0, 1, False, True}):
        return series.astype(float)
    raise PlanError(f"Binary outcome {column!r} must be coded 0/1 or boolean; found {values!r}.")


def _run_binary_group(df: Any, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    outcome, group = spec["outcome"], spec["group_column"]
    work = df[[outcome, group]].dropna().copy()
    work[outcome] = _coerce_binary(work[outcome], outcome)
    values = list(work[group].dropna().unique())
    comparison, reference = _two_group_order(values, spec)
    rows: list[list[int]] = []
    summaries: dict[str, Any] = {}
    for label in (comparison, reference):
        s = work.loc[work[group] == label, outcome]
        event = int((s == 1).sum())
        non_event = int((s == 0).sum())
        if len(s) < threshold:
            raise StatPipelineError(
                f"Group {label!r} has n={len(s)}, below small-cell threshold {threshold}."
            )
        rows.append([event, non_event])
        summaries[str(label)] = {
            "n": int(len(s)), "events": event, "non_events": non_event,
            "risk": event / len(s),
        }
    table = np.asarray(rows, dtype=int)
    if (table.sum(axis=0) == 0).any():
        raise EscalationRequired(
            "Binary outcome has no variation; a group-comparison test is undefined."
        )
    chi2, chi_p, _, expected = stats.chi2_contingency(table, correction=False)
    if (expected < 5).any():
        _, p_value = stats.fisher_exact(table)
        method = "Fisher exact"
        statistic = None
    else:
        method = "Pearson chi-square"
        statistic = float(chi2)
        p_value = float(chi_p)
    risk_difference = summaries[str(comparison)]["risk"] - summaries[str(reference)]["risk"]
    n_comp = summaries[str(comparison)]["n"]
    n_ref = summaries[str(reference)]["n"]
    risk_comp = summaries[str(comparison)]["risk"]
    risk_ref = summaries[str(reference)]["risk"]
    rd_se = math.sqrt(
        risk_comp * (1 - risk_comp) / n_comp + risk_ref * (1 - risk_ref) / n_ref
    )
    rd_ci = [max(-1.0, risk_difference - 1.9599639845 * rd_se),
             min(1.0, risk_difference + 1.9599639845 * rd_se)]

    a, b = rows[0]
    c, d = rows[1]
    corrected = any(cell == 0 for cell in (a, b, c, d))
    aa, bb, cc, dd = ((cell + 0.5 for cell in (a, b, c, d))
                      if corrected else (float(a), float(b), float(c), float(d)))
    odds_ratio = aa * dd / (bb * cc)
    log_or_se = math.sqrt(1 / aa + 1 / bb + 1 / cc + 1 / dd)
    log_or = math.log(odds_ratio)
    or_ci = [math.exp(log_or - 1.9599639845 * log_or_se),
             math.exp(log_or + 1.9599639845 * log_or_se)]
    return {
        "kind": "binary_group",
        "outcome": outcome,
        "comparison_group": str(comparison),
        "reference_group": str(reference),
        "group_summaries": summaries,
        "risk_difference": risk_difference,
        "risk_difference_ci95": rd_ci,
        "odds_ratio": odds_ratio,
        "odds_ratio_ci95": or_ci,
        "odds_ratio_method": (
            "Haldane-Anscombe corrected log CI" if corrected else "Woolf log CI"
        ),
        "test": method,
        "statistic": statistic,
        "p_value": p_value,
        "expected_min": float(expected.min()),
        "complete_case_n": int(len(work)),
    }


def _regression_frame(df: Any, outcome: str, predictors: list[str],
                      threshold: int) -> tuple[Any, Any]:
    work = df[[outcome, *predictors]].copy()
    for col in [outcome, *predictors]:
        work[col] = pd.to_numeric(work[col], errors="coerce")
    work = work.dropna()
    minimum = max(threshold, len(predictors) + 3)
    if len(work) < minimum:
        raise StatPipelineError(
            f"Regression has n={len(work)} complete cases; minimum for this runner is {minimum}."
        )
    x = sm.add_constant(work[predictors], has_constant="add")
    return work, x


def _coefficient_payload(model: Any) -> dict[str, Any]:
    ci = model.conf_int(alpha=0.05)
    return {
        str(name): {
            "estimate": float(model.params[name]),
            "se": float(model.bse[name]),
            "ci95": [float(ci.loc[name, 0]), float(ci.loc[name, 1])],
            "p_value": float(model.pvalues[name]),
        }
        for name in model.params.index
    }


def _run_linear_regression(df: Any, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    outcome, predictors = spec["outcome"], list(spec["predictors"])
    work, x = _regression_frame(df, outcome, predictors, threshold)
    model = sm.OLS(work[outcome], x).fit()
    return {
        "kind": "linear_regression",
        "outcome": outcome,
        "predictors": predictors,
        "complete_case_n": int(model.nobs),
        "r_squared": float(model.rsquared),
        "adjusted_r_squared": float(model.rsquared_adj),
        "coefficients": _coefficient_payload(model),
        "diagnostic_note": "Inspect residual plots and influence statistics before interpretation.",
    }


def _run_logistic_regression(df: Any, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    outcome, predictors = spec["outcome"], list(spec["predictors"])
    work, x = _regression_frame(df, outcome, predictors, threshold)
    work[outcome] = _coerce_binary(work[outcome], outcome)
    if min(int((work[outcome] == 1).sum()), int((work[outcome] == 0).sum())) < threshold:
        raise StatPipelineError(
            "Logistic regression event/non-event count is below the small-cell threshold."
        )
    try:
        model = sm.Logit(work[outcome], x).fit(disp=False, maxiter=200)
    except Exception as exc:  # statsmodels exposes several model-specific errors
        raise EscalationRequired(
            f"Logistic model did not fit reliably ({type(exc).__name__}: {exc}); "
            "inspect separation/sparsity with a statistician."
        ) from exc
    coeff = _coefficient_payload(model)
    for item in coeff.values():
        item["odds_ratio"] = math.exp(item["estimate"])
        item["or_ci95"] = [math.exp(item["ci95"][0]), math.exp(item["ci95"][1])]
    return {
        "kind": "logistic_regression",
        "outcome": outcome,
        "predictors": predictors,
        "complete_case_n": int(model.nobs),
        "converged": bool(model.mle_retvals.get("converged")),
        "pseudo_r_squared": float(model.prsquared),
        "coefficients": coeff,
        "diagnostic_note": "Check calibration, discrimination, influential observations, and overfitting.",
    }


def compute_results(df: Any, plan: dict[str, Any], threshold: int) -> list[dict[str, Any]]:
    runners = {
        "descriptive": _run_descriptive,
        "mean_change": _run_mean_change,
        "binary_group": _run_binary_group,
        "linear_regression": _run_linear_regression,
        "logistic_regression": _run_logistic_regression,
    }
    results: list[dict[str, Any]] = []
    for spec in plan["analyses"]:
        kind = spec["kind"]
        if kind not in runners:
            raise EscalationRequired(f"No deterministic V1 runner for analysis kind {kind!r}.")
        result = runners[kind](df, spec, threshold)
        result["analysis_id"] = spec["analysis_id"]
        result["label"] = spec.get("label", "")
        results.append(_json_sanitize(result))
    return results


def _build_payload(data_hash: str, plan_hash: str, plan: dict[str, Any],
                   results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "dataset_sha256": data_hash,
        "plan_sha256": plan_hash,
        "runner_sha256": sha256_file(Path(__file__).resolve()),
        "analysis_level": plan["analysis_level"],
        "software": _software_versions(),
        "analyses": results,
    }


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "NA"
    if isinstance(value, (int, str)):
        return str(value)
    return f"{float(value):.{digits}f}"


def render_results_stub(payload: dict[str, Any]) -> str:
    lines = [
        "# Statistical Results Stub",
        "",
        "> Deterministic output. Clinical interpretation and publication wording require human review.",
        "",
    ]
    for result in payload["analyses"]:
        lines.extend([f"## {result['analysis_id']}: {result.get('label') or result['kind']}", ""])
        kind = result["kind"]
        if kind == "mean_change":
            lo, hi = result["ci95"]
            lines.append(
                f"The prespecified change contrast ({result['contrast']}) was "
                f"{_fmt(result['mean_difference'])} (95% CI {_fmt(lo)} to {_fmt(hi)}; "
                f"Welch p={_fmt(result['p_value'], 4)})."
            )
        elif kind == "binary_group":
            lines.append(
                f"The risk difference ({result['comparison_group']} - {result['reference_group']}) "
                f"was {_fmt(result['risk_difference'])}; {result['test']} p="
                f"{_fmt(result['p_value'], 4)}."
            )
        elif kind in {"linear_regression", "logistic_regression"}:
            lines.append(f"Complete-case n={result['complete_case_n']}. Coefficients:")
            lines.append("")
            lines.append("| Term | Estimate | 95% CI | p |")
            lines.append("|---|---:|---:|---:|")
            for term, item in result["coefficients"].items():
                lines.append(
                    f"| {term} | {_fmt(item['estimate'])} | {_fmt(item['ci95'][0])} to "
                    f"{_fmt(item['ci95'][1])} | {_fmt(item['p_value'], 4)} |"
                )
        else:
            lines.append("Descriptive summaries are available in results.json and tables artifacts.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_analysis(project_dir: Path | str, data_path: Path | str) -> Path:
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    plan, lock, _ = _load_locked_plan(project)
    if plan["analysis_level"] == "L3" and not lock.get("statistician_approved_by"):
        raise EscalationRequired("L3 analysis lock lacks statistician approval.")
    df, data_hash = _read_csv_checked(project, Path(data_path))
    if data_hash != lock["dataset_sha256"]:
        raise PlanError("Input dataset hash does not match the profiled/frozen dataset.")
    threshold = int(_load_intake(project).get("small_cell_threshold", 5))
    results = compute_results(df, plan, threshold)
    payload = _build_payload(data_hash, lock["plan_sha256"], plan, results)
    out = {
        "schema": SCHEMA,
        "generated_at": utc_now(),
        "payload_sha256": sha256_json(payload),
        "payload": payload,
    }
    results_path = write_json(root / "04_results" / "results.json", out)
    for result in results:
        write_json(root / "04_results" / "tables" / f"{result['analysis_id']}.json", result)
    stub_path = root / "04_results" / "results_stub.md"
    stub_path.write_text(render_results_stub(payload), encoding="utf-8")
    log_event(
        project, "stat_analysis_run", "statistics_execution",
        {
            "dataset_sha256": data_hash,
            "plan_sha256": lock["plan_sha256"],
            "payload_sha256": out["payload_sha256"],
            "analysis_ids": [r["analysis_id"] for r in results],
            "software": payload["software"],
        },
        (results_path, stub_path),
    )
    return results_path


def _result_integrity_issues(payload: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    for item in payload.get("analyses", []):
        aid = item.get("analysis_id", "<unknown>")
        p = item.get("p_value")
        if p is not None and not 0 <= float(p) <= 1:
            issues.append(f"{aid}: p-value outside [0,1]")
        if item.get("kind") == "mean_change":
            ci = item.get("ci95") or []
            diff = item.get("mean_difference")
            if len(ci) != 2 or diff is None or not ci[0] <= diff <= ci[1]:
                issues.append(f"{aid}: mean difference is not inside its 95% CI")
        if item.get("kind") == "binary_group":
            rd = item.get("risk_difference")
            rd_ci = item.get("risk_difference_ci95") or []
            odds_ratio = item.get("odds_ratio")
            or_ci = item.get("odds_ratio_ci95") or []
            if len(rd_ci) != 2 or rd is None or not rd_ci[0] <= rd <= rd_ci[1]:
                issues.append(f"{aid}: risk difference is not inside its 95% CI")
            if (len(or_ci) != 2 or odds_ratio is None or
                    not or_ci[0] <= odds_ratio <= or_ci[1]):
                issues.append(f"{aid}: odds ratio is not inside its 95% CI")
        if item.get("kind") in {"linear_regression", "logistic_regression"}:
            for term, coeff in item.get("coefficients", {}).items():
                ci = coeff.get("ci95") or []
                est = coeff.get("estimate")
                if len(ci) != 2 or est is None or not ci[0] <= est <= ci[1]:
                    issues.append(f"{aid}/{term}: estimate is not inside its 95% CI")
    return issues


def validate_run(project_dir: Path | str, data_path: Path | str) -> Path:
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    plan, lock, _ = _load_locked_plan(project)
    saved = read_json(root / "04_results" / "results.json")
    df, data_hash = _read_csv_checked(project, Path(data_path))
    if data_hash != lock["dataset_sha256"]:
        raise PlanError("Validation dataset hash does not match the SAP lock.")
    threshold = int(_load_intake(project).get("small_cell_threshold", 5))
    rerun_results = compute_results(df, plan, threshold)
    rerun_payload = _build_payload(data_hash, lock["plan_sha256"], plan, rerun_results)
    rerun_hash = sha256_json(rerun_payload)
    issues = _result_integrity_issues(rerun_payload)
    if rerun_hash != saved.get("payload_sha256"):
        issues.append("fresh rerun payload does not match saved results payload")
    verdict = "PASS" if not issues else "FAIL"
    report = {
        "schema": SCHEMA,
        "validated_at": utc_now(),
        "verdict": verdict,
        "saved_payload_sha256": saved.get("payload_sha256"),
        "rerun_payload_sha256": rerun_hash,
        "dataset_sha256": data_hash,
        "plan_sha256": lock["plan_sha256"],
        "issues": issues,
    }
    out_path = write_json(root / "05_validation" / "validation.json", report)
    md_path = root / "05_validation" / "validation.md"
    md_lines = [
        "# Statistical Analysis Validation",
        "",
        f"- Verdict: **{verdict}**",
        f"- Dataset: `{data_hash}`",
        f"- SAP: `{lock['plan_sha256']}`",
        f"- Fresh rerun matches saved payload: **{rerun_hash == saved.get('payload_sha256')}**",
        "",
        "## Issues",
        "",
    ]
    md_lines.extend([f"- {issue}" for issue in issues] or ["- None detected."])
    md_lines.extend([
        "",
        "## Human review still required",
        "",
        "- Confirm clinical meaning and direction of every effect.",
        "- Confirm model assumptions and prespecified missing-data strategy.",
        "- Confirm Methods/Results wording against the locked SAP and tables.",
    ])
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    log_event(
        project, "stat_analysis_validated", "statistics_reproducibility_check",
        {"verdict": verdict, "rerun_payload_sha256": rerun_hash, "issues": issues},
        (out_path, md_path),
    )
    if verdict != "PASS":
        raise StatPipelineError("Statistical validation failed: " + "; ".join(issues))
    return out_path


def _manifest_artifacts(root: Path) -> list[dict[str, str]]:
    artifacts: list[dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in {"raw", "data.local"} for part in rel.parts):
            continue
        if rel.as_posix() == "06_reproducibility/manifest.json":
            continue
        artifacts.append({"path": rel.as_posix(), "sha256": sha256_file(path)})
    return artifacts


def package_results(project_dir: Path | str) -> Path:
    require_dependencies()
    project = Path(project_dir).resolve()
    root = ensure_layout(project)
    validation = read_json(root / "05_validation" / "validation.json")
    if validation.get("verdict") != "PASS":
        raise StatPipelineError("Cannot package: validation verdict is not PASS.")
    results = read_json(root / "04_results" / "results.json")
    lock = read_json(root / "02_sap" / "analysis_plan.lock.json")
    report_path = root / "06_reproducibility" / "statistical_report.md"
    report_path.write_text(
        "# Statistical Analysis Report\n\n"
        f"- Project: {project.name}\n"
        f"- Analysis level: {results['payload']['analysis_level']}\n"
        f"- Dataset hash: `{results['payload']['dataset_sha256']}`\n"
        f"- Frozen SAP hash: `{results['payload']['plan_sha256']}`\n"
        f"- Human SAP approver: {lock.get('approved_by')}\n"
        f"- Reproducibility validation: **{validation['verdict']}**\n\n"
        + render_results_stub(results["payload"])
        + "\n## Boundaries\n\n"
          "- This report does not replace investigator or statistician judgment.\n"
          "- Statistical significance is not clinical significance.\n"
          "- IRB, consent, deidentification, and institutional data policy remain human responsibilities.\n",
        encoding="utf-8",
    )
    manifest_path = root / "06_reproducibility" / "manifest.json"
    manifest = {
        "schema": SCHEMA,
        "packaged_at": utc_now(),
        "project_id": project.name,
        "dataset_sha256": results["payload"]["dataset_sha256"],
        "plan_sha256": results["payload"]["plan_sha256"],
        "results_payload_sha256": results["payload_sha256"],
        "runner_sha256": results["payload"]["runner_sha256"],
        "validation_verdict": validation["verdict"],
        "software": results["payload"]["software"],
        "raw_data_included": False,
        "artifacts": [],
    }
    write_json(manifest_path, manifest)
    manifest["artifacts"] = _manifest_artifacts(root)
    if not MANIFEST_SCHEMA.exists():
        raise StatPipelineError(f"Manifest schema is missing: {MANIFEST_SCHEMA}")
    try:
        jsonschema.validate(manifest, read_json(MANIFEST_SCHEMA))
    except jsonschema.ValidationError as exc:
        raise StatPipelineError(f"Reproducibility manifest schema error: {exc.message}") from exc
    write_json(manifest_path, manifest)
    log_event(
        project, "stat_analysis_packaged", "statistics_handoff",
        {
            "results_payload_sha256": results["payload_sha256"],
            "validation_verdict": validation["verdict"],
            "raw_data_included": False,
        },
        (report_path, manifest_path),
    )
    return manifest_path


def status(project_dir: Path | str) -> dict[str, Any]:
    root = analysis_root(Path(project_dir).resolve())
    checks = {
        "initialized": root.joinpath("00_intake", "intake.json").exists(),
        "profiled": root.joinpath("01_data_contract", "data_profile.json").exists(),
        "sap_frozen": root.joinpath("02_sap", "analysis_plan.lock.json").exists(),
        "analysis_run": root.joinpath("04_results", "results.json").exists(),
        "validated": root.joinpath("05_validation", "validation.json").exists(),
        "packaged": root.joinpath("06_reproducibility", "manifest.json").exists(),
    }
    order = [
        ("initialized", "init"), ("profiled", "profile"),
        ("sap_frozen", "freeze"), ("analysis_run", "run"),
        ("validated", "validate"), ("packaged", "package"),
    ]
    next_action = next((action for key, action in order if not checks[key]), "complete")
    return {"schema": SCHEMA, "analysis_root": str(root), "checks": checks,
            "next_action": next_action}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Deterministic, privacy-first medical-statistics pipeline (HITL)"
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create intake, layout, and a draft SAP")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--study-design", required=True)
    p.add_argument("--analysis-level", choices=("L1", "L2", "L3"), required=True)
    p.add_argument("--data-policy", choices=("local_only", "synthetic"), required=True)
    p.add_argument("--primary-outcome", default="")
    p.add_argument("--group-column", default="")
    p.add_argument("--id-column", default="")
    p.add_argument("--population", default="")
    p.add_argument("--small-cell-threshold", type=int, default=5)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("profile", help="locally profile a CSV without saving rows")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--id-column", default="")

    p = sub.add_parser("freeze", help="validate and human-lock the SAP")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--approved-by", required=True)
    p.add_argument("--statistician-approved-by", default="")
    p.add_argument(
        "--confirm-no-outcome-peek", action="store_true",
        help="confirm the SAP was chosen without using outcome results",
    )
    p.add_argument(
        "--post-results-amendment", action="store_true",
        help="declare a documented SAP amendment made after results were seen (requires --force)",
    )
    p.add_argument("--force", action="store_true")

    for name, help_text in (
        ("run", "execute the frozen SAP"),
        ("validate", "fresh-rerun and integrity-check results"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--project-dir", required=True)
        p.add_argument("--data", required=True)

    p = sub.add_parser("package", help="create a reproducibility manifest and report")
    p.add_argument("--project-dir", required=True)
    p = sub.add_parser("status", help="show completed stages and the next action")
    p.add_argument("--project-dir", required=True)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            result = init_analysis(
                args.project_dir,
                question=args.question,
                study_design=args.study_design,
                analysis_level=args.analysis_level,
                data_policy=args.data_policy,
                primary_outcome=args.primary_outcome,
                group_column=args.group_column,
                id_column=args.id_column,
                population=args.population,
                small_cell_threshold=args.small_cell_threshold,
                force=args.force,
            )
            shown: Any = {k: str(v) for k, v in result.items()}
        elif args.command == "profile":
            shown = str(profile_data(args.project_dir, args.data, id_column=args.id_column))
        elif args.command == "freeze":
            shown = str(freeze_plan(
                args.project_dir, approved_by=args.approved_by,
                statistician_approved_by=args.statistician_approved_by,
                confirm_no_outcome_peek=args.confirm_no_outcome_peek,
                post_results_amendment=args.post_results_amendment,
                force=args.force,
            ))
        elif args.command == "run":
            shown = str(run_analysis(args.project_dir, args.data))
        elif args.command == "validate":
            shown = str(validate_run(args.project_dir, args.data))
        elif args.command == "package":
            shown = str(package_results(args.project_dir))
        else:
            shown = status(args.project_dir)
        print(json.dumps(shown, ensure_ascii=False, indent=2))
        return 0
    except StatPipelineError as exc:
        print(f"[stat-pipeline] ERROR: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
