import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lab-monitor"))

from nombres import limpiar_nombre  # noqa: E402


def test_a_name_keeps_single_spaces():
    assert limpiar_nombre("  Ana   Sofía Ramírez ") == "Ana Sofía Ramírez"


@pytest.mark.parametrize("nombre", [None, "", "   ", "NULL", "null", " None ", "-", "(NULL)", "[null]", "<none>", 42])
def test_empty_or_no_name_words_are_stored_as_no_name(nombre):
    assert limpiar_nombre(nombre) is None
