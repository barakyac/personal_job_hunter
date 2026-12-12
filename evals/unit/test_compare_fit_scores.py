from scripts.embedding import compare_fit_scores
from src import fit_analysis, storage


def _scored(company="Acme", fit_score=6):
    return {"company": company, "title": "Backend Engineer", "fit_score": fit_score}


def test_main_reports_no_resume_without_scoring_anything(capsys):
    storage.save_resume("")
    storage.save_saved([_scored()])

    compare_fit_scores.main()

    assert "No resume on file" in capsys.readouterr().out


def test_main_reports_nothing_to_compare_when_no_positions_are_already_scored(capsys):
    storage.save_resume("My resume")
    storage.save_saved([{"company": "Acme", "title": "Backend Engineer"}])  # no fit_score yet

    compare_fit_scores.main()

    assert "No already-scored" in capsys.readouterr().out


def test_main_counts_similar_jobs_correctly_for_zero_one_and_three_matches(monkeypatch, capsys):
    # Regression guard: similar_count used to be off by one (double-counting
    # the first bullet), because it derived the count from the formatted
    # fit_similar_jobs text instead of counting bullet lines directly.
    storage.save_resume("My resume")
    storage.save_saved([
        _scored(company="None Co"),
        _scored(company="One Co"),
        _scored(company="Three Co"),
    ])

    fake_results = {
        "None Co": {"fit_score": 7, "fit_similar_jobs": "", "fit_similar_jobs_error": ""},
        "One Co": {
            "fit_score": 7,
            "fit_similar_jobs": "- Foo Co - Engineer: Interview (similarity 0.90)",
            "fit_similar_jobs_error": "",
        },
        "Three Co": {
            "fit_score": 7,
            "fit_similar_jobs": (
                "- Foo Co - Engineer: Interview (similarity 0.90)\n"
                "- Bar Co - Engineer: Rejected (similarity 0.85)\n"
                "- Baz Co - Engineer: First Call (similarity 0.80)"
            ),
            "fit_similar_jobs_error": "",
        },
    }

    def fake_analyze(resume_text, job):
        return fake_results[job["company"]]

    monkeypatch.setattr(fit_analysis, "analyze", fake_analyze)

    compare_fit_scores.main()

    out = capsys.readouterr().out
    assert "similar_jobs=0" in out
    assert "similar_jobs=1" in out
    assert "similar_jobs=3" in out
    assert "2 had similar past applications surfaced" in out


def test_main_treats_a_missing_fit_similar_jobs_field_as_zero_similar(monkeypatch, capsys):
    # analyze() omits fit_similar_jobs entirely on a transient lookup
    # failure (see src/fit_analysis.py) - the script must not crash on that.
    storage.save_resume("My resume")
    storage.save_saved([_scored(company="Acme")])

    monkeypatch.setattr(
        fit_analysis,
        "analyze",
        lambda resume_text, job: {"fit_score": 7, "fit_similar_jobs_error": "ollama is down"},
    )

    compare_fit_scores.main()

    out = capsys.readouterr().out
    assert "similar_jobs=0" in out
    assert "similar-jobs lookup failed: ollama is down" in out
