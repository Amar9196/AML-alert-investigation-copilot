"""Media tab placement (Requirement 10.1)."""

from app.main import TABS


def test_media_sits_between_network_and_audit():
    tabs = list(TABS)
    assert tabs.count("Media") == 1
    i = tabs.index("Media")
    assert tabs[i - 1] == "Network"
    assert tabs[i + 1] == "Audit"
