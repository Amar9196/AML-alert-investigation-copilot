"""Tests for app/theme.py: escaping, helpers, contrast, CSS injection, config file.

Example-based, table-driven. No property-testing library is installed.
"""

from __future__ import annotations

import html
import logging
import re
import tomllib
from pathlib import Path

import pytest

from app import theme
from app.theme import Html

ROOT = Path(__file__).resolve().parents[2]

HOSTILE = [
    "<script>alert(1)</script>",
    "**bold**",
    "\"quote'",
    "&amp;",
    "<img src=x onerror=alert(1)>",
    "line1\nline2\r\nline3",
    "ünïcödé 日本語 ✔ ▲",
    "",
    "plain text",
    "a & b < c > d",
]

# Raw markup that must never survive escaping.
RAW_MARKUP = ("<script", "<img", "**bold**")

ONE_ARG_HELPERS = {
    "outcome_badge": theme.outcome_badge,
    "severity_badge": theme.severity_badge,
    "status_badge": theme.status_badge,
    "review_chip": theme.review_chip,
    "chip": theme.chip,
}


def _entities_only(text: str) -> bool:
    """True if every '&' in text starts a well-formed entity."""
    return all(re.match(r"&(#\d+|#x[0-9a-fA-F]+|[A-Za-z]+);", text[m.start():]) for m in re.finditer("&", text))


def _all_helper_outputs(value: str) -> list[Html]:
    out = [h(value) for h in ONE_ARG_HELPERS.values()]
    out += [
        theme.badge(value, "teal", value),
        theme.badge("label", "teal", value),
        theme.card(value, value, "red"),
        theme.card("title", value),
        theme.kpi_card(value, value, "amber"),
        theme.tile_row([theme.chip(value)]),
    ]
    return out


# ---- P1 -------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_p1_escaping_removes_raw_metacharacters(value):
    escaped = theme.esc(value)
    assert not any(c in escaped for c in "<>\"'")
    assert _entities_only(escaped)
    assert html.unescape(escaped) == value


@pytest.mark.parametrize("value", [None, 0, 3.5, ["<b>"], {"k": "<i>"}])
def test_p1_escaping_non_strings(value):
    escaped = theme.esc(value)
    assert not any(c in escaped for c in "<>\"'")


@pytest.mark.parametrize("value", HOSTILE)
def test_p1_escaping_safe_encodes_line_breaks(value):
    s = theme.safe(value)
    assert "\n" not in s and "\r" not in s
    assert not isinstance(s, Html)


def test_p1_escaping_safe_passes_html_through():
    snippet = Html("<b>ok</b>")
    assert theme.safe(snippet) is snippet


# ---- P2 -------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_p2_helpers_escape_hostile_input(value):
    outs = _all_helper_outputs(value)
    # Extra text-taking paths: badge icon, kpi_card value only, card/tile_row with plain str.
    outs += [
        theme.badge("label", "teal", value),
        theme.kpi_card("label", value, "teal"),
        theme.card("title", value, "teal"),
        theme.tile_row([value]),  # type: ignore[list-item]
    ]
    expected = theme.esc(value).translate(theme._LINE_BREAKS)
    for out in outs:
        assert isinstance(out, Html)
        for raw in RAW_MARKUP:
            assert raw not in out
        if value:
            assert expected in out
        assert "<script" not in out.lower()


def test_p2_card_body_html_is_not_double_escaped_but_str_is_escaped():
    inner = theme.chip("<x>")
    assert inner in theme.card("t", inner)
    assert "<b>" not in theme.card("t", "<b>")


# ---- P3 -------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["nonsense", "<script>", "teal onclick=x", "", "TEAL", "amlcp-red", 5, None,
                                  "<script>alert(1)</script>", "**bold**", "\"quote'", "&amp;",
                                  "a\nb", "\n", "caf\u00e9\u202e", "muted\" onclick=\"x"])
def test_p3_unknown_badge_kind_falls_back(kind):
    out = theme.badge("x", kind)
    assert 'class="amlcp-badge amlcp-muted"' in out
    if isinstance(kind, str) and kind:
        assert kind not in out
    assert theme.chip("x", kind) == theme.chip("x", "muted")
    assert "amlcp-accent-muted" in theme.card("t", "b", kind)
    assert "amlcp-accent-muted" in theme.kpi_card("t", 1, kind)


@pytest.mark.parametrize("kind", list(theme.BADGE_CLASS))
def test_p3_known_kinds_use_their_class(kind):
    assert theme.BADGE_CLASS[kind] in theme.badge("x", kind)


@pytest.mark.parametrize("fn", [theme.outcome_badge, theme.severity_badge, theme.status_badge])
@pytest.mark.parametrize("value", ["unknown", "<script>", None, 3])
def test_p3_unknown_enum_values_are_muted(fn, value):
    assert "amlcp-muted" in fn(value)


