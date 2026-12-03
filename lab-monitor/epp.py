"""Text to display for the PPE state of the people in front of the camera.

Pure function, no Flask or database: app.py reads the row of
`estado_laboratorio` (written by ppe_detector.py --db every 2 s) and passes
it here. Only the lab coat is checked.
"""

from __future__ import annotations

from typing import Mapping

OK = "OK"
SIN_SENAL = "Sin señal de la cámara"
SIN_CREDENCIAL = "Muestre su credencial"


def estado_epp(fila: Mapping | None) -> dict:
    """Return {"texto", "estado", "personas", "falta_bata"}.

    texto is "OK" when nobody in view lacks a lab coat, "Falta: bata"
    otherwise, "Muestre su credencial" while someone in view has not been
    identified yet (ppe_detector.py --credential), and "Sin señal de la
    cámara" when the detector reports no frames (showing "OK" then would
    hide the problem). A confirmed missing coat wins over a missing credential.
    """
    if not fila or fila.get("deteccion_estado") == "SIN_SENAL":
        return {"texto": SIN_SENAL, "estado": "SIN_SENAL", "personas": 0, "falta_bata": False}

    falta_bata = (fila.get("sin_bata") or 0) > 0
    sin_credencial = (fila.get("sin_credencial") or 0) > 0
    if falta_bata:
        texto, estado = "Falta: bata", "FALTA"
    elif sin_credencial:
        texto, estado = SIN_CREDENCIAL, "SIN_CREDENCIAL"
    else:
        texto, estado = OK, "OK"
    return {
        "texto": texto,
        "estado": estado,
        "personas": fila.get("cantidad_personas") or 0,
        "falta_bata": falta_bata,
    }
