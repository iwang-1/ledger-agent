"""The README figures are exactly what the committed recordings produce."""
import pytest

from ledger_agent.figures import DOCS, FIGURES


@pytest.mark.parametrize("name", FIGURES)
def test_committed_figure_matches_recordings(name):
    assert (DOCS / name).read_text(encoding="utf-8") == FIGURES[name]()
