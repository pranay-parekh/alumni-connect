"""Offline benchmark comparing Gemini Decisions API (`decisions_recommend`)
against the existing weighted, keyword-search, and token-overlap rankers.

Read-only with respect to alumni.db and existing evaluation outputs:
- Connects to alumni.db via SQLite read-only URI (`mode=ro`) via common.load_pool().
- Never modifies evaluation/output/results/*; live runs write timestamped reports
  under evaluation/output/decisions_proto/<timestamp>/.
- Defaults to --mode rerank --dry-run (zero network calls, zero relabeling).

Usage:
    python evaluation/eval_decisions.py --dry-run
    python evaluation/eval_decisions.py --mode hybrid --dry-run
    python evaluation/eval_decisions.py --mode hybrid --live --tpm-limit 42000
    python evaluation/eval_decisions.py --mode full-pool --dry-run
    python evaluation/eval_decisions.py --mode rerank --live
    python evaluation/eval_decisions.py --mode full-pool --live --no-reasons
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import sys
import time
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import common as C  # noqa: E402

DEFAULT_LABEL_FILES = [
    os.path.join(C.OUT_DIR, "labels_pranay.csv"),
    os.path.join(C.OUT_DIR, "labels_adipta.csv"),
    os.path.join(C.OUT_DIR, "labels_pathikrit.csv"),
]
DEFAULT_STUDENTS_FILE = os.path.join(HERE, "students_eval.csv")
DEFAULT_OUT_BASE = os.path.join(C.OUT_DIR, "decisions_proto")

BASELINE_METHODS = ("recommender", "token_overlap", "keyword_search")
ALL_METHODS = ("recommender", "token_overlap", "keyword_search", "decisions", "decisions_hybrid")
METHOD_DISPLAY = {
    "recommender": "Weighted recommender",
    "token_overlap": "Token-overlap baseline",
    "keyword_search": "Keyword search (app today)",
    "decisions": "Gemini Decisions API",
    "decisions_hybrid": "Gemini Decisions (hybrid)",
}

PAID_INPUT_USD_PER_MTOK = 0.10


def read_labels(path: str) -> dict[tuple[str, int], int]:
    """Read a filled label sheet CSV into {(student_id, candidate_id): 0|1|2}."""
    out: dict[tuple[str, int], int] = {}
    with open(path, newline="", encoding="utf-8") as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            raw = (row.get("label") or "").strip()
            if raw == "":
                continue
            if raw not in {"0", "1", "2"}:
                raise SystemExit(
                    f"{path}, line {line_no}: label must be 0, 1, or 2 (got '{raw}')"
                )
            out[(row["student_id"].strip(), int(row["candidate_id"]))] = int(raw)
    return out


def build_consensus(
    label_paths: list[str],
    min_raters: int = 2,
) -> tuple[dict[str, dict[int, float]], int, int]:
    """Compute mean human gain (0..2) per (student_id, candidate_id) with >= min_raters."""
    sets = [read_labels(p) for p in label_paths]
    all_keys = set().union(*[set(s) for s in sets]) if sets else set()
    per_student: dict[str, dict[int, float]] = {}
    kept = 0
    dropped = 0
    for sid, cid in sorted(all_keys):
        vals = [s[(sid, cid)] for s in sets if (sid, cid) in s]
        if len(vals) >= min_raters:
            per_student.setdefault(sid, {})[cid] = sum(vals) / len(vals)
            kept += 1
        else:
            dropped += 1
    return per_student, kept, dropped


def dcg(gains: list[float]) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(gains))


def mrr(ranked: list[int], gain_map: dict[int, float], rel_threshold: float = 1.0) -> float:
    for idx, cid in enumerate(ranked, start=1):
        if gain_map.get(cid, 0.0) >= rel_threshold:
            return 1.0 / idx
    return 0.0


def compute_metrics(
    ranked: list[int],
    gain_map: dict[int, float],
    k: int = 5,
    rel_threshold: float = 1.0,
) -> dict[str, float]:
    """Compute P@k, nDCG@k, MRR, and unlabeled share in top-k."""
    top = ranked[:k]
    gains = [gain_map.get(cid, 0.0) for cid in top]
    relevant = [1 if g >= rel_threshold else 0 for g in gains]
    idcg = dcg(sorted(gain_map.values(), reverse=True)[:k])
    unlabeled_count = sum(1 for cid in top if cid not in gain_map)
    return {
        "P@k": sum(relevant) / k if k > 0 else 0.0,
        "nDCG@k": dcg(gains) / idcg if idcg > 0 else float("nan"),
        "MRR": mrr(ranked, gain_map, rel_threshold=rel_threshold),
        "unlabeled_share": unlabeled_count / k if k > 0 else 0.0,
    }


def mean_metric(rows: list[dict[str, float]], key: str) -> float:
    vals = [r[key] for r in rows if not math.isnan(r[key])]
    return sum(vals) / len(vals) if vals else float("nan")


def import_decisions_module():
    """Import decisions_recommend from repo root with a helpful error if missing."""
    try:
        import decisions_recommend as dr  # type: ignore
        return dr
    except ImportError as exc:
        raise SystemExit(
            f"Could not import decisions_recommend.py from {ROOT}: {exc}\n"
            "Ensure decisions_recommend.py exists in the repository root."
        ) from exc


def batch_size_for(dr: Any, include_reasons: bool, override: int | None = None) -> int:
    if override is not None:
        return override
    # 4 questions/candidate with reasons (fit + role + skills + domain), 1 without.
    q_per_cand = 4 if include_reasons else 1
    max_q = getattr(dr, "MAX_QUESTIONS_PER_REQUEST", 1000)
    return min(200 if include_reasons else 900, max(1, max_q // q_per_cand))


def estimate_requests(
    dr: Any,
    students: list[dict[str, str]],
    get_candidates_fn,
    *,
    model: str,
    include_reasons: bool,
    batch_size: int,
) -> dict[str, Any]:
    """Build sanitized payloads locally (no network) and estimate tokens/cost."""
    total_requests = 0
    total_questions = 0
    total_chars = 0
    total_candidates = 0
    for s in students:
        cands = get_candidates_fn(s)
        total_candidates += len(cands)
        student_input = {
            "skills": s.get("skills", ""),
            "interests": s.get("interests", ""),
            "branch": s.get("branch", ""),
        }
        for start in range(0, len(cands), batch_size):
            chunk = cands[start : start + batch_size]
            sanitized = [dr.sanitize_alumnus(a, f"C{i}") for i, a in enumerate(chunk)]
            payload = dr.build_payload(
                student_input,
                sanitized,
                model=model,
                include_reasons=include_reasons,
            )
            serialized = json.dumps(payload, ensure_ascii=False)
            total_requests += 1
            total_questions += len(payload.get("questions", {}))
            total_chars += len(serialized)
    est_tokens = math.ceil(total_chars / 4)
    est_cost = est_tokens * PAID_INPUT_USD_PER_MTOK / 1_000_000.0
    return {
        "students": len(students),
        "candidates": total_candidates,
        "requests": total_requests,
        "questions": total_questions,
        "payload_chars": total_chars,
        "est_input_tokens": est_tokens,
        "est_cost_usd": est_cost,
        "batch_size": batch_size,
        "include_reasons": include_reasons,
        "model": model,
    }


def rank_baselines(
    student: dict[str, str],
    pool: list[dict[str, Any]],
    mode: str,
    labeled_ids: set[int],
) -> dict[str, list[int]]:
    """Run the 3 existing baselines over full pool (preserving corpus IDF),
    then restrict to labeled_ids in rerank mode."""
    out: dict[str, list[int]] = {}
    pool_len = len(pool)
    for m in BASELINE_METHODS:
        full_ranked = C.RANKERS[m](student, pool, top_n=pool_len)
        if mode == "rerank":
            out[m] = [cid for cid in full_ranked if cid in labeled_ids]
        else:
            out[m] = full_ranked
    return out


def build_stage1_candidates(
    ranked_map: dict[str, list[int]],
    by_id: dict[int, dict[str, Any]],
    stage1_k: int,
) -> list[dict[str, Any]]:
    """Ordered, deduplicated union of top-stage1_k IDs across the 3 baselines."""
    seen: set[int] = set()
    cands: list[dict[str, Any]] = []
    for m in BASELINE_METHODS:
        for cid in ranked_map[m][:stage1_k]:
            if cid not in seen and cid in by_id:
                seen.add(cid)
                cands.append(by_id[cid])
    return cands


def estimate_single_student_tokens(
    dr: Any,
    student: dict[str, str],
    cands: list[dict[str, Any]],
    *,
    model: str,
    include_reasons: bool,
    batch_size: int,
    overhead_factor: float = 1.2,
) -> int:
    """Conservative input token estimate: int(chars / 4 * overhead_factor)."""
    student_input = {
        "skills": student.get("skills", ""),
        "interests": student.get("interests", ""),
        "branch": student.get("branch", ""),
    }
    total_chars = 0
    for start in range(0, len(cands), batch_size):
        chunk = cands[start : start + batch_size]
        sanitized = [dr.sanitize_alumnus(a, f"C{i}") for i, a in enumerate(chunk)]
        payload = dr.build_payload(
            student_input,
            sanitized,
            model=model,
            include_reasons=include_reasons,
        )
        total_chars += len(json.dumps(payload, ensure_ascii=False))
    return int((total_chars / 4.0) * overhead_factor)


def wait_for_tpm_budget(
    history: list[tuple[float, int]],
    est_tokens: int,
    tpm_limit: int,
    window_s: float = 60.0,
) -> float:
    """Sleep only as long as needed so rolling 60s token usage + est_tokens <= tpm_limit."""
    if tpm_limit <= 0:
        return 0.0
    if est_tokens > tpm_limit:
        print(
            f"  [TPM WARNING] Estimated request ({est_tokens:,} tok) exceeds "
            f"--tpm-limit ({tpm_limit:,}); sending after clearing prior window."
        )
    slept_total = 0.0
    while True:
        now = time.monotonic()
        history[:] = [(ts, tok) for ts, tok in history if now - ts < window_s]
        used = sum(tok for _, tok in history)
        if not history or used + est_tokens <= tpm_limit:
            return slept_total
        oldest_ts = history[0][0]
        wait_s = max(0.5, window_s - (now - oldest_ts) + 0.5)
        print(
            f"  [TPM PACING] Rolling 60s used={used:,} + next_est={est_tokens:,} > "
            f"{tpm_limit:,}; sleeping {wait_s:.1f}s..."
        )
        time.sleep(wait_s)
        slept_total += wait_s


def non_pii_profile_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    """Extract strictly non-PII profile fields (no name, email, user_id, source_url)."""
    return {
        "id": row.get("id"),
        "job_role": row.get("role") or row.get("job_role") or "",
        "company": row.get("company") or "",
        "department": row.get("department") or "",
        "batch_year": row.get("batch_year"),
        "skills": row.get("skills") or "",
    }


def format_num(val: float, digits: int = 3) -> str:
    return "n/a" if math.isnan(val) else f"{val:.{digits}f}"


def format_delta(val: float, digits: int = 3) -> str:
    return "n/a" if math.isnan(val) else f"{val:+.{digits}f}"


def print_privacy_warning() -> None:
    print(
        "[PRIVACY NOTICE] Live mode sends sanitized student preferences "
        "(skills, interests, branch) and sanitized non-PII alumni fields "
        "(opaque alias, department, batch_year, company, role, skills, bio) "
        "to the Gemini Decisions API (https://generativelanguage.googleapis.com).\n"
        "  - Names, emails, user_ids, source_urls, and raw_designation are stripped.\n"
        "  - Free-text bios may still contain self-disclosed names/details.\n"
        "  - Use a PAID-tier Gemini API key for real scraped profiles "
        "(Free-tier prompts may be used by Google to improve models).\n"
        "  - Update templates/privacy_notice.html before enabling in production.\n"
    )


def build_summary_markdown(
    *,
    mode: str,
    k: int,
    pool_size: int,
    labeled_pairs: int,
    dropped_pairs: int,
    students: list[dict[str, str]],
    include_reasons: bool,
    model: str,
    per_student_metrics: dict[str, dict[str, dict[str, float]]],
    aggregate: dict[str, dict[str, float]],
    deltas: dict[str, dict[str, float]],
    full_pool_overlap: dict[str, dict[str, Any]],
    total_meta: dict[str, Any],
    stage1_info: dict[str, dict[str, Any]] | None = None,
    stage1_k: int | None = None,
    decisions_key: str = "decisions",
) -> str:
    lines: list[str] = []
    lines.append("# Gemini Decisions API Prototype Evaluation\n")
    stage1_str = f" | Stage-1 top-`{stage1_k}` union" if mode == "hybrid" and stage1_k else ""
    lines.append(f"- Mode: **`{mode}`**{stage1_str} | `k = {k}` | Model: `{model}` | Reasons: `{include_reasons}`")
    lines.append(
        f"- Test students: **{len(students)}** | Alumni pool: **{pool_size}** "
        "(non-rejected, synthetic sample rows excluded)"
    )
    lines.append(
        f"- Consensus labeled pairs (>=2 raters): **{labeled_pairs}**"
        + (f" ({dropped_pairs} dropped)" if dropped_pairs else "")
    )
    lines.append(
        "- Relevance: mean human label >= 1.0 (0=no, 1=somewhat, 2=very); "
        "baselines use full-pool IDF before rerank filtering.\n"
    )

    lines.append(f"## Aggregate metrics (k = {k})\n")
    lines.append(f"| Method | P@{k} | nDCG@{k} | MRR | Unlabeled@{k} |")
    lines.append("|---|---:|---:|---:|---:|")
    for m in ALL_METHODS:
        if m not in aggregate:
            continue
        a = aggregate[m]
        lines.append(
            f"| {METHOD_DISPLAY[m]} | {format_num(a['P@k'])} | {format_num(a['nDCG@k'])} "
            f"| {format_num(a['MRR'])} | {a['unlabeled_share'] * 100:.0f}% |"
        )
    lines.append("")

    if deltas:
        lines.append("## Paired delta: Gemini Decisions minus baseline\n")
        lines.append(f"| Baseline | Delta P@{k} | Delta nDCG@{k} | Delta MRR |")
        lines.append("|---|---:|---:|---:|")
        for base in ("recommender", "token_overlap", "keyword_search"):
            if base not in deltas:
                continue
            d = deltas[base]
            lines.append(
                f"| {METHOD_DISPLAY[base]} | {format_delta(d['P@k'])} "
                f"| {format_delta(d['nDCG@k'])} | {format_delta(d['MRR'])} |"
            )
        lines.append("")

    lines.append("## API usage & cost\n")
    lines.append(f"- Batches / HTTP calls: **{total_meta['batches']}**")
    lines.append(f"- Candidates scored: **{total_meta['candidates_scored']}**")
    lines.append(f"- Total input tokens: **{total_meta['total_input_tokens']:,}**")
    lines.append(f"- Total output tokens: **{total_meta['total_output_tokens']:,}**")
    lines.append(f"- Total latency: **{total_meta['latency_ms']:.0f} ms** (avg {total_meta['avg_latency_ms']:.0f} ms/student)")
    lines.append(f"- Estimated Paid-tier cost: **${total_meta['estimated_cost_usd']:.6f}**\n")

    lines.append(f"## Per-student metrics (k = {k})\n")
    lines.append(f"| Student | Method | P@{k} | nDCG@{k} | MRR | Unlabeled@{k} |")
    lines.append("|---|---|---:|---:|---:|---:|")
    for s in students:
        sid = s["student_id"]
        for m in ALL_METHODS:
            if m not in per_student_metrics:
                continue
            r = per_student_metrics[m][sid]
            lines.append(
                f"| {sid} | {m} | {format_num(r['P@k'])} | {format_num(r['nDCG@k'])} "
                f"| {format_num(r['MRR'])} | {r['unlabeled_share'] * 100:.0f}% |"
            )
    lines.append("")

    if mode == "hybrid" and stage1_info:
        lines.append("## Stage-1 recall & candidate counts\n")
        lines.append("| Student | Stage-1 cands | Labeled in Stage-1 | Relevant (label>=1) recalled | Recall |")
        lines.append("|---|---:|---:|---:|---:|")
        tot_rel = 0
        tot_hit = 0
        for s in students:
            sid = s["student_id"]
            st = stage1_info[sid]
            tot_rel += st["relevant_total"]
            tot_hit += st["relevant_recalled"]
            rec_str = f"{st['recall'] * 100:.0f}%" if not math.isnan(st["recall"]) else "n/a"
            lines.append(
                f"| {sid} | {st['candidate_count']} | {st['labeled_recalled']}/{st['labeled_total']} "
                f"| {st['relevant_recalled']}/{st['relevant_total']} | {rec_str} |"
            )
        overall = f"{(tot_hit / tot_rel) * 100:.0f}%" if tot_rel else "n/a"
        lines.append(f"| **Total** | — | — | **{tot_hit}/{tot_rel}** | **{overall}** |\n")

    if mode in ("full-pool", "hybrid") and full_pool_overlap:
        heading = "Full-pool" if mode == "full-pool" else "Hybrid"
        lines.append(f"## {heading} overlap & newly surfaced unlabeled top-{k} candidates\n")
        lines.append(f"| Student | Labeled in pool | Decisions top-{k} labeled | Unlabeled top-{k} IDs |")
        lines.append("|---|---:|---:|---|")
        for s in students:
            sid = s["student_id"]
            info = full_pool_overlap[sid]
            unl_ids = ", ".join(str(x) for x in info["unlabeled_top_k_ids"]) or "(none)"
            lines.append(
                f"| {sid} | {info['labeled_total']} | {info['labeled_in_top_k']}/{k} | {unl_ids} |"
            )
        lines.append("")

        unlabeled_rows = []
        for s in students:
            sid = s["student_id"]
            for item in full_pool_overlap[sid].get("unlabeled_top_k_details", []):
                unlabeled_rows.append((sid, item))
        if unlabeled_rows:
            lines.append(f"### Non-PII details of unlabeled top-{k} picks\n")
            lines.append("| Student | Rank | ID | Score | Conf | Role | Company | Dept | Skills | Reasons |")
            lines.append("|---|---:|---:|---:|---:|---|---|---|---|---|")
            for sid, item in unlabeled_rows:
                reasons_txt = "; ".join(item.get("reasons", []))
                lines.append(
                    f"| {sid} | {item['rank']} | {item['id']} | {item['score']} "
                    f"| {item.get('confidence', 0.0):.2f} | {item.get('job_role', '')} "
                    f"| {item.get('company', '')} | {item.get('department', '')} "
                    f"| {item.get('skills', '')} | {reasons_txt} |"
                )
            lines.append("")

    lines.append("## Caveats\n")
    lines.append("- Small test set (n = 5 students, 50 labeled pairs); treat deltas as directional, not statistically decisive.")
    if mode == "rerank":
        lines.append("- `rerank` mode scores only the 50 pooled labeled pairs; it measures ranking precision/ordering, not recall of unlabeled alumni.")
    elif mode == "hybrid":
        lines.append("- `hybrid` mode scores the union of Stage-1 heuristic top-K candidates per student; unlabeled top-k candidates count as 0 in P@k/nDCG@k, so interpret metrics alongside `Unlabeled@k` and inspect the unlabeled table above.")
    else:
        lines.append("- `full-pool` mode scores all 343 profiles; unlabeled top-k candidates count as 0 in P@k/nDCG@k, so interpret metrics alongside `Unlabeled@k`.")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--db", default=C.DEFAULT_DB, help="Path to SQLite alumni.db (opened read-only)")
    ap.add_argument("--students", default=DEFAULT_STUDENTS_FILE, help="CSV of test students")
    ap.add_argument("--labels", nargs="+", default=DEFAULT_LABEL_FILES, help="Filled label CSV files")
    ap.add_argument("--mode", choices=("rerank", "hybrid", "full-pool"), default="rerank", help="Evaluation mode (default: rerank)")
    ap.add_argument("--stage1-k", type=int, default=20, help="Per-baseline cutoff for hybrid Stage-1 candidate union (default: 20)")
    ap.add_argument("--tpm-limit", type=int, default=0, help="Optional rolling 60s input token pacing limit (0 = disabled)")
    ap.add_argument("--k", type=int, default=5, help="Cutoff k for P@k and nDCG@k (default: 5)")
    ap.add_argument("--no-reasons", action="store_true", help="Send only the score question (skip 3 noul reason questions)")
    ap.add_argument("--model", default=None, help="Override Decisions API model name")
    ap.add_argument("--batch-size", type=int, default=None, help="Override candidates per batch")
    ap.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout per request in seconds (default: 30)")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_BASE, help="Base output directory for --live reports")
    run_group = ap.add_mutually_exclusive_group()
    run_group.add_argument("--dry-run", action="store_true", default=True, help="No network call; print baselines & token/cost estimate (default)")
    run_group.add_argument("--live", action="store_true", help="Call the Gemini Decisions API and write a timestamped report")
    args = ap.parse_args()

    is_live = bool(args.live)
    include_reasons = not args.no_reasons

    dr = import_decisions_module()
    model = args.model or getattr(dr, "DEFAULT_MODEL", "gemini-decision-2")
    bs = batch_size_for(dr, include_reasons=include_reasons, override=args.batch_size)

    pool = C.load_pool(args.db, approved_only=False, include_sample=False)
    by_id = {p["id"]: p for p in pool}
    students = C.load_students(args.students)
    consensus, kept_pairs, dropped_pairs = build_consensus(args.labels, min_raters=2)

    print(
        f"Loaded pool={len(pool)} (non-rejected, excl. sample) | "
        f"students={len(students)} | consensus_pairs={kept_pairs} "
        f"(dropped={dropped_pairs}) | mode={args.mode} | k={args.k}"
    )

    # Always compute the 3 baseline rankings & metrics on the exact same pool/labels.
    per_student_metrics: dict[str, dict[str, dict[str, float]]] = {m: {} for m in BASELINE_METHODS}
    baseline_rankings: dict[str, dict[str, list[int]]] = {}
    stage1_candidates: dict[str, list[dict[str, Any]]] = {}
    stage1_info: dict[str, dict[str, Any]] = {}
    for s in students:
        sid = s["student_id"]
        gain_map = consensus.get(sid, {})
        labeled_ids = set(gain_map.keys())
        ranked_map = rank_baselines(s, pool, args.mode, labeled_ids)
        baseline_rankings[sid] = ranked_map
        for m in BASELINE_METHODS:
            per_student_metrics[m][sid] = compute_metrics(ranked_map[m], gain_map, k=args.k)
        if args.mode == "hybrid":
            cands = build_stage1_candidates(ranked_map, by_id, args.stage1_k)
            stage1_candidates[sid] = cands
            cand_ids = {c["id"] for c in cands}
            rel_ids = {cid for cid, g in gain_map.items() if g >= 1.0}
            rel_recalled = len(cand_ids & rel_ids)
            stage1_info[sid] = {
                "candidate_count": len(cands),
                "labeled_total": len(labeled_ids),
                "labeled_recalled": len(cand_ids & labeled_ids),
                "relevant_total": len(rel_ids),
                "relevant_recalled": rel_recalled,
                "recall": (rel_recalled / len(rel_ids)) if rel_ids else float("nan"),
            }

    print(f"\n=== Baseline metrics ({args.mode}, k={args.k}) ===")
    print(f"{'Method':<28} {'P@' + str(args.k):>7} {'nDCG@' + str(args.k):>8} {'MRR':>7} {'Unl@' + str(args.k):>7}")
    print("-" * 61)
    aggregate: dict[str, dict[str, float]] = {}
    for m in BASELINE_METHODS:
        rows = list(per_student_metrics[m].values())
        agg = {
            "P@k": mean_metric(rows, "P@k"),
            "nDCG@k": mean_metric(rows, "nDCG@k"),
            "MRR": mean_metric(rows, "MRR"),
            "unlabeled_share": mean_metric(rows, "unlabeled_share"),
        }
        aggregate[m] = agg
        print(
            f"{METHOD_DISPLAY[m]:<28} {format_num(agg['P@k']):>7} {format_num(agg['nDCG@k']):>8} "
            f"{format_num(agg['MRR']):>7} {agg['unlabeled_share'] * 100:>6.0f}%"
        )

    if not is_live:
        print(f"\n=== Dry-run Decisions API payload & cost estimate (model={model}, include_reasons={include_reasons}) ===")
        if args.mode == "hybrid":
            print(f"\n--- Stage-1 union (top-{args.stage1_k} per baseline) per student ---")
            tot_cands = 0
            tot_est = 0
            for s in students:
                sid = s["student_id"]
                cands = stage1_candidates[sid]
                st = stage1_info[sid]
                est_tok = estimate_single_student_tokens(
                    dr, s, cands, model=model, include_reasons=include_reasons, batch_size=bs
                )
                tot_cands += len(cands)
                tot_est += est_tok
                print(
                    f"  {sid}: cands={len(cands):>2} | labeled={st['labeled_recalled']}/{st['labeled_total']} "
                    f"| rel_recall={st['relevant_recalled']}/{st['relevant_total']} ({st['recall'] * 100:.0f}%) "
                    f"| conservative_est_tok={est_tok:>6,} (1.2x chars/4)"
                )
            print(f"  Total Stage-1 candidates: {tot_cands} | sum conservative_est_tok: {tot_est:,}")
        rerank_est = estimate_requests(
            dr,
            students,
            lambda s: [by_id[cid] for cid in sorted(consensus.get(s["student_id"], {})) if cid in by_id],
            model=model,
            include_reasons=include_reasons,
            batch_size=bs,
        )
        hybrid_est = estimate_requests(
            dr,
            students,
            lambda s: stage1_candidates[s["student_id"]]
            if args.mode == "hybrid"
            else build_stage1_candidates(
                rank_baselines(s, pool, "hybrid", set(consensus.get(s["student_id"], {}))),
                by_id,
                args.stage1_k,
            ),
            model=model,
            include_reasons=include_reasons,
            batch_size=bs,
        )
        full_est = estimate_requests(
            dr,
            students,
            lambda _s: pool,
            model=model,
            include_reasons=include_reasons,
            batch_size=bs,
        )
        print()
        for label, est in (
            (f"rerank ({kept_pairs} labeled pairs)", rerank_est),
            (f"hybrid (stage1_k={args.stage1_k})", hybrid_est),
            (f"full-pool ({len(pool)} x {len(students)})", full_est),
        ):
            print(
                f"  {label:<26} | reqs={est['requests']:>2} (bs={est['batch_size']}) "
                f"| cands={est['candidates']:>4} | qs={est['questions']:>4} "
                f"| chars={est['payload_chars']:>7,} | est_tok={est['est_input_tokens']:>6,} "
                f"| est_cost=${est['est_cost_usd']:.6f}"
            )
        print("\nDry run complete (no network calls made). Pass --live to call the Gemini Decisions API.")
        return

    # ---- LIVE RUN ----
    print()
    print_privacy_warning()

    decisions_key = "decisions_hybrid" if args.mode == "hybrid" else "decisions"
    per_student_metrics[decisions_key] = {}
    decisions_details: dict[str, Any] = {}
    full_pool_overlap: dict[str, dict[str, Any]] = {}
    tpm_history: list[tuple[float, int]] = []
    total_meta = {
        "model": model,
        "batches": 0,
        "candidates_scored": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "latency_ms": 0.0,
        "tpm_wait_s": 0.0,
        "estimated_cost_usd": 0.0,
    }

    for s in students:
        sid = s["student_id"]
        gain_map = consensus.get(sid, {})
        if args.mode == "rerank":
            cands = [by_id[cid] for cid in sorted(gain_map.keys()) if cid in by_id]
        elif args.mode == "hybrid":
            cands = stage1_candidates[sid]
        else:
            cands = pool
        student_input = {
            "skills": s.get("skills", ""),
            "interests": s.get("interests", ""),
            "branch": s.get("branch", ""),
        }
        est_tok = estimate_single_student_tokens(
            dr, s, cands, model=model, include_reasons=include_reasons, batch_size=bs
        )
        if args.tpm_limit > 0:
            total_meta["tpm_wait_s"] += wait_for_tpm_budget(tpm_history, est_tok, args.tpm_limit)
        print(f"Scoring {sid} ({len(cands)} candidates, est~{est_tok:,} tok)...")
        results, meta = dr.score_pool(
            student_input,
            cands,
            top_n=None,
            include_reasons=include_reasons,
            model=model,
            timeout_s=args.timeout,
            batch_size=bs,
        )
        actual_tok = int(meta.get("total_input_tokens", 0) or 0) or est_tok
        tpm_history.append((time.monotonic(), actual_tok))

        ranked_ids = [r["alumnus"]["id"] for r in results]
        per_student_metrics[decisions_key][sid] = compute_metrics(ranked_ids, gain_map, k=args.k)

        total_meta["batches"] += int(meta.get("batches", 0))
        total_meta["candidates_scored"] += int(meta.get("candidates_scored", len(cands)))
        total_meta["total_input_tokens"] += int(meta.get("total_input_tokens", 0))
        total_meta["total_output_tokens"] += int(meta.get("total_output_tokens", 0))
        total_meta["latency_ms"] += float(meta.get("latency_ms", 0.0))
        total_meta["estimated_cost_usd"] += float(meta.get("estimated_cost_usd", 0.0))

        top_results = results[: args.k]
        unlabeled_top = [r["alumnus"]["id"] for r in top_results if r["alumnus"]["id"] not in gain_map]
        unlabeled_details = []
        for rank_idx, r in enumerate(top_results, start=1):
            cid = r["alumnus"]["id"]
            if cid not in gain_map:
                prof = non_pii_profile_snapshot(r["alumnus"])
                prof.update(
                    {
                        "rank": rank_idx,
                        "score": r["score"],
                        "raw_score": r.get("raw_score"),
                        "confidence": r.get("confidence"),
                        "reasons": r.get("reasons", []),
                    }
                )
                unlabeled_details.append(prof)
        full_pool_overlap[sid] = {
            "labeled_total": len(gain_map),
            "labeled_in_top_k": len(top_results) - len(unlabeled_top),
            "unlabeled_top_k_ids": unlabeled_top,
            "unlabeled_top_k_details": unlabeled_details,
        }
        decisions_details[sid] = {
            "meta": meta,
            "stage1": stage1_info.get(sid) if args.mode == "hybrid" else None,
            "ranked": [
                {
                    "id": r["alumnus"]["id"],
                    "score": r["score"],
                    "raw_score": r.get("raw_score"),
                    "confidence": r.get("confidence"),
                    "reasons": r.get("reasons", []),
                    "human_label": gain_map.get(r["alumnus"]["id"]),
                }
                for r in results[:20]
            ],
            "baselines": {m: baseline_rankings[sid][m][:20] for m in BASELINE_METHODS},
        }

    total_meta["avg_latency_ms"] = (
        total_meta["latency_ms"] / len(students) if students else 0.0
    )

    dec_rows = list(per_student_metrics[decisions_key].values())
    aggregate[decisions_key] = {
        "P@k": mean_metric(dec_rows, "P@k"),
        "nDCG@k": mean_metric(dec_rows, "nDCG@k"),
        "MRR": mean_metric(dec_rows, "MRR"),
        "unlabeled_share": mean_metric(dec_rows, "unlabeled_share"),
    }

    deltas: dict[str, dict[str, float]] = {}
    for base in BASELINE_METHODS:
        deltas[base] = {
            m: aggregate[decisions_key][m] - aggregate[base][m]
            for m in ("P@k", "nDCG@k", "MRR")
        }

    print(
        f"{METHOD_DISPLAY[decisions_key]:<28} {format_num(aggregate[decisions_key]['P@k']):>7} "
        f"{format_num(aggregate[decisions_key]['nDCG@k']):>8} {format_num(aggregate[decisions_key]['MRR']):>7} "
        f"{aggregate[decisions_key]['unlabeled_share'] * 100:>6.0f}%"
    )
    print(
        f"\nTokens in={total_meta['total_input_tokens']:,} out={total_meta['total_output_tokens']:,} "
        f"| latency={total_meta['latency_ms']:.0f}ms | tpm_wait={total_meta['tpm_wait_s']:.1f}s "
        f"| est_cost=${total_meta['estimated_cost_usd']:.6f}"
    )

    if args.mode in ("full-pool", "hybrid"):
        print(f"\n=== Unlabeled top-{args.k} candidates ({args.mode} mode) ===")
        for s in students:
            sid = s["student_id"]
            info = full_pool_overlap[sid]
            print(
                f"  {sid}: {info['labeled_in_top_k']}/{args.k} labeled | "
                f"unlabeled IDs: {info['unlabeled_top_k_ids']}"
            )

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(args.out_dir, f"{stamp}_{args.mode}")
    os.makedirs(run_dir, exist_ok=True)

    summary_md = build_summary_markdown(
        mode=args.mode,
        k=args.k,
        pool_size=len(pool),
        labeled_pairs=kept_pairs,
        dropped_pairs=dropped_pairs,
        students=students,
        include_reasons=include_reasons,
        model=model,
        per_student_metrics=per_student_metrics,
        aggregate=aggregate,
        deltas=deltas,
        full_pool_overlap=full_pool_overlap,
        total_meta=total_meta,
        stage1_info=stage1_info if args.mode == "hybrid" else None,
        stage1_k=args.stage1_k if args.mode == "hybrid" else None,
        decisions_key=decisions_key,
    )
    summary_path = os.path.join(run_dir, "summary.md")
    json_path = os.path.join(run_dir, "results.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(summary_md)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "timestamp_utc": stamp,
                "mode": args.mode,
                "stage1_k": args.stage1_k if args.mode == "hybrid" else None,
                "tpm_limit": args.tpm_limit,
                "k": args.k,
                "model": model,
                "include_reasons": include_reasons,
                "pool_size": len(pool),
                "labeled_pairs": kept_pairs,
                "dropped_pairs": dropped_pairs,
                "stage1_info": stage1_info if args.mode == "hybrid" else None,
                "aggregate": aggregate,
                "deltas_vs_baselines": deltas,
                "per_student_metrics": per_student_metrics,
                "full_pool_overlap": full_pool_overlap,
                "meta": total_meta,
                "details": decisions_details,
            },
            f,
            indent=2,
        )
    print(f"\nWrote report:\n  {summary_path}\n  {json_path}")


if __name__ == "__main__":
    main()
