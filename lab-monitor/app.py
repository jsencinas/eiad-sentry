import os
import re
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

from epp import estado_epp

# Ejemplo: export DATABASE_URL="postgresql://localhost/lab_monitor"
DATABASE_URL = os.environ["DATABASE_URL"]

# Folder where the detector (ppe_detector.py --save-dir) saves alert photos.
# Photos are only served from here, whatever path the database holds.
FOTOS_DIR = Path(os.environ.get("SENTRY_FOTOS_DIR", "/srv/grupo_iot/eiad-sentry/out")).resolve()

app = Flask(__name__, static_folder="static", static_url_path="/static")


def consulta(sql, params=None, uno=False, commit=False):
    """Abre conexión, ejecuta y devuelve filas como diccionarios."""
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        cur = conn.execute(sql, params or ())
        if commit:
            conn.commit()
        if cur.description is None:
            return None
        return cur.fetchone() if uno else cur.fetchall()


@app.get("/")
def inicio():
    return send_from_directory("static", "index.html")


@app.get("/api/en-laboratorio")
def en_laboratorio():
    return jsonify(consulta("""
        SELECT COALESCE(p.nombre, p.matricula) AS nombre, a.entrada FROM accesos a
        JOIN personas p ON p.matricula = a.matricula
        WHERE a.salida IS NULL ORDER BY a.entrada"""))


@app.get("/api/historial")
def historial():
    return jsonify(consulta("""
        SELECT COALESCE(p.nombre, p.matricula) AS nombre, a.entrada, a.salida FROM accesos a
        JOIN personas p ON p.matricula = a.matricula
        ORDER BY a.entrada DESC LIMIT 200"""))


# --- Registered students: only they are identified by the detector -----------

MATRICULA = re.compile(r"^[AL]0[0-9]{7}$")


@app.get("/api/estudiantes")
def estudiantes():
    """Registered students; nombre is null until the detector reads it from the credential."""
    return jsonify(consulta("SELECT matricula, nombre FROM personas ORDER BY nombre NULLS LAST, matricula"))


@app.post("/api/estudiantes")
def registrar_estudiante():
    """Register a student: {"matricula": "A01234567", "nombre": "..." (optional)}."""
    d = request.get_json(silent=True)
    if not isinstance(d, dict) or not isinstance(d.get("matricula"), str):
        return jsonify(error="Falta la matrícula"), 400
    matricula = d["matricula"].strip().upper()
    if not MATRICULA.match(matricula):
        return jsonify(error="La matrícula debe ser A0 o L0 seguida de 7 dígitos, por ejemplo A01234567"), 400
    nombre = d.get("nombre")
    nombre = " ".join(nombre.split()) if isinstance(nombre, str) and nombre.strip() else None
    fila = consulta("""
        INSERT INTO personas (matricula, nombre) VALUES (%s, %s)
        ON CONFLICT (matricula) DO NOTHING
        RETURNING matricula, nombre
    """, (matricula, nombre), uno=True, commit=True)
    if fila is None:
        return jsonify(error=f"La matrícula {matricula} ya está registrada"), 409
    return jsonify(fila), 201


@app.get("/api/reportes")
def reportes():
    return jsonify(consulta(
        "SELECT descripcion, creado FROM reportes ORDER BY creado DESC LIMIT 100"))


@app.get("/api/estado")
def estado():
    return jsonify(consulta("SELECT activo, alerta FROM estado WHERE id = 1", uno=True))


@app.post("/api/estado")
def guardar_estado():
    d = request.get_json(force=True)
    # Consulta parametrizada: nunca concatenes valores en el SQL
    consulta("UPDATE estado SET activo = %s, alerta = %s WHERE id = 1",
             (bool(d.get("activo")), bool(d.get("alerta"))), commit=True)
    return jsonify(ok=True)

@app.get("/api/esp32")
def control_esp32():
    datos = consulta("""
        SELECT led_verde, led_rojo, buzzer, modo, actualizado
        FROM control_esp32
        WHERE id = 1
    """, uno=True)

    if datos is None:
        return jsonify(error="Estado no disponible"), 503

    return jsonify(datos)


