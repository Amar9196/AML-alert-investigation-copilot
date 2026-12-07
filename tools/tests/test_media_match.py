"""Match-model and corpus-loading unit tests that complement tools/tests/test_media.py."""
import copy
import json
from pathlib import Path

import pytest

from tools import data, media


@pytest.fixture(scope="module")
def corpus():
    return media.load_corpus(media.DEFAULT_CORPUS_PATH)


def party(pid, name, country=None, kind="counterparty"):
    return {"kind": kind, "id": pid, "name": name, "country": country}


def article(**over):
    base = {"article_id": "MEDIA-0900", "headline": "h", "source": "s (mock)",
            "published": "2026-01-01", "category": "fraud", "summary": "x",
            "subject_names": ["Anna Maria Lopez"], "subject_ids": []}
    base.update(over)
    return base


def one(corpus, p):
    return media.screen_parties([p], corpus)


# ---- reason codes -------------------------------------------------------

def test_exact_reason_with_case_punctuation_and_order_variants(corpus):
    for name in ("justin allen", "ALLEN, Justin", "  Justin   Allen. "):
        (m,) = one(corpus, party("CP-00001", name, "US"))
        assert (m["article_id"], m["match_type"], m["reason_code"]) == ("MEDIA-0006", "exact", "same_name")


def test_name_subset_reason_for_two_extra_parts():
    art = article()
    m = media.classify(party("CP-1", "Anna Lopez"), art)  # one part missing in party
    assert (m["match_type"], m["reason_code"], m["strength"]) == ("possible", "middle_name", "moderate")
    art2 = article(subject_names=["Anna Maria Isabel Lopez"])
    m2 = media.classify(party("CP-1", "Anna Lopez"), art2)  # two parts missing
    assert (m2["match_type"], m2["reason_code"]) == ("possible", "name_subset")
    assert m2["reason"].startswith(media.REASON_SENTENCES["name_subset"])


def test_party_with_extra_name_part_is_possible_middle_name():
    m = media.classify(party("CP-1", "Anna Maria Lopez Ruiz"), article())
    assert (m["match_type"], m["reason_code"]) == ("possible", "middle_name")


def test_single_token_party_never_matches_longer_subject():
    assert media.classify(party("CP-1", "Lopez"), article()) is None
    assert media.classify(party("CP-1", "Anna"), article()) is None


def test_empty_name_never_matches():
    assert media.classify(party("CP-1", ""), article()) is None
    assert media.classify(party("CP-1", "   "), article(subject_names=[""])) is None


def test_id_beats_name_and_ignores_country():
    art = article(subject_names=["Anna Maria Lopez"], subject_ids=["CP-1"], subject_country="FR")
    m = media.classify(party("CP-1", "Anna Maria Lopez", "US"), art)
    assert (m["match_type"], m["reason_code"], m["strength"], m["country_check"]) == (
        "id", "same_id", "strong", "not_applicable")
    assert m["reason"] == media.REASON_SENTENCES["same_id"]


def test_country_comparison_is_case_insensitive_and_missing_is_unknown():
    art = article(subject_country="US")
    assert media.classify(party("CP-1", "Anna Maria Lopez", "us"), art)["country_check"] == "same"
    assert media.classify(party("CP-1", "Anna Maria Lopez", None), art)["country_check"] == "unknown"
    assert media.classify(party("CP-1", "Anna Maria Lopez", "DE"), art)["strength"] == "weak"
    no_country = article()
    assert media.classify(party("CP-1", "Anna Maria Lopez", "DE"), no_country)["country_check"] == "unknown"


def test_possible_with_different_country_is_weak():
    m = media.classify(party("CP-1", "Anna Lopez", "DE"), article(subject_country="US"))
    assert (m["match_type"], m["strength"], m["country_check"]) == ("possible", "weak", "different")


# ---- decoys and privacy -------------------------------------------------

def test_surname_decoys_return_nothing(corpus):
    assert one(corpus, party("CUST-0100", "Tony Vazquez", "US", "customer")) == []
    assert one(corpus, party("CP-00110", "Sara Fuller", "US")) == []


def test_every_reason_is_a_fixed_sentence_without_names(corpus):
    parties = [party("CUST-0114", "Erik Popeson", "US", "customer"),
               party("CP-00001", "Justin Allen", "US"),
               party("CP-00002", "Allison Hill", "ES"),
               party("CP-00005", "Kara Schmidt", "US"),
               party("CP-00009", "Newton Ltd", "BR"),
               party("CP-00007", "Brewer-Henry", "US")]
    matches = media.screen_parties(parties, corpus)
    assert len(matches) == 6
    allowed = {s + c for s in media.REASON_SENTENCES.values() for c in media.COUNTRY_SUFFIX.values()}
    names = {t for p in parties for t in media.normalize_name(p["name"])}
    for m in matches:
        assert m["reason"] in allowed
        low = (m["reason"] + m["reason_code"]).lower()
        assert not any(t in low for t in names)
        assert not any(p["name"].lower() in json.dumps(m).lower() for p in parties if p["name"] not in m["headline"])


