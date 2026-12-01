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
                    	SELECT modo_alerta
    			FROM estado_laboratorio
    			WHERE id = 1;
                """)

                result = cur.fetchone()

                if result is None:
                    return {
                        "success": False,
                        "message": "System state not found"
                    }

                alarm_active = result[0]

                return {
                    "success": True,
                    "alarm": {
                        "active": alarm_active
                    }
                }

    except Exception:
        return{
            "success": False,
            "message": "Database connection or query failed"
        }
