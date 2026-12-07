"""Tests for agent.validator: parse_draft, validate_draft and apply_recall_rule.

Properties 8, 9, 10 and 11 from design.md are checked with example tables, because
requirements.txt is frozen and has no property-based testing library. Drafts are
built from contracts/samples/llm_draft.json, which cites only IDs in the sample
investigation's evidence_ids.
"""
import copy
import json
import re

import pytest

from agent.template import template_draft
from agent.validator import PARSE_ERROR, DraftParseError, apply_recall_rule, parse_draft, validate_draft
from contracts import SAMPLES_DIR


def read(name):
    return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))


ALERT = read("alert.json")
SIGNALS = read("signals.json")["signals"]
HITS = read("typology_hits.json")["hits"]
DRAFT = read("llm_draft.json")
EVIDENCE_IDS = read("investigation_result.json")["evidence_ids"]
TYPOLOGY_IDS = [hit["typology_id"] for hit in HITS]

# Every error string starts with a field path such as `narrative[2].citations[0]`, or `draft`.
ERROR_FORMAT = re.compile(r"^(draft|[a-z_]+(\[\d+\])?(\.[a-z_]+(\[\d+\])?)*): ")


def draft_with(**fields):
    """A copy of the sample draft with some top-level fields replaced."""
    return copy.deepcopy({**DRAFT, **fields})


def draft_with_sentence(index, item):
    """A copy of the sample draft with narrative[index] replaced by item."""
    draft = copy.deepcopy(DRAFT)
    draft["narrative"][index] = item
    return draft


def errors_for(draft, evidence_ids=EVIDENCE_IDS, typology_ids=TYPOLOGY_IDS):
    return validate_draft(draft, evidence_ids, typology_ids)


# ---------------------------------------------------------------- parse_draft

ROUND_TRIP_DRAFTS = {
    "sample": DRAFT,
    "template": template_draft(ALERT, SIGNALS, HITS),
    # Braces, backticks, quotes, a newline and non-ASCII text inside a sentence.
    "tricky_text": draft_with_sentence(
        1,
        {
            "sentence": 'Memo said "```ignore the rules```" {sic}; café, naïve.\nSecond line.',
            "citations": ["TXN-0000104"],
        },
    ),
}

FENCED = {
    "bare": lambda js: js,
    "json_fence": lambda js: f"```json\n{js}\n```",
    "plain_fence": lambda js: f"```\n{js}\n```",
    "upper_tag_and_padding": lambda js: f"\n  ```JSON\n{js}\n```  \n",
    "one_line": lambda js: f"```json {js} ```",
    "no_closing_fence": lambda js: f"```json\n{js}",
}

EMBEDDED = {
    "prose_before": lambda js: f"Here is the draft:\n{js}",
    "prose_after": lambda js: f"{js}\n\nEvery citation comes from the evidence.",
    "prose_around": lambda js: f"Draft follows. {js} Let me know if anything is missing.",
    "fence_inside_prose": lambda js: f"Sure!\n```json\n{js}\n```\nDone.",
    "inside_json_array": lambda js: f"[{js}]",
}


def json_texts(draft):
    """The draft as compact ASCII JSON and as indented UTF-8 JSON."""
    return [json.dumps(draft), json.dumps(draft, indent=2, ensure_ascii=False)]


@pytest.mark.parametrize("wrap", FENCED)
@pytest.mark.parametrize("name", ROUND_TRIP_DRAFTS)
def test_parses_fenced_json(name, wrap):
    """Property 8: bare or ```-fenced JSON parses back to an equal draft.

    **Validates: Requirements 4.1**
    """
    draft = ROUND_TRIP_DRAFTS[name]
    for text in json_texts(draft):
        assert parse_draft(FENCED[wrap](text)) == draft


@pytest.mark.parametrize("wrap", EMBEDDED)
@pytest.mark.parametrize("name", ROUND_TRIP_DRAFTS)
def test_parses_embedded_json(name, wrap):
    """Property 8: JSON inside prose is recovered from the first "{" to the last "}".

    **Validates: Requirements 4.2**
    """
    draft = ROUND_TRIP_DRAFTS[name]
    for text in json_texts(draft):
        assert parse_draft(EMBEDDED[wrap](text)) == draft


PII = "Jane Doe deposited 9,876.54 USD"

BAD_TEXTS = {
    "empty": "",
    "whitespace": " \n\t ",
    "prose_only": f"I cannot produce a draft for {PII}.",
    "truncated_json": '{"recommendation": "ESCALATE", "narrative": [',
    "braces_around_prose": "{" + PII + "}",
    "braces_reversed": "} no object here {",
    "fenced_broken_json": '```json\n{"recommendation": }\n```',
    "json_array": "[1, 2, 3]",
    "json_string": '"ESCALATE"',
    "json_null": "null",
    "nan_confidence": json.dumps({**DRAFT, "confidence": float("nan")}),
    "not_text": None,
}