def test_match_does_not_copy_party_name():
    m = media.classify(party("CP-1", "Anna Maria Lopez"), article())
    assert "Lopez" not in json.dumps(m)


# ---- corpus loading -----------------------------------------------------

def write_corpus(path: Path, mutate=None):
    c = copy.deepcopy(media.load_corpus(media.DEFAULT_CORPUS_PATH))
    if mutate:
        mutate(c)
    path.write_text(json.dumps(c), encoding="utf-8")
    return path


def test_load_corpus_roundtrip_and_all_sources_mock(corpus, tmp_path):
    p = write_corpus(tmp_path / "c.json")
    assert media.load_corpus(p) == corpus
    assert all(a["source"].endswith("(mock)") for a in corpus["articles"])
    assert corpus["synthetic"] is True


def test_load_corpus_rejects_invalid_files(tmp_path):
    p = write_corpus(tmp_path / "c.json", lambda c: c.pop("disclaimer"))
    with pytest.raises(media.MediaCorpusError, match="disclaimer"):
        media.load_corpus(p)
    p = write_corpus(tmp_path / "c2.json", lambda c: c["articles"][2].pop("headline"))
    with pytest.raises(media.MediaCorpusError, match=r"MEDIA-0003.*headline"):
        media.load_corpus(p)
    p = write_corpus(tmp_path / "c3.json", lambda c: c.update(synthetic=False))
    with pytest.raises(media.MediaCorpusError, match="synthetic"):
        media.load_corpus(p)


def test_load_corpus_missing_file_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        media.load_corpus(tmp_path / "nope.json")


def test_validate_rejects_non_list_subject_names_and_non_object(corpus):
    bad = copy.deepcopy(corpus)
    bad["articles"][0]["subject_names"] = "Erik"
    with pytest.raises(media.MediaCorpusError, match=r"MEDIA-0001.*subject_names"):
        media.validate_corpus(bad)
    with pytest.raises(media.MediaCorpusError):
        media.validate_corpus([])


# ---- media_directory ----------------------------------------------------

def test_media_directory_local_default_and_override(tmp_path):
    assert data.media_directory({"backend": "local"}) == data.REPO_ROOT / "media"
    assert data.media_directory({}) == data.REPO_ROOT / "media"
    assert data.media_directory({"backend": "local", "media_dir": str(tmp_path)}) == tmp_path
    assert data.media_directory({"media_dir": "other/media"}) == data.REPO_ROOT / "other" / "media"


def test_media_directory_aws_downloads_when_absent(tmp_path, monkeypatch):
    calls = []

    def fake(config, prefix, dest, suffix):
        calls.append((prefix, Path(dest), suffix))
        Path(dest).mkdir(parents=True, exist_ok=True)
        (Path(dest) / media.CORPUS_FILE).write_text("{}", encoding="utf-8")

    monkeypatch.setattr(data, "_download_prefix", fake)
    cfg = {"backend": "aws", "cache_dir": str(tmp_path)}
    out = data.media_directory(cfg)
    assert out == tmp_path / "media"
    assert calls == [("media/", tmp_path / "media", ".json")]
    assert data.media_directory(cfg) == out  # cached copy: no second download
    assert len(calls) == 1


def test_media_directory_aws_uses_existing_cache_without_download(tmp_path, monkeypatch):
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / media.CORPUS_FILE).write_text("{}", encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("must not download")

    monkeypatch.setattr(data, "_download_prefix", boom)
    assert data.media_directory({"backend": "aws", "cache_dir": str(tmp_path)}) == tmp_path / "media"


# ---- corpus_fingerprint -------------------------------------------------

def test_corpus_fingerprint_changes_with_file(tmp_path):
    cfg = {"backend": "local", "media_dir": str(tmp_path)}
    assert media.corpus_fingerprint(cfg) == "missing"
    f = tmp_path / media.CORPUS_FILE
    f.write_text("{}", encoding="utf-8")
    first = media.corpus_fingerprint(cfg)
    assert first != "missing" and media.corpus_fingerprint(cfg) == first
    f.write_text('{"a": 1}', encoding="utf-8")  # size changes
    second = media.corpus_fingerprint(cfg)
    assert second != first
    f.write_text('{"a": 2}', encoding="utf-8")  # same size, new mtime
    import os
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert media.corpus_fingerprint(cfg) != second


def test_corpus_fingerprint_aws_uses_cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "_download_prefix", lambda *a, **k: None)
    cfg = {"backend": "aws", "cache_dir": str(tmp_path)}
    assert media.corpus_fingerprint(cfg) == "missing"
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / media.CORPUS_FILE).write_text("{}", encoding="utf-8")
    assert media.corpus_fingerprint(cfg) != "missing"
