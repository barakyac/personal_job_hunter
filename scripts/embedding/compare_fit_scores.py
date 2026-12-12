#!/usr/bin/env python3
"""Dry run: re-scores every saved/applied position that already has a
fit_score, using fit_analysis.analyze() - which folds in similar past
applications for calibration, see src/reference_job_similarity.py - and
prints the old score next to the freshly computed one. Writes nothing
back to saved_positions.json or
applied_positions.json - this is for comparing the effect of the
similar-past-applications context against what's already stored, not for
re-scoring for real (use scripts/analyze_fit_ollama.py for that).

    python scripts/embedding/compare_fit_scores.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src import fit_analysis, ollama_client, storage


def _scored(records: list[dict]) -> list[dict]:
    return [r for r in records if r.get("fit_score") not in (None, "")]


def main() -> None:
    resume_text = storage.load_resume()
    if not resume_text.strip():
        print("No resume on file (data/resume.md is empty).")
        return

    targets = [("saved", r) for r in _scored(storage.load_saved())]
    targets += [("applied", r) for r in _scored(storage.load_applied())]

    if not targets:
        print("No already-scored saved/applied positions to compare.")
        return

    rows = []
    for kind, job in targets:
        label = f"{job.get('company', '?')} - {job.get('title', '')}"
        old_score = job.get("fit_score")
        print(f"Re-scoring [{kind}] {label} (old={old_score}) ...", end=" ", flush=True)
        try:
            result = fit_analysis.analyze(resume_text, job)
            new_score = result["fit_score"]
            old_score_f, new_score_f = float(old_score), float(new_score)
        except (ollama_client.OllamaError, RuntimeError, TypeError, ValueError) as exc:
            print(f"FAILED ({exc})")
            continue
        similar_count = sum(1 for line in result.get("fit_similar_jobs", "").splitlines() if line.startswith("- "))
        print(f"new={new_score} similar_jobs={similar_count}")
        rows.append({
            "kind": kind, "label": label, "old": old_score_f, "new": new_score_f,
            "similar_count": similar_count, "error": result["fit_similar_jobs_error"],
        })

    print()
    print(f"{'kind':8} {'old':>5} {'new':>5} {'delta':>6} {'similar':>7}  label")
    total_delta = 0.0
    changed = 0
    with_similar = 0
    for row in rows:
        delta = row["new"] - row["old"]
        total_delta += abs(delta)
        if delta != 0:
            changed += 1
        if row["similar_count"]:
            with_similar += 1
        flag = " <-- had similar jobs" if row["similar_count"] else ""
        if row["error"]:
            flag += f" [similar-jobs lookup failed: {row['error']}]"
        print(f"{row['kind']:8} {row['old']:>5.1f} {row['new']:>5.1f} {delta:>+6.1f} {row['similar_count']:>7}{flag}")

    n = len(rows)
    print()
    print(f"{n} jobs re-scored, {changed} changed score, {with_similar} had similar past applications surfaced.")
    if n:
        print(f"Mean absolute delta: {total_delta / n:.2f}")


if __name__ == "__main__":
    main()
