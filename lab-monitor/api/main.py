from fastapi import FastAPI
import psycopg
import os
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(
    title="ESP32 API",
    description="API for communication between the ESP32 and Raspberry Pi",
    version="1.0.0"
)


def get_db_connection():
    return psycopg.connect(
        host=os.getenv("DB_HOST"),
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
	options="-c default_transaction_read_only=on"
    )


@app.get("/api/v1/alarm")
def get_alarm():

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:

                cur.execute("""
                    	SELECT personas, proteccion, modo_alerta, deteccion_estado
			FROM estado_laboratorio
			WHERE id = 1;
                """)

                result = cur.fetchone()

                if result is None:
                    return {
                        "success": False,
                        "message": "System state not found"
                    }

                personas, bata, modo_alarma, deteccion_estado = result

                return {
  			"success": True,
  			"personas": personas,
  			"bata": bata,
  			"modo_alarma": modo_alarma,
			"deteccion_estado": deteccion_estado
                }

    except Exception as error:
    	print(f"Database error: {error}")
    	return {
        	"success": False,
        	"message": str(error)
    	}
