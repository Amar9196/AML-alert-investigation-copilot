"""Property test for media screening order and strongest-match-wins (synthetic data only)."""
import random

from tools.media import MATCH_RANK, STRENGTH_RANK, screen

# Feature: media-and-feedback, Property 11: Strongest match wins, sort order is total and stable
# **Validates: Requirements 9.5, 9.6**

SEED = 1105
ITERATIONS = 200
FIRST = ["alpha", "bravo", "carol", "delta", "echo", "foxtrot", "gamma", "hotel"]
LAST = ["smith", "jones", "klein", "lopez", "moore", "nash", "owens", "price"]


def _article(rng, idx, cid, tokens):
    """Build an article that qualifies for a randomly chosen set of match types."""
    kinds = {k for k in ("id", "exact", "possible") if rng.random() < 0.5}
    ids, names = [], []
    if "id" in kinds:
        ids.append(cid)
    else:
        ids.append("CUST-9999")
    if "exact" in kinds:
        names.append(" ".join(reversed(tokens)).title())
    if "possible" in kinds:
        names.append(" ".join(tokens) + " Junior")  # strict superset of customer tokens
    if not names:
        names.append("Nobody Else")
    strongest = min(kinds, key=MATCH_RANK.get) if kinds else None
    art = {
        "article_id": f"MEDIA-{idx:04d}",
        "headline": "h", "source": "s",
        "published": f"2025-{rng.randint(1, 3):02d}-{rng.randint(1, 3):02d}",
        "category": "c", "summary": "x",
        "subject_names": names, "subject_ids": ids,
    }
    return art, strongest


def test_strongest_match_wins_and_order_is_total():
    rng = random.Random(SEED)
    for _ in range(ITERATIONS):
        cid = "CUST-0001"
        tokens = [rng.choice(FIRST), rng.choice(LAST)]
        name = " ".join(tokens).title()
        built = [_article(rng, i, cid, tokens) for i in range(rng.randint(1, 12))]
        rng.shuffle(built)
        corpus = {"synthetic": True, "disclaimer": "d",
                  "articles": [a for a, _ in built]}
        expected_type = {a["article_id"]: s for a, s in built if s}
        pub = {a["article_id"]: a["published"] for a, _ in built}

        result = screen(cid, name, corpus)

        ids = [m["article_id"] for m in result]
        assert len(ids) == len(set(ids)), "article reported more than once"
        assert set(ids) == set(expected_type)
        for m in result:
            assert m["match_type"] == expected_type[m["article_id"]]

        # Reference sort: strength asc, match rank asc, published desc (via negated ordinal), article_id asc.
        def ordinal(p):
            y, mo, d = (int(x) for x in p.split("-"))
            return y * 10000 + mo * 100 + d

        reference = sorted(
            result,
            key=lambda m: (STRENGTH_RANK[m["strength"]], MATCH_RANK[m["match_type"]], -ordinal(pub[m["article_id"]]),
                           m["article_id"]),
        )
        assert result == reference