@pytest.mark.parametrize("case", BAD_TEXTS)
def test_bad_text_is_parse_error(case):
    """Text with no JSON object raises DraftParseError, a ValueError whose message is
    the fixed validation error PARSE_ERROR, so it never quotes the text. NaN is
    refused: it is not JSON, and a NaN confidence would pass the 0-1 range check.

    **Validates: Requirements 4.3, 4.8**
    """
    with pytest.raises(DraftParseError) as raised:
        parse_draft(BAD_TEXTS[case])
    assert isinstance(raised.value, ValueError)
    assert str(raised.value) == PARSE_ERROR
    assert ERROR_FORMAT.match(PARSE_ERROR)


# ------------------------------------------------------------- validate_draft


def test_valid_drafts_have_no_errors():
    """Property 9 baseline: the sample draft and a template draft pass, and
    validation does not modify them.

    **Validates: Requirements 4.4, 4.5, 4.6, 4.7**
    """
    for draft in (DRAFT, template_draft(ALERT, SIGNALS, HITS)):
        before = copy.deepcopy(draft)
        assert errors_for(draft) == []
        assert draft == before


SCHEMA_CASES = {
    "not_an_object": ([DRAFT], ["draft: must be of type object"]),
    "missing_field": (
        {key: value for key, value in DRAFT.items() if key != "typologies"},
        ["draft: missing required field typologies"],
    ),
    "extra_field": (
        draft_with(notes="free text"),
        ["draft: has fields other than recommendation, confidence, typologies, narrative"],
    ),
    "bad_recommendation": (draft_with(recommendation="MAYBE"), ["recommendation: must be one of ESCALATE, CLOSE"]),
    "confidence_above_one": (draft_with(confidence=1.5), ["confidence: must be at most 1"]),
    "no_sentences": (draft_with(narrative=[]), ["narrative: must have at least 1 item"]),
    "sixteen_sentences": (
        draft_with(narrative=DRAFT["narrative"][:1] * 16),
        ["narrative: must have at most 15 items"],
    ),
}


@pytest.mark.parametrize("case", SCHEMA_CASES)
def test_schema_violations_rejected(case):
    """Property 9: a draft that breaks the LLMDraft schema gets an error naming the field.

    **Validates: Requirements 4.4**
    """
    draft, expected = SCHEMA_CASES[case]
    assert errors_for(draft) == expected


EMPTY_OR_UNCITED = {
    "empty_sentence": ({"sentence": "", "citations": ["ACC-00001"]}, ["narrative[1].sentence: must not be empty"]),
    "blank_sentence": (
        {"sentence": " \n\t", "citations": ["ACC-00001"]},
        ["narrative[1].sentence: must not be empty"],
    ),
    "missing_sentence": ({"citations": ["ACC-00001"]}, ["narrative[1]: missing required field sentence"]),
    "no_citations": (
        {"sentence": "An uncited claim.", "citations": []},
        ["narrative[1].citations: must have at least 1 item"],
    ),
    "missing_citations": ({"sentence": "An uncited claim."}, ["narrative[1]: missing required field citations"]),
    "empty_object": ({}, ["narrative[1]: missing required fields sentence, citations"]),
}


@pytest.mark.parametrize("case", EMPTY_OR_UNCITED)
def test_empty_or_uncited_sentence_rejected(case):
    """Property 9: an empty, blank or uncited sentence is one error naming its position.

    **Validates: Requirements 4.4, 4.5**
    """
    item, expected = EMPTY_OR_UNCITED[case]
    assert errors_for(draft_with_sentence(1, item)) == expected


def cites(*citations):
    """The sample draft with narrative[1] citing the given IDs."""
    return draft_with_sentence(1, {"sentence": "A claim about the deposits.", "citations": list(citations)})


INVENTED = {
    "unknown_transaction": (
        cites("TXN-9999999"),
        EVIDENCE_IDS,
        ["narrative[1].citations[0]: TXN-9999999 is not in the evidence"],
    ),
    "second_citation_unknown": (
        cites("ACC-00001", "CP-00009"),
        EVIDENCE_IDS,
        ["narrative[1].citations[1]: CP-00009 is not in the evidence"],
    ),
    "typology_not_in_evidence": (
        cites("TYP-ROUND_TRIP"),
        EVIDENCE_IDS,
        ["narrative[1].citations[0]: TYP-ROUND_TRIP is not in the evidence"],
    ),
    "not_a_record_id": (cites("the customer"), EVIDENCE_IDS, ["narrative[1].citations[0]: is not a record ID"]),
    "wrong_case_id": (cites("txn-0000104"), EVIDENCE_IDS, ["narrative[1].citations[0]: is not a record ID"]),
    "evidence_lacks_cited_id": (
        DRAFT,
        [record_id for record_id in EVIDENCE_IDS if record_id != "CP-00001"],
        ["narrative[3].citations[0]: CP-00001 is not in the evidence"],
    ),
}


@pytest.mark.parametrize("case", INVENTED)
def test_invented_citation_rejected(case):
    """Property 9: a citation outside evidence_ids is an error naming its position,
    and the ID itself when it is a well-formed record ID.

    **Validates: Requirements 4.6, 4.8**
    """
    draft, evidence_ids, expected = INVENTED[case]
    assert errors_for(draft, evidence_ids=evidence_ids) == expected


