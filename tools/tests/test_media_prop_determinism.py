"""Property test for mock adverse-media screening determinism."""
import copy
import random

from tools import media

WORDS = ["alpha", "bravo", "carol", "delta", "echo", "foxtrot", "grace", "henry",
         "iris", "jonas", "kira", "lena"]
ITERATIONS = 200


def _name(rng):
    return " ".join(rng.choice(WORDS) for _ in range(rng.randint(0, 4)))


def _corpus(rng):
    articles = []
    for i in range(rng.randint(0, 8)):
        articles.append({
            "article_id": f"MEDIA-{i:04d}",
            "headline": "h",
            "source": "s",
            "published": f"2026-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}",
            "category": "fraud",
            "summary": "x",
            "subject_names": [_name(rng) for _ in range(rng.randint(0, 3))],
            "subject_ids": [f"CUST-{rng.randint(1, 6):04d}" for _ in range(rng.randint(0, 2))],
        })
    return {"synthetic": True, "disclaimer": "Synthetic.", "articles": articles}


# Feature: media-and-feedback, Property 12: Screening is deterministic and side-effect free on inputs
# **Validates: Requirements 9.8**
def test_screen_deterministic_and_corpus_unchanged():
    rng = random.Random(12)
    for _ in range(ITERATIONS):
        corpus = _corpus(rng)
        before = copy.deepcopy(corpus)
        cid = f"CUST-{rng.randint(1, 8):04d}"
        name = _name(rng)
        first = media.screen(cid, name, corpus)
        second = media.screen(cid, name, corpus)
        assert first == second
        assert corpus == before


def test_screen_default_corpus_deterministic():
    assert media.screen("CUST-0001", "Alpha Bravo") == media.screen("CUST-0001", "Alpha Bravo")
