"""Validate the real mock media corpus file (Requirements 8.1-8.5).

Reads media/media_corpus.json directly; does not import tools.media.
"""

import json
import re
from datetime import date
from pathlib import Path

import pytest

CORPUS_PATH = Path(__file__).resolve().parents[2] / "media" / "media_corpus.json"
REQUIRED = (
    "article_id",
    "headline",
    "source",
    "published",
    "category",
    "summary",
    "subject_names",
    "subject_ids",
)


def _norm(name: str) -> list[str]:
    return sorted(re.sub(r"[^\w\s]", " ", name.lower()).split())


@pytest.fixture(scope="module")
def corpus() -> dict:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def articles(corpus) -> list[dict]:
    return corpus["articles"]


def test_file_location():
    assert CORPUS_PATH.name == "media_corpus.json"
    assert CORPUS_PATH.parent.name == "media"
    assert CORPUS_PATH.is_file()


def test_top_level_flags(corpus):
    assert corpus["synthetic"] is True
    assert isinstance(corpus["disclaimer"], str) and corpus["disclaimer"].strip()
    assert isinstance(corpus["articles"], list) and corpus["articles"]


def test_articles_have_required_fields_and_formats(articles):
    ids = set()
    for a in articles:
        for field in REQUIRED:
            assert field in a, f"{a.get('article_id')} missing {field}"
        assert re.fullmatch(r"MEDIA-\d{4}", a["article_id"])
        date.fromisoformat(a["published"])
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", a["published"])
        for f in ("headline", "source", "category", "summary"):
            assert isinstance(a[f], str) and a[f].strip()
        for f in ("subject_names", "subject_ids"):
            assert isinstance(a[f], list)
            assert all(isinstance(x, str) and x.strip() for x in a[f])
        assert a["subject_names"] or a["subject_ids"]
        ids.add(a["article_id"])
    assert len(ids) == len(articles)


def test_every_source_is_marked_mock(articles):
    assert all(a["source"].endswith("(mock)") for a in articles)


def test_coverage_cases(articles):
    # ID match: an article with a customer ID subject.
    assert any(
        re.fullmatch(r"CUST-\d{4}", i) for a in articles for i in a["subject_ids"]
    )
    names = [n for a in articles for n in a["subject_names"]]
    # Exact name: plain "First Last" form.
    assert any(re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", n) for n in names)
    # Case/punctuation variant: normalises to the same tokens as a plain
    # name form but is written differently (e.g. "BENDER, KAREN").
    assert any(re.search(r"[,.;]|^[^a-z]*$", n) and n != n.title() for n in names)
    # Possible match through a middle name: three-token name.
    assert any(len(_norm(n)) >= 3 for n in names)
    # Decoy: a surname shared with another subject but different first name,
    # or a subject whose ID is absent and whose surname is common.
    surnames = [_norm(n) for n in names]
    assert any("vazquez" in s for s in surnames)
