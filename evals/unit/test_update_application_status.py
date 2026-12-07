import sys

from scripts import update_application_status
from src import job_matching, storage


def _run(args, capsys):
    sys.argv = ["update_application_status.py", *args]
    update_application_status.main(args)
    return capsys.readouterr().out


def test_updates_an_applied_position(capsys):
    storage.save_applied(
        [
            {
                "company": "Acme",
                "title": "Backend Engineer",
                "link": "https://acme.example/jobs/1",
                "status": "Applied",
            }
        ]
    )

    out = _run(["--company", "Acme", "--title", "Backend Engineer", "--status", "First Call"], capsys)

    assert storage.load_applied()[0]["status"] == "First Call"
    assert "status=First Call" in out


def test_records_a_rejection_with_rejected_from_stage(capsys):
    storage.save_applied(
        [
            {
                "company": "Acme",
                "title": "Backend Engineer",
                "link": "https://acme.example/jobs/1",
                "status": "Interview",
            }
        ]
    )

    _run(["--company", "Acme", "--title", "Backend Engineer", "--status", "Rejected"], capsys)

    [record] = storage.load_applied()
    assert record["status"] == "Rejected"
    assert record["rejected_from_stage"] == "Interview"


def test_matches_a_canonically_equal_link():
    storage.save_applied(
        [
            {
                "company": "Acme",
                "title": "Backend Engineer",
                "link": "https://acme.example/jobs/1",
                "status": "Applied",
            }
        ]
    )

    update_application_status.main(
        [
            "--company",
            "Acme",
            "--link",
            "https://acme.example/jobs/1?utm_source=linkedin&trk=abc",
            "--status",
            "Rejected",
        ]
    )

    assert storage.load_applied()[0]["status"] == "Rejected"


def test_without_force_a_matched_only_posting_is_not_updated(capsys):
    job_matching.add_candidates(
        [{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}], "src"
    )

    out = _run(["--company", "Acme", "--title", "Backend Engineer", "--status", "Rejected"], capsys)

    assert storage.load_applied() == []
    assert "Could not update" in out
    assert "--force" in out


def test_force_promotes_a_matched_only_posting_before_rejecting(capsys):
    job_matching.add_candidates(
        [{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}], "src"
    )

    out = _run(
        [
            "--company",
            "Acme",
            "--title",
            "Backend Engineer",
            "--link",
            "https://acme.example/jobs/1",
            "--status",
            "Rejected",
            "--force",
        ],
        capsys,
    )

    [record] = storage.load_applied()
    assert record["status"] == "Rejected"
    assert record["rejected_from_stage"] == "Applied"
    assert "status=Rejected" in out


def test_reports_when_nothing_matches(capsys):
    out = _run(["--company", "Nobody", "--status", "Rejected"], capsys)

    assert "Could not update" in out
