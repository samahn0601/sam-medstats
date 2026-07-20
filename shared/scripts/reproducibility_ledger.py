"""
Sam AI — Reproducibility Artifact Ledger (RAL)

Records the methodological exhaust that reviewers ask for later: exact search
strings, inclusion/exclusion decisions, representative prompts, model snapshots,
and provenance of external tools. This is intentionally separate from the
claim-evidence ledger: claim ledgers bind assertions to sources, while RAL
binds workflow steps to reproducibility artifacts.

Security invariant: this module never records secret-looking values. Payloads
are recursively redacted before they are written to disk.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA = "sam-ai/reproducibility-ledger/v1.0"
DEFAULT_LEDGER_NAME = "reproducibility_ledger.jsonl"

_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|token|password|credential|oauth|bearer)",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|"
    r"ant-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{16,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"eyJ[A-Za-z0-9_=-]{20,}\.[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_=-]{10,}|"
    r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+)"
)
_PHI_VALUE_RE = re.compile(
    r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"
    r"\b(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{2,4}\)?[-.\s]?)\d{3,4}[-.\s]?\d{4}\b|"
    r"\b(?:MRN|medical record number|patient id|patient_id)\s*[:#]?\s*[A-Za-z0-9-]{4,}\b|"
    r"\b\d{6}-\d{7}\b)"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_ledger_path(project_dir: Path | str) -> Path:
    project_dir = Path(project_dir)
    return project_dir / "meta" / DEFAULT_LEDGER_NAME


def ensure_ledger(project_dir: Path | str, *,
                  project_id: str = "",
                  pipeline_mode: str = "") -> Path:
    """Create an empty meta/reproducibility_ledger.jsonl file with an opening
    `init` event if it does not yet exist. Idempotent.
    """
    ledger_path = default_ledger_path(project_dir)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    if not ledger_path.exists():
        ledger_path.touch()
        append_event(
            ledger_path,
            project_id=project_id or Path(project_dir).name,
            event_type="init",
            actor="orchestrator",
            purpose="ledger_initialized",
            payload={
                "pipeline_mode": pipeline_mode,
                "schema": SCHEMA,
                "created_at": utc_now(),
            },
        )
    return ledger_path


def _hash_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def redact(value: Any) -> Any:
    """Recursively redact secret-looking keys and values."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _SECRET_KEY_RE.search(str(k)):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        value = _SECRET_VALUE_RE.sub("[REDACTED_SECRET]", value)
        return _PHI_VALUE_RE.sub("[REDACTED_PHI]", value)
    return value


def append_event(ledger_path: Path | str, *,
                 project_id: str,
                 event_type: str,
                 actor: str,
                 payload: dict[str, Any],
                 source_tool: str = "",
                 model: str = "",
                 purpose: str = "",
                 related_artifacts: list[str] | None = None) -> dict:
    """Append one JSONL ledger event and return the sanitized record."""
    ledger_path = Path(ledger_path)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    clean_payload = redact(payload)
    record = {
        "schema": SCHEMA,
        "recorded_at": utc_now(),
        "project_id": project_id,
        "event_type": event_type,
        "actor": actor,
        "source_tool": source_tool,
        "model": model,
        "purpose": purpose,
        "related_artifacts": related_artifacts or [],
        "payload": clean_payload,
        "payload_hash": _hash_text(json.dumps(clean_payload, sort_keys=True,
                                              ensure_ascii=False)),
        "redaction_note": (
            "Secrets and common PHI patterns are best-effort redacted. "
            "Do not log raw patient traces or credentials."
        ),
    }
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def log_search(ledger_path: Path | str, *,
               project_id: str,
               query: str,
               database: str,
               filters: dict[str, Any] | None = None,
               result_count: int | None = None,
               inclusion_rule: str = "",
               exclusion_rule: str = "",
               actor: str = "sam-ai",
               source_tool: str = "",
               reconstructed: bool = False,
               category: str = "") -> dict:
    payload: dict[str, Any] = {
        "database": database,
        "query": query,
        "filters": filters or {},
        "result_count": result_count,
        "inclusion_rule": inclusion_rule,
        "exclusion_rule": exclusion_rule,
    }
    if category:
        payload["category"] = category
    if reconstructed:
        payload["reconstructed"] = True
    return append_event(
        ledger_path,
        project_id=project_id,
        event_type="search",
        actor=actor,
        source_tool=source_tool or database,
        purpose="literature_discovery",
        payload=payload,
    )


def log_prompt(ledger_path: Path | str, *,
               project_id: str,
               prompt_name: str,
               prompt_text: str,
               model: str,
               task: str,
               actor: str = "sam-ai",
               response_artifact: str = "",
               reconstructed: bool = False) -> dict:
    payload = {
        "prompt_name": prompt_name,
        "prompt_text": prompt_text,
        "prompt_hash": _hash_text(prompt_text),
        "response_artifact": response_artifact,
    }
    if reconstructed:
        payload["reconstructed"] = True
    return append_event(
        ledger_path,
        project_id=project_id,
        event_type="prompt",
        actor=actor,
        model=model,
        purpose=task,
        related_artifacts=[response_artifact] if response_artifact else [],
        payload=payload,
    )


