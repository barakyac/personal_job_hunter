import sys

import pytest

from scripts import add_entry
from src import storage


def _run(args, capsys):
    sys.argv = ["add_entry.py", *args]
    add_entry.main()
    return capsys.readouterr().out


def test_adds_a_saved_position(capsys):
    out = _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"],
               capsys)

    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Acme"
    # Adding the record is not itself confirmation it's still open.
    assert saved[0]["posting_status"] == storage.POSTING_STATUS_UNKNOWN
    assert "Added to saved" in out


def test_adds_an_applied_position_with_the_given_status(capsys):
    _run(["applied", "--company", "Acme", "--title", "Backend Engineer", "--status", "First Call"], capsys)

    applied = storage.load_applied()
    assert len(applied) == 1
    assert applied[0]["status"] == "First Call"


def test_skips_a_duplicate_without_force(capsys):
    _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"], capsys)
    before = storage.load_saved()

    out = _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"],
               capsys)

    assert storage.load_saved() == before
    assert "Skipped" in out


def test_skips_a_duplicate_already_tracked_in_applied_positions(capsys):
    _run(["applied", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"], capsys)

    out = _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"],
               capsys)

    assert storage.load_saved() == []
    assert "Applied Positions" in out


def test_force_adds_a_duplicate_anyway(capsys):
    _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"], capsys)

    _run(
        ["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1", "--force"],
        capsys,
    )

    assert len(storage.load_saved()) == 2


def test_distinct_postings_at_the_same_company_are_both_added(capsys):
    _run(["saved", "--company", "Acme", "--title", "Backend Engineer", "--link", "https://acme.example/1"], capsys)
    _run(["saved", "--company", "Acme", "--title", "Data Engineer", "--link", "https://acme.example/2"], capsys)

    assert len(storage.load_saved()) == 2


def test_company_is_required(capsys):
    with pytest.raises(SystemExit):
        _run(["saved"], capsys)


def test_blank_company_is_reported_distinctly_from_already_tracked(capsys):
    # --company is required by argparse, but a user can still pass an
    # explicit empty string - that must read as "blank company", not as
    # the generic "already tracked" fallback _BUCKET_LABELS.get(...,
    # "tracked positions") used to collapse it into.
    out = _run(["saved", "--company", "", "--title", "Backend Engineer"], capsys)

    assert storage.load_saved() == []
    assert "must not be blank" in out
    assert "already" not in out.lower()
