"""Design tokens, CSS and escaping HTML helpers for the analyst workspace.

Untrusted text must never reach ``unsafe_allow_html`` unescaped. Every helper
passes its arguments through ``safe``, and ``render_html`` accepts only ``Html``.
"""

from __future__ import annotations

import html
import logging

import streamlit as st

logger = logging.getLogger("amlcp.app")


class Html(str):
    """HTML built by this module. Only helpers create it. Everything else is escaped on the way in."""


TOKENS: dict[str, str] = {
    "bg": "#0B1020",
    "bg_end": "#111833",
    "surface": "#161E3A",
    "surface_raised": "#1D2747",
    "border": "#2C3A66",
    "text": "#E8ECF8",
    "text_muted": "#A9B4D6",
    "teal": "#2DD4BF",
    "violet": "#B7A4FB",
    "violet_strong": "#7C5CFF",
    "amber": "#FBBF24",
    "red": "#FF7A90",
    "crimson": "#E11D48",
    "blue": "#7DB4FF",
    "text_on_accent": "#06251F",
    "teal_tint": "#1F3C55",
    "violet_tint": "#2F365D",
    "amber_tint": "#383943",
    "red_tint": "#383150",
    "blue_tint": "#29385D",
    "muted_tint": "#2E3858",
}

# (foreground token, surface token) pairs checked for WCAG AA by the tests.
CONTRAST_PAIRS: tuple[tuple[str, str], ...] = tuple(
    (fg, bg)
    for fg in ("text", "text_muted", "teal", "violet", "amber", "red", "blue")
    for bg in ("bg", "surface", "surface_raised")
)

# Closed map: badge kind -> CSS class. Unknown kinds fall back to muted.
BADGE_CLASS: dict[str, str] = {
    "teal": "amlcp-teal",
    "violet": "amlcp-violet",
    "amber": "amlcp-amber",
    "red": "amlcp-red",
    "blue": "amlcp-blue",
    "muted": "amlcp-muted",
}

_ACCENT_CLASS = {k: v.replace("amlcp-", "amlcp-accent-") for k, v in BADGE_CLASS.items()}

_T = TOKENS
CSS: str = f"""
.stApp {{ background: linear-gradient(160deg, {_T['bg']} 0%, {_T['bg_end']} 100%);
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
[data-testid="stSidebar"] {{ background: {_T['surface']}; }}
code, .amlcp-mono {{ font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; }}
.amlcp-badge {{ display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.82rem;
  font-weight: 600; margin: 2px 4px 2px 0; border: 1px solid transparent; }}
.amlcp-teal {{ color: {_T['teal']}; background: {_T['teal_tint']}; }}
.amlcp-violet {{ color: {_T['violet']}; background: {_T['violet_tint']}; }}
.amlcp-amber {{ color: {_T['amber']}; background: {_T['amber_tint']}; }}
.amlcp-red {{ color: {_T['red']}; background: {_T['red_tint']}; }}
.amlcp-blue {{ color: {_T['blue']}; background: {_T['blue_tint']}; }}
.amlcp-muted {{ color: {_T['text_muted']}; background: {_T['muted_tint']}; }}
.amlcp-chip {{ font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 0.78rem; }}
.amlcp-card {{ background: {_T['surface']}; border: 1px solid {_T['border']}; border-left-width: 4px;
  border-radius: 12px; padding: 12px 16px; margin: 6px 0; color: {_T['text']}; }}
.amlcp-card-title {{ color: {_T['text_muted']}; font-size: 0.85rem; font-weight: 600; margin-bottom: 4px; }}
.amlcp-accent-teal {{ border-left-color: {_T['teal']}; }}
.amlcp-accent-violet {{ border-left-color: {_T['violet_strong']}; }}
.amlcp-accent-amber {{ border-left-color: {_T['amber']}; }}
.amlcp-accent-red {{ border-left-color: {_T['crimson']}; }}
.amlcp-accent-blue {{ border-left-color: {_T['blue']}; }}
.amlcp-accent-muted {{ border-left-color: {_T['border']}; }}
.amlcp-kpi-value {{ font-size: 1.8rem; font-weight: 700; color: {_T['text']}; }}
.amlcp-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }}
.stButton > button {{ transition: box-shadow 0.2s ease, background 0.2s ease; }}
.stButton > button[kind="primary"] {{ background: {_T['teal']}; color: {_T['text_on_accent']};
  box-shadow: 0 0 14px rgba(45, 212, 191, 0.45); }}
.stButton > button:hover {{ box-shadow: 0 0 18px rgba(124, 92, 255, 0.5); }}
"""