def log_model_call(ledger_path: Path | str, *,
                   project_id: str,
                   model: str,
                   system_prompt: str,
                   user_prompt: str,
                   task: str,
                   response_text: str = "",
                   response_metadata: dict | None = None,
                   provider: str = "",
                   actor: str = "sam-ai",
                   response_artifact: str = "",
                   reconstructed: bool = False) -> dict:
    """Record a full LLM API call (system + user prompt + response metadata).

    Captures everything reviewers typically demand: exact model snapshot
    (response_metadata['id']/['model']), token usage, system + user
    prompt text with hashes, and a pointer to the saved response artifact.

    Response text is hashed (not stored verbatim) unless caller stores it
    separately as a response_artifact file.
    """
    payload: dict[str, Any] = {
        "provider": provider,
        "system_prompt": system_prompt,
        "system_prompt_hash": _hash_text(system_prompt or ""),
        "user_prompt": user_prompt,
        "user_prompt_hash": _hash_text(user_prompt or ""),
        "response_hash": _hash_text(response_text or ""),
        "response_artifact": response_artifact,
        "response_metadata": response_metadata or {},
    }
    if reconstructed:
        payload["reconstructed"] = True
    return append_event(
        ledger_path,
        project_id=project_id,
        event_type="model_call",
        actor=actor,
        model=model,
        purpose=task,
        source_tool=provider,
        related_artifacts=[response_artifact] if response_artifact else [],
        payload=payload,
    )




def log_selection_flow(ledger_path: Path | str, *,
                       project_id: str,
                       stage: str,
                       candidates_seen: int,
                       candidates_included: int,
                       candidates_excluded: int,
                       inclusion_criteria: list[str],
                       exclusion_criteria: list[str],
                       actor: str = "sam-ai",
                       source_artifact: str = "") -> dict:
    return append_event(
        ledger_path,
        project_id=project_id,
        event_type="selection_flow",
        actor=actor,
        purpose=stage,
        related_artifacts=[source_artifact] if source_artifact else [],
        payload={
            "stage": stage,
            "candidates_seen": candidates_seen,
            "candidates_included": candidates_included,
            "candidates_excluded": candidates_excluded,
            "inclusion_criteria": inclusion_criteria,
            "exclusion_criteria": exclusion_criteria,
        },
    )


def load_events(ledger_path: Path | str) -> list[dict]:
    ledger_path = Path(ledger_path)
    if not ledger_path.exists():
        return []
    events = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def summarize(ledger_path: Path | str) -> dict:
    events = load_events(ledger_path)
    by_type: dict[str, int] = {}
    by_model: dict[str, int] = {}
    reconstructed_count = 0
    for e in events:
        by_type[e["event_type"]] = by_type.get(e["event_type"], 0) + 1
        if e.get("model"):
            by_model[e["model"]] = by_model.get(e["model"], 0) + 1
        payload = e.get("payload") or {}
        if isinstance(payload, dict) and payload.get("reconstructed"):
            reconstructed_count += 1
    return {
        "schema": SCHEMA,
        "ledger_path": str(ledger_path),
        "event_count": len(events),
        "by_type": by_type,
        "by_model": by_model,
        "reconstructed_events": reconstructed_count,
        "has_search_strings": by_type.get("search", 0) > 0,
        "has_representative_prompts": (
            by_type.get("prompt", 0) > 0 or by_type.get("model_call", 0) > 0
        ),
        "has_model_calls": by_type.get("model_call", 0) > 0,
        "has_selection_flow": by_type.get("selection_flow", 0) > 0,
    }


