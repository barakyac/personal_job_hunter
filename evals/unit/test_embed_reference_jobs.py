import pytest

from scripts.embedding import embed_reference_jobs
from src import ollama_client, reference_job_embeddings as rje, storage


def _applied(company="Acme", title="Backend Engineer", status="Interview"):
    description = (
        "We are hiring a senior backend engineer to own our core payments platform, "
        "designing APIs and leading reliability work across the team."
    )
    return {"company": company, "title": title, "status": status, "link": "", "description": description}


def test_preview_command_reports_counts_without_calling_any_provider(capsys, monkeypatch):
    storage.save_applied([_applied(company="Preview Co")])

    def unexpected_embed(*args, **kwargs):
        raise AssertionError("preview must never call the embedding provider")

    monkeypatch.setitem(rje.PROVIDERS["ollama"], "embed", unexpected_embed)

    report = embed_reference_jobs.main(["preview"])

    out = capsys.readouterr().out
    assert any("Preview Co" in job["label"] for job in report["needs_embedding"])
    assert "Needs embedding: 1" in out


def test_backfill_command_defaults_to_ollama_and_prints_results(capsys, monkeypatch):
    storage.save_applied([_applied(company="Backfill Co")])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0] for _ in texts]

    monkeypatch.setitem(rje.PROVIDERS["ollama"], "embed", fake_embed)

    report = embed_reference_jobs.main(["backfill"])

    out = capsys.readouterr().out
    assert any("Backfill Co" in label for label in report["newly_embedded"])
    assert "Newly embedded: 1" in out
    assert storage.load_reference_embeddings()[0]["company"] == "Backfill Co"


def test_backfill_command_with_openai_provider_exits_cleanly_when_api_key_is_missing(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        embed_reference_jobs.main(["backfill", "--provider", "openai"])

    assert exc_info.value.code == 1
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_preview_is_the_default_eligible_count_example():
    storage.save_applied([
        _applied(company="A", status="Interview"),
        _applied(company="B", status="Applied"),
    ])

    report = embed_reference_jobs.main(["preview"])

    assert len(report["eligible"]) == 1
    assert report["not_eligible_count"] == 1
