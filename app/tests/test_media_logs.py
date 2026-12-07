"""Media screening never sends a customer name to a logger.

**Validates: Requirements 11.4, 11.5**

Screens a customer with a distinctive name against a matching corpus and against corrupted
corpora, with all loggers captured at DEBUG, and asserts no log record (message, args or
exception text) contains the name. Any record from the amlcp loggers must be a fixed step
line or an alert ID line.
"""
import json
import logging
import re

import pytest
from tools import media
from tools.media import MediaCorpusError, screen

NAME = "Zephyrina Quixotely-Vandermolen"
CUSTOMER_ID = "CUST-9999"
FRAGMENTS = ("zephyrina", "quixotely", "vandermolen")
ALLOWED = (
    re.compile(r"^step=\w+( \w+=\S+)*$"),
    re.compile(r"^alert=ALT-\d{4}( step=\w+)?( matches=\d+)?( \w+)*$"),
)


def _article(article_id: str, names: list[str], ids: list[str]) -> dict:
    return {
        "article_id": article_id, "headline": "Synthetic headline", "source": "Mock Wire",
        "published": "2026-01-01", "category": "fraud", "summary": "Synthetic summary.",
        "subject_names": names, "subject_ids": ids,
    }


def _corpus(*articles: dict) -> dict:
    return {"synthetic": True, "disclaimer": "Synthetic data.", "articles": list(articles)}


def _texts(caplog) -> list[str]:
    return [r.getMessage() + " " + str(r.args or "") + " " + (r.exc_text or "") for r in caplog.records]


def _assert_clean(caplog) -> None:
    for text in _texts(caplog):
        lowered = text.lower()
        assert NAME not in text
        assert not any(f in lowered for f in FRAGMENTS), text
    for record in caplog.records:
        if record.name.startswith("amlcp"):
            line = record.getMessage()
            assert any(p.match(line) for p in ALLOWED), line


def test_matching_screen_logs_no_customer_name(caplog):
    caplog.set_level(logging.DEBUG)
    corpus = _corpus(
        _article("MEDIA-0001", [NAME], []),
        _article("MEDIA-0002", ["Other Person"], [CUSTOMER_ID]),
        _article("MEDIA-0003", [f"{NAME} Junior"], []),
    )
    matches = screen(CUSTOMER_ID, NAME, corpus)
    assert {m["match_type"] for m in matches} == {"id", "exact", "possible"}
    _assert_clean(caplog)


def test_no_match_screen_logs_no_customer_name(caplog):
    caplog.set_level(logging.DEBUG)
    assert screen(CUSTOMER_ID, NAME, _corpus(_article("MEDIA-0001", ["Nobody Here"], []))) == []
    _assert_clean(caplog)


@pytest.mark.parametrize("breaker", [
    lambda c: c.update(synthetic=False),
    lambda c: c["articles"][0].pop("headline"),
    lambda c: c["articles"][0].update(subject_names="not a list"),
    lambda c: c.update(articles="oops"),
])
def test_corrupted_corpus_error_does_not_contain_name(caplog, breaker):
    caplog.set_level(logging.DEBUG)
    corpus = _corpus(_article("MEDIA-0001", [NAME], [CUSTOMER_ID]))
    breaker(corpus)
    with pytest.raises(MediaCorpusError) as info:
        screen(CUSTOMER_ID, NAME, corpus)
    assert not any(f in str(info.value).lower() for f in FRAGMENTS)
    _assert_clean(caplog)


def test_unreadable_corpus_file_logs_no_customer_name(caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "corpus.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        media.load_corpus(path)
    with pytest.raises(OSError):
        media.load_corpus(tmp_path / "missing.json")
    _assert_clean(caplog)
