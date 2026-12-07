"""Unit tests for components.media_rows column order and content (Req 10.3)."""
from __future__ import annotations

import pytest

from app import components

EXPECTED = list(components.MEDIA_COLUMNS)


def _match(i: int = 1, **extra) -> dict:
    base = {
        "article_id": f"ART-{i:04d}",
        "match_type": "exact",
        "source": "Mock Daily",
        "published": "2026-06-01",
        "category": "fraud",
        "headline": f"Headline {i}",
        "extra_field": "ignored",
    }
    base.update(extra)
    return base


def test_columns_constant_order():
    assert list(components.MEDIA_COLUMNS) == [
        "party_kind", "party_id", "article_id", "match_type", "strength", "reason",
        "country_check", "source", "published", "category", "headline", "disposition",
    ]


def test_none_disposition_becomes_empty_string():
    assert components.media_rows([_match(1, disposition=None)])[0]["disposition"] == ""


def test_rows_have_exact_columns_in_order():
    rows = components.media_rows([_match(1), _match(2)])
    assert len(rows) == 2
    for row in rows:
        assert list(row.keys()) == EXPECTED


def test_content_preserved_and_extra_keys_dropped():
    row = components.media_rows([_match(7, headline="<b>x</b>")])[0]
    assert row["article_id"] == "ART-0007"
    assert row["headline"] == "<b>x</b>"
    assert "extra_field" not in row


def test_missing_keys_become_empty_string():
    row = components.media_rows([{"article_id": "ART-1"}])[0]
    assert list(row.keys()) == EXPECTED
    assert row["article_id"] == "ART-1"
    assert all(row[c] == "" for c in EXPECTED if c != "article_id")


def test_empty_input():
    assert components.media_rows([]) == []


def test_input_order_preserved():
    ids = [f"ART-{i}" for i in (3, 1, 2)]
    rows = components.media_rows([_match(i, article_id=a) for i, a in enumerate(ids)])
    assert [r["article_id"] for r in rows] == ids


@pytest.mark.parametrize(
    "matches",
    [
        [],
        [{}],
        [{"score": "1"}, {"headline": "h", "article_id": "A"}],
        [{c: c for c in reversed(EXPECTED)}],
        [_match(1), {"extra": "x"}, _match(2)],
    ],
)
def test_any_match_list_yields_fixed_columns(matches):
    rows = components.media_rows(matches)
    assert len(rows) == len(matches)
    for row, m in zip(rows, matches):
        assert list(row.keys()) == EXPECTED
        for c in EXPECTED:
            assert row[c] == m.get(c, "")