# ---- P4 -------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE + [None, 5, b"x", ["<b>"]])
def test_p4_render_html_type_gate(value, monkeypatch):
    calls = []
    monkeypatch.setattr(theme.st, "markdown", lambda *a, **k: calls.append((a, k)))
    with pytest.raises(TypeError):
        theme.render_html(value)  # type: ignore[arg-type]
    assert calls == []


def test_p4_render_html_accepts_html(monkeypatch):
    calls = []
    monkeypatch.setattr(theme.st, "markdown", lambda *a, **k: calls.append((a, k)))
    snippet = theme.chip("ALT-0001")
    theme.render_html(snippet)
    assert calls == [((snippet,), {"unsafe_allow_html": True})]


# ---- P5 -------------------------------------------------------------------

SYMBOLS = [
    (theme.outcome_badge, "ESCALATE", "▲"),
    (theme.outcome_badge, "CLOSE", "●"),
    (theme.severity_badge, "high", "▲"),
    (theme.severity_badge, "medium", "◆"),
    (theme.severity_badge, "low", "▽"),
    (theme.status_badge, "new", "○"),
    (theme.status_badge, "investigated", "◐"),
    (theme.status_badge, "decided", "✔"),
    (theme.review_chip, "LOW_CONFIDENCE", "⚑"),
    (theme.review_chip, "VALIDATION_FALLBACK", "⚑"),
    (theme.review_chip, "RECALL_RULE_OVERRIDE", "⚑"),
    (theme.review_chip, "PROVIDER_ERROR", "⚑"),
]


@pytest.mark.parametrize("fn,label,symbol", SYMBOLS)
def test_p5_badges_have_label_and_symbol(fn, label, symbol):
    out = fn(label)
    inner = html.unescape(re.search(r">(.*)</span>", out).group(1))
    assert inner.startswith(symbol + " ")
    assert inner.endswith(label)


@pytest.mark.parametrize(
    "ok,label,symbol",
    [(True, "OK", "✔"), (False, "BROKEN", "✖")],
)
def test_p5_chain_state_badges_with_symbol(ok, label, symbol):
    out = theme.badge(label, "teal" if ok else "red", symbol)
    assert symbol in out and label in out


# ---- P6 -------------------------------------------------------------------

COLOURS = ["#000000", "#FFFFFF", "#0B1020", "#2DD4BF", "#FF7A90", "#7C5CFF", "#808080", "#123456"]


@pytest.mark.parametrize("a", COLOURS)
@pytest.mark.parametrize("b", COLOURS)
def test_p6_contrast_ratio_well_formed(a, b):
    r = theme.contrast_ratio(a, b)
    assert r == theme.contrast_ratio(b, a)
    assert 1.0 <= r <= 21.0
    if a == b:
        assert r == pytest.approx(1.0)


def test_p6_black_on_white_is_21():
    assert theme.contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0)


# ---- P7 -------------------------------------------------------------------


def _hand_ratio(fg: str, bg: str) -> float:
    def chan(v):
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    def lum(h):
        r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)

    hi, lo = max(lum(fg), lum(bg)), min(lum(fg), lum(bg))
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("fg,bg", theme.CONTRAST_PAIRS)
def test_p7_defined_pairs_meet_wcag_aa(fg, bg):
    ratio = theme.contrast_ratio(theme.TOKENS[fg], theme.TOKENS[bg])
    assert ratio >= 4.5, (fg, bg, ratio)


def test_p7_pair_set_covers_design_table():
    assert len(theme.CONTRAST_PAIRS) == 21
    assert ("text", "bg") in theme.CONTRAST_PAIRS and ("blue", "surface_raised") in theme.CONTRAST_PAIRS
    expected = {
        (fg, bg)
        for fg in ("text", "text_muted", "teal", "violet", "amber", "red", "blue")
        for bg in ("bg", "surface", "surface_raised")
    }
    assert set(theme.CONTRAST_PAIRS) == expected


@pytest.mark.parametrize(
    "fg,tint",
    [("teal", "teal_tint"), ("violet", "violet_tint"), ("amber", "amber_tint"),
     ("red", "red_tint"), ("blue", "blue_tint"), ("text_muted", "muted_tint")],
)
def test_p7_badge_text_on_tint_meets_wcag_aa(fg, tint):
    assert theme.contrast_ratio(theme.TOKENS[fg], theme.TOKENS[tint]) >= 4.5


def test_p7_text_on_accent_on_teal():
    assert theme.contrast_ratio(theme.TOKENS["text_on_accent"], theme.TOKENS["teal"]) >= 4.5


def test_p7_cross_check_against_hand_formula():
    t = theme.TOKENS
    assert theme.contrast_ratio(t["text"], t["bg"]) == pytest.approx(_hand_ratio(t["text"], t["bg"]))
    assert _hand_ratio(t["text"], t["bg"]) == pytest.approx(16.0, abs=0.5)
    assert theme.contrast_ratio(t["red"], t["red_tint"]) == pytest.approx(_hand_ratio(t["red"], t["red_tint"]))


