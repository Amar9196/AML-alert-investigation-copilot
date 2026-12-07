"""Property 8: corpus validation names the offending article and field.

Standard-library random with a fixed seed; no network.
"""
import copy
import random
import string

import pytest

from tools.media import REQUIRED_FIELDS, MediaCorpusError, validate_corpus

ITERATIONS = 200
SEED = 8


def _word(rng, n=6):
    return "".join(rng.choice(string.ascii_lowercase) for _ in range(n))


def _article(rng, i):
    return {
        "article_id": f"MEDIA-{i:04d}",
        "headline": _word(rng, 10),
        "source": _word(rng, 8),
        "published": f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
        "category": rng.choice(["fraud", "sanctions", "corruption"]),
        "summary": _word(rng, 20),
        "subject_names": [f"{_word(rng)} {_word(rng)}" for _ in range(rng.randint(0, 2))],
        "subject_ids": [f"CUST-{rng.randint(1, 200):04d}" for _ in range(rng.randint(0, 2))],
    }


def _corpus(rng):
    n = rng.randint(1, 10)
    return {"synthetic": True, "disclaimer": "Synthetic data.",
            "articles": [_article(rng, i) for i in range(n)]}


def test_property_8_validation_names_article_and_field():
    # Feature: media-and-feedback, Property 8: Corpus validation names the offending article and field
    # Validates: Requirements 8.6
    rng = random.Random(SEED)
    for _ in range(ITERATIONS):
        corpus = _corpus(rng)
        validate_corpus(corpus)  # valid before corruption

        bad = copy.deepcopy(corpus)
        if rng.random() < 0.2:
            bad["synthetic"] = False
            with pytest.raises(MediaCorpusError) as exc:
                validate_corpus(bad)
            assert "synthetic" in str(exc.value)
            continue

        idx = rng.randrange(len(bad["articles"]))
        field = rng.choice(REQUIRED_FIELDS)
        article_id = bad["articles"][idx]["article_id"]
        del bad["articles"][idx][field]
        with pytest.raises(MediaCorpusError) as exc:
            validate_corpus(bad)
        msg = str(exc.value)
        assert field in msg
        if field == "article_id":
            # The ID itself is gone, so the article is identified by position.
            assert f"index {idx}" in msg
        else:
            assert article_id in msg
