"""Unit tests for tools/media.py using the real mock corpus."""
import copy

import pytest

from tools import media


@pytest.fixture(scope="module")
def corpus():
    return media.load_corpus(media.DEFAULT_CORPUS_PATH)


def ids(matches):
    return [(m["article_id"], m["match_type"]) for m in matches]


def test_id_match(corpus):
    assert ids(media.screen("CUST-0114", "Eric Pope", corpus)) == [("MEDIA-0001", "id")]


def test_exact_match(corpus):
    assert ids(media.screen("CUST-0013", "Edward Fuller", corpus)) == [("MEDIA-0002", "exact")]


def test_variant_match_ignores_case_punctuation_order(corpus):
    assert ids(media.screen("CUST-0161", "karen bender", corpus)) == [("MEDIA-0003", "exact")]
    assert ids(media.screen("CUST-0161", "Karen Bender", corpus)) == [("MEDIA-0003", "exact")]


def test_possible_match_by_middle_name(corpus):
    assert ids(media.screen("CUST-0173", "Joshua Cooke", corpus)) == [("MEDIA-0004", "possible")]


def test_decoy_surname_only_does_not_match(corpus):
    assert media.screen("CUST-0100", "Tony Vazquez", corpus) == []
    assert media.screen("CUST-9999", "Marcus Smith", corpus) == []


def test_strongest_match_wins_single_entry(corpus):
    result = media.screen("CUST-0114", "Erik Popeson", corpus)
    assert ids(result) == [("MEDIA-0001", "id")]


def test_sort_order_and_determinism():
    base = {"headline": "h", "source": "s (mock)", "category": "c", "summary": "x",
            "subject_ids": []}
    corpus = {"synthetic": True, "disclaimer": "d", "articles": [
        dict(base, article_id="MEDIA-0001", published="2026-01-01", subject_names=["Ann Lee Roe"]),
        dict(base, article_id="MEDIA-0003", published="2026-02-01", subject_names=["Ann Roe"]),
        dict(base, article_id="MEDIA-0002", published="2026-02-01", subject_names=["Ann Lee Roe"]),
        dict(base, article_id="MEDIA-0004", published="2026-03-01", subject_names=["Ann Roe"],
             subject_ids=["CUST-1"]),
    ]}
    snapshot = copy.deepcopy(corpus)
    first = media.screen("CUST-1", "Ann Roe", corpus)
    assert ids(first) == [("MEDIA-0004", "id"), ("MEDIA-0003", "exact"),
                          ("MEDIA-0002", "possible"), ("MEDIA-0001", "possible")]
    assert media.screen("CUST-1", "Ann Roe", corpus) == first
    assert corpus == snapshot


def test_real_corpus_is_valid(corpus):
    assert corpus["synthetic"] is True
    assert all(a["source"].endswith("(mock)") for a in corpus["articles"])


def test_validate_rejects_non_synthetic(corpus):
    bad = copy.deepcopy(corpus)
    bad["synthetic"] = False
    with pytest.raises(media.MediaCorpusError, match="synthetic"):
        media.validate_corpus(bad)


def test_validate_names_article_and_field(corpus):
    bad = copy.deepcopy(corpus)
    del bad["articles"][2]["summary"]
    with pytest.raises(media.MediaCorpusError) as exc:
        media.validate_corpus(bad)
    assert "MEDIA-0003" in str(exc.value) and "summary" in str(exc.value)


def test_normalize_name():
    assert media.normalize_name("  O'Brien,  Mary-Jane ") == frozenset({"obrien", "maryjane"})


def test_module_imports_are_isolated():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(media.__file__).read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert not names & {"streamlit", "agent", "audit", "app"}


MATCH_KEYS = {"article_id", "party_kind", "party_id", "match_type", "strength", "reason_code",
              "reason", "country_check", "source", "published", "category", "headline",
              "disposition"}


def _party(kind, pid, name, country=None):
    return {"kind": kind, "id": pid, "name": name, "country": country}


def test_match_keys_and_no_name_in_reason(corpus):
    (m,) = media.screen_parties([_party("customer", "CUST-0114", "Eric Pope", "US")], corpus)
    assert set(m) == MATCH_KEYS
    assert (m["strength"], m["reason_code"], m["country_check"]) == ("strong", "same_id", "not_applicable")
    assert m["disposition"] is None and "pope" not in m["reason"].lower()


def test_country_table_with_new_articles(corpus):
    parties = [_party("counterparty", "CP-00001", "Justin Allen", "US"),
               _party("customer", "CUST-0001", "Allison Hill", "ES"),
               _party("counterparty", "CP-00005", "Kara Schmidt", "US"),
               _party("counterparty", "CP-00009", "Newton Ltd", "BR")]
    got = {m["party_id"]: (m["match_type"], m["strength"], m["country_check"], m["reason_code"])
           for m in media.screen_parties(parties, corpus)}
    assert got == {
        "CP-00001": ("exact", "strong", "same", "same_name"),
        "CUST-0001": ("exact", "weak", "different", "same_name"),
        "CP-00005": ("possible", "moderate", "same", "middle_name"),
        "CP-00009": ("exact", "strong", "unknown", "same_name"),
    }


def test_surname_decoy_counterparty(corpus):
    assert media.screen_parties([_party("counterparty", "CP-00110", "Sara Fuller", "US")], corpus) == []


def test_sort_puts_weak_after_moderate(corpus):
    parties = [_party("customer", "CUST-0001", "Allison Hill", "ES"),
               _party("counterparty", "CP-00005", "Kara Schmidt", "US"),
               _party("customer", "CUST-0114", "Eric Pope", "US")]
    assert [m["strength"] for m in media.screen_parties(parties, corpus)] == ["strong", "moderate", "weak"]


def test_apply_dispositions_and_summarize(corpus):
    ms = media.screen_parties([_party("customer", "CUST-0114", "Eric Pope"),
                               _party("customer", "CUST-0001", "Allison Hill", "ES")], corpus)
    out = media.apply_dispositions(ms, [{"party_id": "CUST-0114", "article_id": "MEDIA-0001",
                                         "disposition": "false_positive"}])
    assert [m["disposition"] for m in ms] == [None, None] and out[0]["disposition"] == "false_positive"
    assert media.summarize(out) == {"total": 2, "open": 1, "true_match": 0, "false_positive": 1,
                                    "strongest_match_type": "exact", "strongest_strength": "weak"}


@pytest.mark.parametrize("field,value", [("article_id", "ART-0001"), ("subject_country", "us")])
def test_validate_rejects_bad_id_and_country(corpus, field, value):
    bad = copy.deepcopy(corpus)
    bad["articles"][1][field] = value
    with pytest.raises(media.MediaCorpusError) as exc:
        media.validate_corpus(bad)
    assert field in str(exc.value)