@app.get("/api/estado-laboratorio")
def estado_laboratorio():
    datos = consulta("""
        SELECT personas, proteccion, modo_alerta
        FROM public.estado_laboratorio
        WHERE id = 1
    """, uno=True)

    return jsonify(datos)


@app.post("/api/estado-laboratorio")
def actualizar_estado_laboratorio():
    d = request.get_json(silent=True)

    if not isinstance(d, dict):
        return jsonify(error="JSON invalido"), 400

    if type(d.get("personas")) is not bool:
        return jsonify(error="personas debe ser booleano"), 400

    if type(d.get("proteccion")) is not bool:
        return jsonify(error="proteccion debe ser booleano"), 400

    consulta("""
        UPDATE public.estado_laboratorio
        SET personas = %s, proteccion = %s
        WHERE id = 1
    """, (d["personas"], d["proteccion"]), commit=True)

    return jsonify(ok=True)


# --- Detector data (written by ppe_detector.py --db) --------------------------

# How long the dashboard says "you can put your credential away" after a read.
CREDENCIAL_LEIDA_SEGUNDOS = 10


@app.get("/api/deteccion")
def deteccion():
    """Live state from the camera: people in view and what they lack.

    `credencial_leida` is the matrícula of a credential read in the last
    few seconds (the detector opened that student's entry), or null;
    `credencial_no_registrada` is a matrícula read in the last few seconds
    that is not registered, or null.
    """
    estado = consulta("""
        SELECT cantidad_personas, sin_lentes, sin_bata, sin_credencial, proteccion,
               deteccion_estado, ultima_deteccion,
               CASE WHEN no_registrada_en > now() - make_interval(secs => %s)
                    THEN no_registrada END AS credencial_no_registrada
        FROM public.estado_laboratorio
        WHERE id = 1
    """, (CREDENCIAL_LEIDA_SEGUNDOS,), uno=True)
    leida = consulta("""
        SELECT a.matricula FROM public.accesos a
        WHERE a.entrada > now() - make_interval(secs => %s)
        ORDER BY a.entrada DESC
        LIMIT 1
    """, (CREDENCIAL_LEIDA_SEGUNDOS,), uno=True)
    if estado is not None:
        estado["credencial_leida"] = leida["matricula"] if leida else None
    return jsonify(estado)


@app.get("/api/incidencias")
def incidencias():
    """Latest PPE alerts: when, who (or which tracked person), what was missing."""
    return jsonify(consulta("""
        SELECT i.id, i.creado, i.track_id, i.falta_lentes, i.falta_bata, i.faltante,
               i.foto IS NOT NULL AS tiene_foto,
               COALESCE(p.nombre, p.matricula) AS persona
        FROM public.incidencias i
        LEFT JOIN public.personas p ON p.matricula = i.matricula
        ORDER BY i.creado DESC
        LIMIT 100
    """))


@app.get("/api/incidencias/<int:incidencia_id>/foto")
def foto_incidencia(incidencia_id):
    """The annotated photo of one alert, only from FOTOS_DIR."""
    fila = consulta("SELECT foto FROM public.incidencias WHERE id = %s",
                    (incidencia_id,), uno=True)
    if not fila or not fila["foto"]:
        return jsonify(error="Esta incidencia no tiene foto"), 404
    ruta = Path(fila["foto"]).resolve()
    if not ruta.is_relative_to(FOTOS_DIR) or not ruta.is_file():
        return jsonify(error="Foto no disponible"), 404
    return send_file(ruta, mimetype="image/jpeg")



@app.get("/api/epp")
def epp():
    """What the people in front of the camera lack, read from the database.

    JSON by default; ?formato=texto returns only the text ("OK",
    "Falta: lentes de seguridad", ...), handy for an ESP32 or a display.
    """
    fila = consulta("""
        SELECT cantidad_personas, sin_lentes, sin_bata, sin_credencial, deteccion_estado
        FROM public.estado_laboratorio
        WHERE id = 1
    """, uno=True)
    datos = estado_epp(fila)
    if request.args.get("formato") == "texto":
        return Response(datos["texto"], mimetype="text/plain; charset=utf-8")
    return jsonify(datos)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=False)
