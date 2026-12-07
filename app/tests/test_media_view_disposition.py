import pytest

from app import media_view as mv
from contracts import validate

MATCH = {"party_kind": "customer", "party_id": "CUST-0001", "article_id": "MEDIA-0001",
         "match_type": "exact", "strength": "strong", "disposition": None}


@pytest.mark.parametrize("verdict", mv.VERDICTS)
def test_build_disposition_validates(verdict):
    payload = mv.build_disposition("ALT-0001", MATCH, verdict, "checked the source")
    validate("MediaDisposition", payload)
    assert payload["match_type"] == "exact" and payload["strength"] == "strong"


@pytest.mark.parametrize("verdict,reason", [
    ("maybe", "ok"), ("true_match", ""), ("true_match", "  \n\t"), ("true_match", "x" * 501),
])
def test_build_disposition_rejects(verdict, reason):
    with pytest.raises(mv.DispositionError):
        mv.build_disposition("ALT-0001", MATCH, verdict, reason)


def test_build_disposition_accepts_500_chars():
    validate("MediaDisposition", mv.build_disposition("ALT-0001", MATCH, "true_match", "x" * 500))


def test_display_rows_disposition_labels():
    rows = mv.display_rows([dict(MATCH), dict(MATCH, disposition="true_match"),
                            dict(MATCH, disposition="false_positive")])
    assert [r["disposition"] for r in rows] == ["open", "true match", "false positive"]