# ---- P15 ------------------------------------------------------------------


class _Boom(Exception):
    pass


@pytest.mark.parametrize("exc", [_Boom("secret customer name"), RuntimeError("x"), ValueError("y"), KeyError("z")])
def test_p15_inject_css_failure_contained(exc, monkeypatch, caplog):
    def fail(*a, **k):
        raise exc

    monkeypatch.setattr(theme.st, "markdown", fail)
    with caplog.at_level(logging.DEBUG, logger="amlcp.app"):
        theme.inject_css()
    msgs = [r.getMessage() for r in caplog.records if r.name == "amlcp.app"]
    assert msgs and all(type(exc).__name__ in m for m in msgs)
    assert all(str(exc.args[0]) not in m for m in msgs)
    assert all(r.exc_info is None for r in caplog.records)


def test_p15_inject_css_survives_css_builder_failure(monkeypatch):
    class BadCss:
        def __format__(self, spec):
            raise _Boom("build failed")

    monkeypatch.setattr(theme, "CSS", BadCss())
    monkeypatch.setattr(theme.st, "markdown", lambda *a, **k: None)
    theme.inject_css()


def test_p15_inject_css_survives_logger_failure(monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("x")

    class BadLogger:
        def warning(self, *a, **k):
            raise OSError("log broke")

    monkeypatch.setattr(theme.st, "markdown", fail)
    monkeypatch.setattr(theme, "logger", BadLogger())
    theme.inject_css()


def test_p15_inject_css_happy_path(monkeypatch):
    calls = []
    monkeypatch.setattr(theme.st, "markdown", lambda *a, **k: calls.append((a, k)))
    theme.inject_css()
    assert len(calls) == 1
    assert calls[0][0][0].startswith("<style>") and calls[0][1] == {"unsafe_allow_html": True}


# ---- P16 ------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_p16_helper_output_single_line(value):
    outs = _all_helper_outputs(value)
    for out in outs:
        assert not re.search(r"[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]", out)
        assert out == out.lstrip()
        assert out.startswith("<")


P16_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
_P16_BREAK_RE = re.compile(f"[{P16_BREAKS}]")


def test_p16_all_html_helpers_covered_and_no_raw_breaks():
    """Every public Html-returning helper stays single-line for every kind of line break."""
    import inspect

    helpers = {
        n for n, f in inspect.getmembers(theme, inspect.isfunction)
        if not n.startswith("_") and f.__module__ == theme.__name__
        and inspect.signature(f).return_annotation in ("Html", Html)
    }
    assert helpers == {
        "badge", "outcome_badge", "severity_badge", "status_badge",
        "review_chip", "chip", "card", "kpi_card", "tile_row",
    }
    v = f"a{P16_BREAKS}b {P16_BREAKS}"
    outs = [h(v) for h in ONE_ARG_HELPERS.values()]
    outs += [
        theme.badge(v, "teal", v),
        theme.card(v, v, "red"),
        theme.card(v, theme.chip(v)),
        theme.kpi_card(v, v, "amber"),
        theme.tile_row([theme.chip(v), v]),  # type: ignore[list-item]
        theme.tile_row([]),
    ]
    for out in outs:
        assert isinstance(out, Html)
        assert not _P16_BREAK_RE.search(out)
        assert out == out.lstrip() and out.startswith("<")


def test_p16_tile_row_empty_and_many():
    assert "\n" not in theme.tile_row([])
    assert "\n" not in theme.tile_row([theme.chip(str(i)) for i in range(5)])


# ---- CSS constant and config file ------------------------------------------


def test_css_constant_and_config_file():
    css = theme.CSS
    assert isinstance(css, str) and css.strip()
    low = css.lower()
    assert "url(" not in low and "@import" not in low
    assert "system-ui" in css and "ui-monospace" in css
    for cls in theme.BADGE_CLASS.values():
        assert f".{cls}" in css
    for accent in theme._ACCENT_CLASS.values():
        assert f".{accent}" in css
    assert "{{" not in css and "}}" not in css
    for value in theme.TOKENS.values():
        assert re.fullmatch(r"#[0-9A-Fa-f]{6}", value)

    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())
    assert cfg["theme"] == {
        "base": "dark",
        "primaryColor": "#2DD4BF",
        "backgroundColor": "#0B1020",
        "secondaryBackgroundColor": "#161E3A",
        "textColor": "#E8ECF8",
        "font": "sans serif",
    }
    t = theme.TOKENS
    assert cfg["theme"]["primaryColor"] == t["teal"]
    assert cfg["theme"]["backgroundColor"] == t["bg"]
    assert cfg["theme"]["secondaryBackgroundColor"] == t["surface"]
    assert cfg["theme"]["textColor"] == t["text"]
