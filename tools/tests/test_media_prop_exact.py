# Feature: media-and-feedback, Property 9: ID and exact-name matching
# Validates: Requirements 9.2, 9.3
import random
import string

from tools.media import match_article, normalize_name

SEED = 20260509
ITERATIONS = 200


def _token(rng):
    return "".join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(2, 9)))


def _name(rng):
    # Distinct tokens so token-set equality is unambiguous.
    tokens = set()
    target = rng.randint(1, 4)
    while len(tokens) < target:
        tokens.add(_token(rng))
    tokens = list(tokens)
    rng.shuffle(tokens)
    return " ".join(t.capitalize() for t in tokens)


def _variant(rng, name):
    tokens = name.split()
    rng.shuffle(tokens)
    out = []
    for t in tokens:
        t = rng.choice([str.lower, str.upper, str.title])(t)
        t = rng.choice(["", "", ",", ".", "'"]) + t + rng.choice(["", "", ",", ".", ";"])
        out.append(t)
    return rng.choice([" ", "  ", " \t"]).join(out)


def _article(ids, names):
    return {"article_id": "ART-X", "subject_ids": ids, "subject_names": names}


def test_id_match_returns_id():
    rng = random.Random(SEED)
    for _ in range(ITERATIONS):
        cid = f"CUST-{rng.randint(1, 9999):04d}"
        name = _name(rng)
        others = [f"CUST-{rng.randint(1, 9999):04d}" for _ in range(rng.randint(0, 3))]
        ids = others + [cid]
        rng.shuffle(ids)
        # Names may or may not match; the ID channel wins either way.
        names = rng.choice([[], [name], [_name(rng)]])
        art = _article(ids, names)
        assert match_article(cid, normalize_name(name), art) == "id"


def test_exact_name_variant_returns_exact():
    rng = random.Random(SEED + 1)
    for _ in range(ITERATIONS):
        cid = f"CUST-{rng.randint(1, 9999):04d}"
        name = _name(rng)
        variant = _variant(rng, name)
        assert normalize_name(variant) == normalize_name(name)
        other_ids = [f"CUST-{rng.randint(10000, 19999)}" for _ in range(rng.randint(0, 3))]
        names = [_name(rng) for _ in range(rng.randint(0, 2))] + [name]
        rng.shuffle(names)
        art = _article(other_ids, names)
        assert match_article(cid, normalize_name(variant), art) == "exact"
