"""Mock adverse-media screening. Pure module: no Streamlit, agent, tools, audit or contracts imports.

Advisory only. Matches are deterministic and use the customer ID and name only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

CORPUS_FILE = "media_corpus.json"
DEFAULT_CORPUS_PATH = Path(__file__).resolve().parent.parent / "media" / CORPUS_FILE

REQUIRED_FIELDS = ("article_id", "headline", "source", "published", "category",
                   "summary", "subject_names", "subject_ids")
MATCH_RANK = {"id": 0, "exact": 1, "possible": 2}
STRENGTH_RANK = {"strong": 0, "moderate": 1, "weak": 2}
ARTICLE_ID_RE = re.compile(r"^MEDIA-\d{4}$")
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")

REASON_SENTENCES = {
    "same_id": "The party ID is listed as a subject of the article.",
    "same_name": "The name equals an article subject after ignoring case, punctuation and word order.",
    "middle_name": "The name differs from an article subject by one extra name part, such as a middle name.",
    "name_subset": "The name differs from an article subject by two or more extra name parts.",
}
COUNTRY_SUFFIX = {
    "same": " Country matches.",
    "different": " Country differs, so the match is weak.",
    "unknown": " Country not checked.",
    "not_applicable": "",
}


class MediaCorpusError(ValueError):
    """Raised for an invalid corpus; the message names the article_id and field."""


def load_corpus(path: str | Path) -> dict:
    """Read the corpus JSON and validate it. OSError and JSON errors other than
    shape problems propagate; shape problems raise MediaCorpusError."""
    with open(path, encoding="utf-8") as fh:
        corpus = json.load(fh)
    return validate_corpus(corpus)


def validate_corpus(corpus: dict) -> dict:
    """Raise MediaCorpusError if `synthetic` is not True or an article lacks a required field."""
    if not isinstance(corpus, dict):
        raise MediaCorpusError("corpus: field 'synthetic' missing (corpus is not an object)")
    if corpus.get("synthetic") is not True:
        raise MediaCorpusError("corpus: field 'synthetic' must be true")
    disclaimer = corpus.get("disclaimer")
    if not isinstance(disclaimer, str) or not disclaimer.strip():
        raise MediaCorpusError("corpus: field 'disclaimer' missing or empty")
    articles = corpus.get("articles")
    if not isinstance(articles, list):
        raise MediaCorpusError("corpus: field 'articles' missing or not a list")
    for index, article in enumerate(articles):
        if not isinstance(article, dict):
            raise MediaCorpusError(f"article at index {index}: not an object")
        article_id = article.get("article_id")
        label = article_id if isinstance(article_id, str) and article_id else f"index {index}"
        for field in REQUIRED_FIELDS:
            if field not in article or article[field] is None:
                raise MediaCorpusError(f"article {label}: missing field '{field}'")
        if not isinstance(article_id, str) or not ARTICLE_ID_RE.match(article_id):
            raise MediaCorpusError(f"article {label}: field 'article_id' must match MEDIA-NNNN")
        country = article.get("subject_country")
        if country is not None and not (isinstance(country, str) and COUNTRY_RE.match(country)):
            raise MediaCorpusError(
                f"article {label}: field 'subject_country' must be two upper-case letters")
        for field in ("subject_names", "subject_ids"):
            if not isinstance(article[field], list):
                raise MediaCorpusError(f"article {label}: field '{field}' must be a list")
    return corpus


def normalize_name(name: str) -> frozenset[str]:
    """Lowercase, drop punctuation, split on whitespace, return the token set."""
    cleaned = "".join(ch for ch in str(name).lower() if ch.isalnum() or ch.isspace())
    return frozenset(cleaned.split())


def _name_match(name_tokens: frozenset[str], article: dict) -> tuple[str, str] | None:
    """Return (match_type, reason_code) for a name match, or None."""
    subjects = [normalize_name(n) for n in article.get("subject_names", [])]
    if name_tokens and any(name_tokens == s for s in subjects):
        return "exact", "same_name"
    best = None
    for s in subjects:
        if not s or not name_tokens:
            continue
        small, big = (name_tokens, s) if name_tokens < s else (s, name_tokens)
        if small < big and len(small) >= 2:
            code = "middle_name" if len(big) - len(small) == 1 else "name_subset"
            if best is None or code == "middle_name":
                best = ("possible", code)
    return best


def match_article(customer_id: str, name_tokens: frozenset[str], article: dict) -> str | None:
    """Return "id", "exact", "possible" or None for one article."""
    if customer_id in article.get("subject_ids", []):
        return "id"
    found = _name_match(name_tokens, article)
    return found[0] if found else None


def _country_check(match_type: str, party_country, subject_country) -> str:
    if match_type == "id":
        return "not_applicable"
    if not party_country or not subject_country:
        return "unknown"
    return "same" if str(party_country).upper() == str(subject_country).upper() else "different"


def _strength(match_type: str, country_check: str) -> str:
    if country_check == "different":
        return "weak"
    return "moderate" if match_type == "possible" else "strong"


def classify(party: dict, article: dict) -> dict | None:
    """Return one Match for a (party, article) pair, or None. The party name is read here only."""
    if party["id"] in article.get("subject_ids", []):
        match_type, code = "id", "same_id"
    else:
        found = _name_match(normalize_name(party.get("name", "")), article)
        if found is None:
            return None
        match_type, code = found
    check = _country_check(match_type, party.get("country"), article.get("subject_country"))
    return {
        "article_id": article["article_id"],
        "party_kind": party["kind"],
        "party_id": party["id"],
        "match_type": match_type,
        "strength": _strength(match_type, check),
        "reason_code": code,
        "reason": REASON_SENTENCES[code] + COUNTRY_SUFFIX[check],
        "country_check": check,
        "source": article["source"],
        "published": article["published"],
        "category": article["category"],
        "headline": article["headline"],
        "disposition": None,
    }


def _sort_matches(matches: list[dict]) -> list[dict]:
    """Strength, Match_Type, published newest first, article_id, party_id."""
    out = sorted(matches, key=lambda m: (m["article_id"], m["party_id"]))
    out.sort(key=lambda m: m["published"], reverse=True)
    out.sort(key=lambda m: (STRENGTH_RANK[m["strength"]], MATCH_RANK[m["match_type"]]))
    return out


def screen_parties(parties: list[dict], corpus: dict) -> list[dict]:
    """Return sorted Matches for parties ({kind, id, name, country}) against the corpus."""
    validate_corpus(corpus)
    matches = []
    for party in parties:
        for article in corpus["articles"]:
            match = classify(party, article)
            if match is not None:
                matches.append(match)
    return _sort_matches(matches)


def screen(customer_id: str, customer_name: str, corpus: dict | None = None,
           country: str | None = None) -> list[dict]:
    """Screen one customer party. Wrapper over screen_parties."""
    if corpus is None:
        corpus = load_corpus(DEFAULT_CORPUS_PATH)
    party = {"kind": "customer", "id": customer_id, "name": customer_name, "country": country}
    return screen_parties([party], corpus)


def apply_dispositions(matches: list[dict], refs: list[dict]) -> list[dict]:
    """Return new Match dicts with `disposition` set for listed (party_id, article_id) pairs.
    The last listed verdict wins. The inputs are not modified."""
    verdicts = {(r["party_id"], r["article_id"]): r["disposition"] for r in refs}
    out = []
    for m in matches:
        copy = dict(m)
        copy["disposition"] = verdicts.get((m["party_id"], m["article_id"]))
        out.append(copy)
    return out


def summarize(matches: list[dict]) -> dict:
    """Counts plus the strongest Open_Hit (first in sort order)."""
    open_hits = [m for m in matches if m.get("disposition") is None]
    strongest = min(open_hits, key=lambda m: (STRENGTH_RANK[m["strength"]],
                                              MATCH_RANK[m["match_type"]]), default=None)
    return {
        "total": len(matches),
        "open": len(open_hits),
        "true_match": sum(1 for m in matches if m.get("disposition") == "true_match"),
        "false_positive": sum(1 for m in matches if m.get("disposition") == "false_positive"),
        "strongest_match_type": strongest["match_type"] if strongest else None,
        "strongest_strength": strongest["strength"] if strongest else None,
    }


SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2}


def hit_severity(match: dict) -> str:
    """Per-hit severity from Strength and category: low, medium or high."""
    from tools.constants import MEDIA_HIGH_CATEGORIES
    strength = match["strength"]
    high_category = match["category"] in MEDIA_HIGH_CATEGORIES
    if strength == "strong":
        return "high" if high_category else "medium"
    if strength == "moderate" and high_category:
        return "medium"
    return "low"


def adverse_media_signal(matches: list[dict]) -> dict | None:
    """Return the adverse_media Signal for hits that are not false_positive, else None.
    The description holds counts, party IDs, Match_Type, Strength and category only."""
    from tools.constants import ADVERSE_MEDIA_THRESHOLD, MAX_RECORD_IDS
    kept = [m for m in matches if m.get("disposition") != "false_positive"]
    if not kept:
        return None
    severity = max((hit_severity(m) for m in kept), key=SEVERITY_RANK.__getitem__)
    article_ids = sorted({m["article_id"] for m in kept})[:MAX_RECORD_IDS]
    party_ids = sorted({m["party_id"] for m in kept})
    strongest = min(kept, key=lambda m: (STRENGTH_RANK[m["strength"]], MATCH_RANK[m["match_type"]],
                                         m["article_id"], m["party_id"]))
    weak_name = sum(1 for m in kept if m["strength"] == "weak" and m["match_type"] != "id")
    count = len(kept)
    noun = "article matches" if count == 1 else "articles match"
    parties = party_ids[0] if len(party_ids) == 1 else (
        ", ".join(party_ids[:-1]) + " and " + party_ids[-1])
    description = (f"{count} adverse-media {noun} {parties} (strongest: "
                   f"{strongest['match_type']} match, {strongest['strength']}, "
                   f"category {strongest['category']})")
    if weak_name:
        verb = "is a weak name-only match" if weak_name == 1 else "are weak name-only matches"
        description += f"; {weak_name} {verb}"
    description += "."
    return {
        "signal": "adverse_media",
        "severity": severity,
        "value": count,
        "threshold": ADVERSE_MEDIA_THRESHOLD,
        "description": description,
        "record_ids": article_ids,
    }


def corpus_fingerprint(config: dict) -> str:
    """Size and mtime of the corpus file; changes when the file changes."""
    from tools import data  # local import: tools.data is not needed to match names
    path = data.media_directory(config) / CORPUS_FILE
    try:
        st = path.stat()
    except OSError:
        return "missing"
    return f"{st.st_size}-{st.st_mtime_ns}"
