"""Clean a student's name as typed in the dashboard (pure, no Flask or database)."""

from __future__ import annotations

# Words people type to mean "no name". Stored as text, the detector would take
# them for the student's name and refuse their credential (the names differ).
SIN_NOMBRE = {"null", "none", "ninguno", "n/a", "na", "-"}


def limpiar_nombre(nombre: object) -> str | None:
    """The name with single spaces, or None if it is empty or means "no name"."""
    if not isinstance(nombre, str):
        return None
    nombre = " ".join(nombre.split())
    if nombre.strip(" ()[]<>{}").lower() in SIN_NOMBRE | {""}:  # "(NULL)", "[null]"...
        return None
    return nombre