# Characters that would break a snippet onto several lines or start it with space.
_LINE_BREAKS = {
    ord(c): f"&#{ord(c)};"
    for c in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
}
# Markdown-significant characters, also written as entities so that
# st.markdown cannot turn untrusted text into bold, links or code.
_LINE_BREAKS.update({ord(c): f"&#{ord(c)};" for c in "*_`~[]\\|"})


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def safe(value: object) -> str:
    """Return value unchanged if Html, else escaped, with line breaks as entities."""
    if isinstance(value, Html):
        return value
    return esc(value).translate(_LINE_BREAKS)


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    def lin(channel: int) -> float:
        c = channel / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    def lum(hex_colour: str) -> float:
        h = hex_colour.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)

    hi, lo = sorted((lum(fg_hex), lum(bg_hex)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def badge(label: object, kind: str, icon: str = "") -> Html:
    css = BADGE_CLASS.get(kind, BADGE_CLASS["muted"]) if isinstance(kind, str) else BADGE_CLASS["muted"]
    text = f"{safe(icon)} {safe(label)}" if icon else safe(label)
    return Html(f'<span class="amlcp-badge {css}">{text}</span>')


_OUTCOME = {"ESCALATE": ("red", "▲"), "CLOSE": ("teal", "●")}
_SEVERITY = {"high": ("red", "▲"), "medium": ("amber", "◆"), "low": ("blue", "▽")}
_STATUS = {"new": ("muted", "○"), "investigated": ("violet", "◐"), "decided": ("teal", "✔")}


def _lookup(table: dict[str, tuple[str, str]], value: object) -> tuple[str, str]:
    return table.get(value, ("muted", "")) if isinstance(value, str) else ("muted", "")


def outcome_badge(outcome: object) -> Html:
    kind, icon = _lookup(_OUTCOME, outcome)
    return badge(outcome, kind, icon)


def severity_badge(severity: object) -> Html:
    kind, icon = _lookup(_SEVERITY, severity)
    return badge(severity, kind, icon)


def status_badge(status: object) -> Html:
    kind, icon = _lookup(_STATUS, status)
    return badge(status, kind, icon)


def review_chip(reason: object) -> Html:
    return badge(reason, "amber", "⚑")


def chip(text: object, kind: str = "violet") -> Html:
    css = BADGE_CLASS.get(kind, BADGE_CLASS["muted"]) if isinstance(kind, str) else BADGE_CLASS["muted"]
    return Html(f'<span class="amlcp-badge amlcp-chip {css}">{safe(text)}</span>')


def card(title: object, body: Html | str, accent: str = "violet") -> Html:
    css = _ACCENT_CLASS.get(accent, _ACCENT_CLASS["muted"]) if isinstance(accent, str) else _ACCENT_CLASS["muted"]
    return Html(
        f'<div class="amlcp-card {css}"><div class="amlcp-card-title">{safe(title)}</div>'
        f"<div>{safe(body)}</div></div>"
    )


def kpi_card(label: object, value: int | str, kind: str) -> Html:
    css = _ACCENT_CLASS.get(kind, _ACCENT_CLASS["muted"]) if isinstance(kind, str) else _ACCENT_CLASS["muted"]
    return Html(
        f'<div class="amlcp-card {css}"><div class="amlcp-card-title">{safe(label)}</div>'
        f'<div class="amlcp-kpi-value">{safe(value)}</div></div>'
    )


def tile_row(items: list[Html]) -> Html:
    return Html('<div class="amlcp-grid">' + "".join(safe(i) for i in items) + "</div>")


def render_html(snippet: Html) -> None:
    if not isinstance(snippet, Html):
        raise TypeError("render_html accepts only Html values")
    st.markdown(snippet, unsafe_allow_html=True)


def inject_css() -> None:
    """Inject the stylesheet once per run. Never raises; logs only the exception type."""
    try:
        st.markdown(f"<style>{CSS}</style>", unsafe_allow_html=True)
    except Exception as exc:  # noqa: BLE001 - styling must never break the page
        try:
            logger.warning("CSS injection failed: %s", type(exc).__name__)
        except Exception:  # noqa: BLE001
            pass