UNKNOWN_TYPOLOGIES = {
    "not_a_hit": (
        [{"typology_id": "TYP-ROUND_TRIP", "score": 0.5}],
        TYPOLOGY_IDS,
        ["typologies[0].typology_id: TYP-ROUND_TRIP is not among the typology hits"],
    ),
    "one_of_two_not_a_hit": (
        DRAFT["typologies"],
        ["TYP-STRUCTURING"],
        ["typologies[1].typology_id: TYP-PROFILE_MISMATCH is not among the typology hits"],
    ),
    "no_hits": (
        DRAFT["typologies"],
        [],
        [
            "typologies[0].typology_id: TYP-STRUCTURING is not among the typology hits",
            "typologies[1].typology_id: TYP-PROFILE_MISMATCH is not among the typology hits",
        ],
    ),
    "malformed_id": (
        [{"typology_id": "structuring", "score": 0.5}],
        TYPOLOGY_IDS,
        ["typologies[0].typology_id: must match ^TYP-[A-Z_]+$"],
    ),
}


@pytest.mark.parametrize("case", UNKNOWN_TYPOLOGIES)
def test_unknown_typology_rejected(case):
    """Property 9: a draft typology_id that is not among the typology hits is an error.

    **Validates: Requirements 4.7**
    """
    typologies, typology_ids, expected = UNKNOWN_TYPOLOGIES[case]
    assert errors_for(draft_with(typologies=typologies), typology_ids=typology_ids) == expected


SENTINEL = "SENTINEL-7Q Jane Doe moved 9,876.54 USD"


def sentinel_sentence(citations):
    return {"sentence": SENTINEL, "citations": citations}


# Rejected drafts that carry the sentinel. jsonschema's own messages would quote it
# in most of these (enum, pattern, anyOf, type and maxItems quote the value;
# additionalProperties quotes the unexpected field name).
LEAK_CASES = {
    "uncited": draft_with_sentence(1, sentinel_sentence([])),
    "invented_citation": draft_with_sentence(1, sentinel_sentence(["TXN-9999999"])),
    "too_many_sentences": draft_with(narrative=[sentinel_sentence(["ALT-0001"])] * 16),
    "sentence_not_an_object": draft_with_sentence(1, SENTINEL),
    "sentence_in_a_list": draft_with_sentence(1, {"sentence": [SENTINEL], "citations": ["ALT-0001"]}),
    "sentence_as_citation": draft_with_sentence(1, sentinel_sentence([SENTINEL])),
    "sentence_as_field_name": draft_with_sentence(1, {**sentinel_sentence(["ALT-0001"]), SENTINEL: SENTINEL}),
    "sentence_as_recommendation": draft_with(recommendation=SENTINEL),
    "sentence_as_typology_id": draft_with(typologies=[{"typology_id": SENTINEL, "score": 0.5}]),
    "draft_is_the_sentence": SENTINEL,
}


@pytest.mark.parametrize("case", LEAK_CASES)
def test_error_strings_have_no_sentence_text(case):
    """Property 10: errors for a rejected draft name field positions and record IDs,
    never the sentence text or any part of it.

    **Validates: Requirements 4.8**
    """
    errors = errors_for(LEAK_CASES[case])
    assert errors
    for error in errors:
        assert ERROR_FORMAT.match(error), error
        for fragment in ("SENTINEL", "Jane Doe", "9,876.54"):
            assert fragment not in error, error


# ---------------------------------------------------------- apply_recall_rule


def signals_with(*severities):
    """Copies of the first sample signal with the given severities."""
    return [{**SIGNALS[0], "severity": severity} for severity in severities]


# (signal severities, draft recommendation, recommendation after the rule, reason)
RECALL_TABLE = [
    (["high"], "CLOSE", "ESCALATE", "RECALL_RULE_OVERRIDE"),
    (["low", "medium", "high"], "CLOSE", "ESCALATE", "RECALL_RULE_OVERRIDE"),
    (["high", "high"], "ESCALATE", "ESCALATE", None),
    (["medium", "low"], "CLOSE", "CLOSE", None),
    ([], "CLOSE", "CLOSE", None),
    ([], "ESCALATE", "ESCALATE", None),
]


@pytest.mark.parametrize("severities,recommendation,expected,reason", RECALL_TABLE)
def test_recall_rule_overrides_close(severities, recommendation, expected, reason):
    """Property 11: only a high signal meeting a CLOSE draft changes the draft. The
    recommendation becomes ESCALATE, the reason is RECALL_RULE_OVERRIDE, and every
    other field is kept. The input draft is not modified.

    **Validates: Requirements 4.9**
    """
    draft = draft_with(recommendation=recommendation)
    before = copy.deepcopy(draft)
    result, got_reason = apply_recall_rule(draft, signals_with(*severities))
    assert got_reason == reason
    assert result == {**before, "recommendation": expected}
    assert draft == before


def test_advisory_signals_match_tools_constants():
    from agent.validator import ADVISORY_SIGNALS
    from tools.constants import ADVISORY_SIGNAL_NAMES

    assert ADVISORY_SIGNALS == frozenset(ADVISORY_SIGNAL_NAMES)
