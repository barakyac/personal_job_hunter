"""Persistence for brand-new job records - the only thing this module does
is append already-decided records to one of the three record files and
save the result. It is the layer between JobIngestionService (which
decides what's valid, what's a duplicate, and what the record should look
like) and storage.py (the low-level JSON load/save + backup primitives).

No validation, filtering, scoring, or duplicate detection here - callers
own all of that before they call an append_* method. No edits, merges,
moves, or deletes either: every method here only ever loads the
destination's current records, appends to them, and writes the combined
collection back - see storage.py's own _save() for the backup-before-
overwrite behavior that persistence reuses as-is.

This module must never import job_ingestion_services, a UI module, or an
external API client - job_ingestion_services depends on this one, never
the other way around.
"""

from src import storage


class JobDataSaver:
    """Stateless - a plain instance is all a caller needs. Each append_*
    method loads its destination's current records immediately before
    appending (never a caller-supplied collection, so this write never loses
    a record that already existed on disk at write time), then persists the
    combined list through storage.py's existing save function - same file
    path, JSON shape, and rolling backup it's always had. This only
    protects the append itself: a duplicate check made earlier, against a
    snapshot loaded before this call, can still go stale if something else
    writes to the same file in between - see JobIngestionService.
    ingest_matches's own load-once-per-batch note.

    append_matches with an empty batch performs no load-then-save at all,
    so calling it with nothing to add is always a safe no-op - append_saved/
    append_applied have no equivalent empty-input case, since each always
    takes one already-decided record its caller has committed to adding,
    and always writes it. A write failure (e.g. a disk error inside
    storage.py) propagates as whatever exception storage.py raises -
    never swallowed into a false success."""

    def append_matches(self, records: list[dict]) -> int:
        """Append zero or more already-validated Matching Jobs records.
        Returns how many were appended (0 for an empty batch, which
        performs no write at all)."""
        if not records:
            return 0
        current = storage.load_matched()
        current.extend(records)
        storage.save_matched(current)
        return len(records)

    def append_saved(self, record: dict) -> dict:
        """Append one already-decided Saved Jobs record. Returns the
        record as persisted."""
        current = storage.load_saved()
        current.append(record)
        storage.save_saved(current)
        return record

    def append_applied(self, record: dict) -> dict:
        """Append one already-decided Applied Positions record. Returns
        the record as persisted."""
        current = storage.load_applied()
        current.append(record)
        storage.save_applied(current)
        return record
