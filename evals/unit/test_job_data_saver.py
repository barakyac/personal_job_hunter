import pytest

from src import storage
from src.data_saver_dir import JobDataSaver

saver = JobDataSaver()


def _job(**overrides):
    base = {"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}
    return {**base, **overrides}


# --- append_matches ----------------------------------------------------


def test_append_matches_writes_to_matched_jobs():
    appended = saver.append_matches([_job()])

    assert appended == 1
    assert storage.load_matched() == [_job()]


def test_append_matches_preserves_existing_records_and_order():
    storage.save_matched([_job(title="Existing")])

    saver.append_matches([_job(title="New", link="https://acme.example/jobs/2")])

    records = storage.load_matched()
    assert len(records) == 2
    assert records[0]["title"] == "Existing"
    assert records[1]["title"] == "New"


def test_append_matches_with_an_empty_batch_performs_no_write():
    appended = saver.append_matches([])

    assert appended == 0
    # No matched_jobs.json should have even been created.
    assert storage.load_matched() == []


def test_append_matches_propagates_persistence_failures_without_a_false_success(monkeypatch):
    def _boom(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_matched", _boom)

    with pytest.raises(OSError):
        saver.append_matches([_job()])


# --- append_saved --------------------------------------------------------


def test_append_saved_writes_to_saved_positions():
    returned = saver.append_saved(_job())

    assert returned == _job()
    assert storage.load_saved() == [_job()]


def test_append_saved_preserves_existing_records_unchanged():
    storage.save_saved([_job(title="Existing")])

    saver.append_saved(_job(title="New", link="https://acme.example/jobs/2"))

    records = storage.load_saved()
    assert len(records) == 2
    assert records[0] == _job(title="Existing")


def test_append_saved_propagates_persistence_failures_without_a_false_success(monkeypatch):
    def _boom(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_saved", _boom)

    with pytest.raises(OSError):
        saver.append_saved(_job())

    # Nothing was actually persisted.
    assert storage.load_saved() == []


# --- append_applied -------------------------------------------------------


def test_append_applied_writes_to_applied_positions():
    returned = saver.append_applied(_job())

    assert returned == _job()
    assert storage.load_applied() == [_job()]


def test_append_applied_preserves_existing_records_unchanged():
    storage.save_applied([_job(title="Existing")])

    saver.append_applied(_job(title="New", link="https://acme.example/jobs/2"))

    records = storage.load_applied()
    assert len(records) == 2
    assert records[0] == _job(title="Existing")


def test_append_applied_propagates_persistence_failures_without_a_false_success(monkeypatch):
    def _boom(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_applied", _boom)

    with pytest.raises(OSError):
        saver.append_applied(_job())

    assert storage.load_applied() == []
