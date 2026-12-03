"""Tests de nfogen.upload_history_store (AUTOMATION.md, sous-projet 8)."""
from __future__ import annotations

import json
import threading

from nfogen import db, upload_history_store


def _break_db(tmp_path, monkeypatch):
    """Base inutilisable : NFOGEN_DATA_DIR pointe sur un fichier regulier."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NFOGEN_DATA_DIR", str(blocker))
    db.reset_for_tests()


def test_processed_key_for_movie():
    assert upload_history_store.processed_key("movie", 42, None) == ("movie", 42)


def test_processed_key_for_series_includes_season():
    assert upload_history_store.processed_key("series", None, 7, season_number=3) == ("series", 7, 3)


def test_processed_key_returns_none_without_usable_identifier():
    assert upload_history_store.processed_key("movie", None, None) is None
    assert upload_history_store.processed_key("series", None, None, season_number=1) is None


def test_record_then_is_processed():
    key = ("movie", 42)
    assert not upload_history_store.is_processed(key)
    upload_history_store.record(key, kind="committed", release_name="Movie.2020-TEAM")
    assert upload_history_store.is_processed(key)


def test_record_is_idempotent_by_key_and_kind_updates_timestamp():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="Movie.2020-TEAM", at=1000.0)
    upload_history_store.record(key, kind="committed", release_name="Movie.2020-TEAM", at=2000.0)
    assert upload_history_store.last_processed_at(key) == 2000.0


def test_last_processed_at_takes_most_recent_across_kinds():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="r", at=1000.0)
    upload_history_store.record(key, kind="sent", release_name="r", at=2000.0)
    assert upload_history_store.last_processed_at(key) == 2000.0


def test_last_processed_at_none_for_unknown_key():
    assert upload_history_store.last_processed_at(("movie", 999)) is None


def test_key_str_is_stable_json_serialization():
    assert upload_history_store.key_str(("movie", 42)) == json.dumps(["movie", 42])


def test_record_never_raises_when_db_unusable(tmp_path, monkeypatch):
    _break_db(tmp_path, monkeypatch)
    upload_history_store.record(("movie", 1), kind="committed", release_name="r")
    assert not upload_history_store.is_processed(("movie", 1))
    assert upload_history_store.last_processed_at(("movie", 1)) is None


def test_record_same_kind_updates_not_duplicates():
    key = ("movie", 42)
    upload_history_store.record(key, kind="sent", release_name="r", at=1000.0)
    upload_history_store.record(key, kind="sent", release_name="r", at=2000.0)
    rows = db.connect().execute("SELECT key, processed_at, data FROM upload_history").fetchall()
    assert len(rows) == 1
    assert list(json.loads(rows[0]["data"])) == ["sent"]
    assert rows[0]["processed_at"] == 2000.0
    assert upload_history_store.last_processed_at(key) == 2000.0


def test_record_merges_kinds():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="R", staged_path="/staging/R.mkv")
    upload_history_store.record(key, kind="sent", release_name="R")
    assert upload_history_store.pending_seed_entries()[0]["staged_path"] == "/staging/R.mkv"


def test_concurrent_records_do_not_lose_entries():
    def work(t):
        for i in range(100):
            upload_history_store.record(("movie", t * 1000 + i), kind="sent", release_name="r")

    threads = [threading.Thread(target=work, args=(t,)) for t in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sum(upload_history_store.is_processed(("movie", t * 1000 + i))
               for t in range(4) for i in range(100)) == 400


def test_concurrent_records_same_key_merge_all_kinds():
    key = ("movie", 1)
    kinds = ["committed", "sent", "seeding", "extra"]
    threads = [threading.Thread(target=upload_history_store.record, args=(key,),
                                kwargs={"kind": k, "release_name": "r"}) for k in kinds]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    row = db.connect().execute("SELECT data FROM upload_history").fetchone()
    assert sorted(json.loads(row["data"])) == sorted(kinds)


def test_import_entries_merges_on_given_connection():
    conn = db.connect()
    upload_history_store._import_entries(conn, {
        '["movie", 5]': {"committed": {"release_name": "A", "at": 10.0, "staged_path": "/s"},
                         "sent": {"release_name": "A", "at": 30.0}},
    })
    conn.commit()
    assert upload_history_store.last_processed_at(("movie", 5)) == 30.0
    upload_history_store.record(("movie", 5), kind="seeding", release_name="A", at=5.0)
    assert upload_history_store.last_processed_at(("movie", 5)) == 30.0


def test_pending_seed_entries_empty_when_db_unusable(tmp_path, monkeypatch):
    _break_db(tmp_path, monkeypatch)
    assert upload_history_store.pending_seed_entries() == []


# --------------------------------------------------------------------------- #
# staged_path + pending_seed_entries (AUTOMATION.md, sous-projet 6) : mise en
# seed apres upload -- retrouver le contenu deja en scene bien apres le
# Confirmer d'origine (la moderation C411 n'est pas immediate).
# --------------------------------------------------------------------------- #
def test_pending_seed_entries_lists_sent_without_seeding():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="R", staged_path="/staging/R.mkv")
    upload_history_store.record(key, kind="sent", release_name="R")

    entries = upload_history_store.pending_seed_entries()

    assert len(entries) == 1
    assert entries[0]["key"] == upload_history_store.key_str(key)
    assert entries[0]["media_type"] == "movie"
    assert entries[0]["release_name"] == "R"
    assert entries[0]["staged_path"] == "/staging/R.mkv"
    assert entries[0]["sent_at"] is not None


def test_pending_seed_entries_excludes_titles_never_sent():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="R", staged_path="/staging/R.mkv")
    assert upload_history_store.pending_seed_entries() == []


def test_pending_seed_entries_excludes_titles_already_seeding():
    key = ("movie", 42)
    upload_history_store.record(key, kind="committed", release_name="R", staged_path="/staging/R.mkv")
    upload_history_store.record(key, kind="sent", release_name="R")
    upload_history_store.record(key, kind="seeding", release_name="R")
    assert upload_history_store.pending_seed_entries() == []


def test_pending_seed_entries_series_media_type_and_staged_path_none_when_absent():
    key = ("series", 7, 2)
    # Jamais de "committed" enregistre avec staged_path pour cette cle.
    upload_history_store.record(key, kind="sent", release_name="Show.S02")

    entries = upload_history_store.pending_seed_entries()

    assert entries[0]["media_type"] == "series"
    assert entries[0]["staged_path"] is None