def render_prisma_md(ledger_path: Path | str, *, project_id: str = "") -> str:
    """PRISMA-2020-style flow summary rendered from ledger events (2026-07-12,
    컨설팅 lit-scout 산출물용 — 파이프라인/R&R에서도 재사용 가능).

    Fail-closed rendering rules:
    - ``search`` events with ``result_count=None`` render as "미기록" — never 0
      (an unrecorded count is an honest gap, not a zero).
    - No ``selection_flow`` event at all -> "선정 흐름 미기록 — PRISMA 요약 불가"
      (no fabricated flow numbers).
    - Fixed caveat: this summarizes ALGORITHMIC screening; it does not replace
      a formal systematic review's dual independent human screening.
    """
    events = load_events(ledger_path)
    searches = [e for e in events if e.get("event_type") == "search"]
    flows = [e for e in events if e.get("event_type") == "selection_flow"]

    lines = ["# PRISMA-style 선정 흐름 요약",
             "",
             f"- ledger: `{Path(ledger_path).name}`"
             + (f"  ·  project: {project_id}" if project_id else ""),
             ""]

    # --- Identified, per database ---
    lines.append("## Identification (검색 단계)")
    lines.append("")
    if not searches:
        lines.append("(검색 이벤트 미기록)")
    else:
        per_db: dict[str, dict] = {}
        for e in searches:
            payload = e.get("payload", {}) or {}
            db = payload.get("database") or "(unknown)"
            slot = per_db.setdefault(db, {"queries": 0, "count": 0,
                                          "unrecorded": 0})
            slot["queries"] += 1
            rc = payload.get("result_count")
            if rc is None:
                slot["unrecorded"] += 1
            else:
                slot["count"] += int(rc)
        lines.append("| Database | 검색식 수 | Identified (합산) |")
        lines.append("|---|---|---|")
        for db, slot in sorted(per_db.items()):
            if slot["unrecorded"] and not slot["count"]:
                shown = "미기록"
            elif slot["unrecorded"]:
                shown = f"{slot['count']}+ (일부 미기록)"
            else:
                shown = str(slot["count"])
            lines.append(f"| {db} | {slot['queries']} | {shown} |")
    lines.append("")

    # --- Screening / Included, from the LAST selection_flow ---
    lines.append("## Screening → Included (선정 단계)")
    lines.append("")
    if not flows:
        lines.append("**선정 흐름 미기록 — PRISMA 요약 불가.** "
                     "(`log_selection_flow`가 기록된 뒤 다시 렌더하세요.)")
    else:
        payload = flows[-1].get("payload", {}) or {}
        lines += [
            f"- 검토 대상(candidates_seen): {payload.get('candidates_seen')}",
            f"- 포함(candidates_included): {payload.get('candidates_included')}",
            f"- 제외(candidates_excluded): {payload.get('candidates_excluded')}",
            f"- 단계(stage): {payload.get('stage', '')}",
            "",
            "### 포함 기준 (기록 그대로)",
        ]
        lines += [f"- {c}" for c in (payload.get("inclusion_criteria") or [])] or ["- (미기록)"]
        lines.append("")
        lines.append("### 제외 기준 (기록 그대로)")
        lines += [f"- {c}" for c in (payload.get("exclusion_criteria") or [])] or ["- (미기록)"]
    lines += [
        "",
        "---",
        "> ⚠️ 본 요약은 **알고리즘 스크리닝**의 기록이다. 정식 systematic review가",
        "> 요구하는 2인 독립 인간 스크리닝의 PRISMA 흐름도를 대체하지 않는다.",
        "",
    ]
    return "\n".join(lines)


def _main() -> int:
    ap = argparse.ArgumentParser(description="Sam AI — Reproducibility Artifact Ledger")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="Append a search-string event")
    s.add_argument("--ledger", required=True)
    s.add_argument("--project-id", required=True)
    s.add_argument("--database", required=True)
    s.add_argument("--query", required=True)
    s.add_argument("--result-count", type=int, default=None)
    s.add_argument("--inclusion-rule", default="")
    s.add_argument("--exclusion-rule", default="")

    p = sub.add_parser("prompt", help="Append a representative prompt event")
    p.add_argument("--ledger", required=True)
    p.add_argument("--project-id", required=True)
    p.add_argument("--prompt-name", required=True)
    p.add_argument("--prompt-file", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--response-artifact", default="")

    sm = sub.add_parser("summary", help="Summarize a ledger")
    sm.add_argument("--ledger", required=True)

    pr = sub.add_parser("prisma", help="Render PRISMA-style flow markdown")
    pr.add_argument("--ledger", required=True)
    pr.add_argument("--project-id", default="")
    pr.add_argument("--out", default=None, help="write to file (default stdout)")

    args = ap.parse_args()
    if args.cmd == "search":
        rec = log_search(
            args.ledger,
            project_id=args.project_id,
            database=args.database,
            query=args.query,
            result_count=args.result_count,
            inclusion_rule=args.inclusion_rule,
            exclusion_rule=args.exclusion_rule,
        )
        print(json.dumps(rec, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "prompt":
        prompt_text = Path(args.prompt_file).read_text(encoding="utf-8")
        rec = log_prompt(
            args.ledger,
            project_id=args.project_id,
            prompt_name=args.prompt_name,
            prompt_text=prompt_text,
            model=args.model,
            task=args.task,
            response_artifact=args.response_artifact,
        )
        print(json.dumps(rec, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "summary":
        print(json.dumps(summarize(args.ledger), indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "prisma":
        md = render_prisma_md(args.ledger, project_id=args.project_id)
        if args.out:
            Path(args.out).write_text(md, encoding="utf-8")
            print(f"[ledger] prisma flow written: {args.out}")
        else:
            print(md)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
