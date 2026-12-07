"""Property test for media.match_article possible matches and their negative space.

Standard-library random with a fixed seed; no third-party property library.
"""
import random

from tools.media import match_article, normalize_name

ITERATIONS = 200
VOCAB = [f"tok{chr(97 + i)}{chr(97 + j)}" for i in range(10) for j in range(10)]
CUSTOMER_ID = "CUST-0001"


def _article(subject_name):
    return {"article_id": "ART-X", "subject_names": [subject_name], "subject_ids": ["CUST-9999"]}


def _name(rng, tokens):
    tokens = list(tokens)
    rng.shuffle(tokens)
    return " ".join(tokens)


# Feature: media-and-feedback, Property 10: Possible matches and their negative space
# **Validates: Requirements 9.4, 9.7**
def test_strict_subset_with_two_or_more_tokens_is_possible():
    rng = random.Random(1004)
    for _ in range(ITERATIONS):
        small_n = rng.randint(2, 4)
        extra_n = rng.randint(1, 3)
        picked = rng.sample(VOCAB, small_n + extra_n)
        small, big = picked[:small_n], picked
        small_name, big_name = _name(rng, small), _name(rng, big)
        # Customer name is the smaller set, article subject the larger.
        assert match_article(CUSTOMER_ID, normalize_name(small_name),
                             _article(big_name)) == "possible"
        # Customer name is the larger set, article subject the smaller.
        assert match_article(CUSTOMER_ID, normalize_name(big_name),
                             _article(small_name)) == "possible"


# Feature: media-and-feedback, Property 10: Possible matches and their negative space
# **Validates: Requirements 9.4, 9.7**
def test_single_shared_token_with_disjoint_rest_is_no_match():
    rng = random.Random(1007)
    for _ in range(ITERATIONS):
        a_extra = rng.randint(0, 3)
        b_extra = rng.randint(0, 3)
        if a_extra == 0 and b_extra == 0:
            b_extra = 1  # identical single-token names would be an exact match
        picked = rng.sample(VOCAB, 1 + a_extra + b_extra)
        shared, a_rest, b_rest = picked[0], picked[1:1 + a_extra], picked[1 + a_extra:]
        a_name = _name(rng, [shared] + a_rest)
        b_name = _name(rng, [shared] + b_rest)
        assert match_article(CUSTOMER_ID, normalize_name(a_name), _article(b_name)) is None
        assert match_article(CUSTOMER_ID, normalize_name(b_name), _article(a_name)) is None
