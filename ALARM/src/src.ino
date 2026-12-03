#include <Arduino.h>
#include <ESP32Servo.h>
#include <LiquidCrystal.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>

// ==================== WIFI CREDENTIALS ====================

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Copia secrets.example.h a secrets.h y llena las credenciales WiFi"
#endif

#if !defined(WIFI_SSID) || !defined(EAP_IDENTITY) || !defined(EAP_USERNAME) || !defined(EAP_PASSWORD)
#error "secrets.h debe definir WIFI_SSID, EAP_IDENTITY, EAP_USERNAME y EAP_PASSWORD"
#endif

// ==================== HARDWARE ====================

#define PIR       35
#define SERVO_PIN 22
#define AUDIO     25
#define LED_A     14
#define LED_B     13

LiquidCrystal lcd(23, 21, 18, 17, 4, 15);
Servo servo;

// ==================== WIFI CONFIGURATION ====================

static const char *HOSTNAME = "sentry-alarm";

static const uint32_t WIFI_ATTEMPT_MS = 40000;
static const uint32_t WIFI_RETRY_DELAY_MS = 15000;
static const uint8_t WIFI_MAX_ATTEMPTS = 5;
static const uint32_t WIFI_LOST_RETRY_MS = 60000;
static const uint32_t WIFI_LOST_RESTART_MS = 300000;

// ==================== API CONFIGURATION ====================

const char *API_URL = "http://10.43.50.210:8000/api/v1/alarm";

bool personas = false;
bool bata = false;
bool modoAlarma = false;

bool apiDisponible = false;

bool alarmaActiva = false;
bool alarmaAnterior = false;

unsigned long ultimaConsulta = 0;
const unsigned long INTERVALO_CONSULTA = 1000;

const uint16_t API_CONNECT_TIMEOUT_MS = 1000;
const uint16_t API_TIMEOUT_MS = 1500;

// ==================== PIR & SIREN VARIABLES ====================

bool lado = false;
bool antes = false;
unsigned long t = 0;
const unsigned long INTERVALO_SIRENA_MS = 200;

// ==================== SERVO ====================

const unsigned long SERVO_PASO_MS = 50;

int servoPos = 0;
int servoObjetivo = 0;

unsigned long ultimoPasoServo = 0;

void actualizarServo() {

    // if (servoPos == servoObjetivo) return;

    // if (millis() - ultimoPasoServo < SERVO_PASO_MS) return;

    // ultimoPasoServo = millis();

    // servoPos += (servoObjetivo > servoPos) ? 1 : -1;

    // servo.write(servoPos);
}

// ==================== LCD ====================

String apiTexto = "Esperando API";
String apiTextoPrevio = "";
String lcdSuperiorPrevio = "";

unsigned long ultimoScroll = 0;
int scrollPos = 0;

const unsigned long INTERVALO_SCROLL = 350;

String paraLCD(String s) {

    const char *pares[][2] = {
        {"á", "a"}, {"é", "e"}, {"í", "i"},
        {"ó", "o"}, {"ú", "u"}, {"ü", "u"},
        {"ñ", "n"}, {"Á", "A"}, {"É", "E"},
        {"Í", "I"}, {"Ó", "O"}, {"Ú", "U"},
        {"Ü", "U"}, {"Ñ", "N"},
    };

    for (auto &p : pares) {
        s.replace(p[0], p[1]);
    }

    return s;
}

void lcdLinea(uint8_t fila, String s) {

    while (s.length() < 16) {
        s += ' ';
    }

    lcd.setCursor(0, fila);
    lcd.print(s.substring(0, 16));
}

void actualizarLCD(bool pir) {

    String sup;

    if (!apiDisponible) {
        sup = "Error API";
    } else if (alarmaActiva) {
        sup = "ALERTA ACTIVA";
    } else if (pir) {
        sup = "Movimiento!";
    } else {
        sup = "Listo";
    }

    if (sup != lcdSuperiorPrevio) {
        lcdLinea(0, sup);
        lcdSuperiorPrevio = sup;
    }

    if (apiTexto != apiTextoPrevio) {

        apiTextoPrevio = apiTexto;
        scrollPos = 0;
        ultimoScroll = 0;

        if (apiTexto.length() <= 16) {
            lcdLinea(1, apiTexto);
        }
    }

    if (apiTexto.length() > 16 &&
        millis() - ultimoScroll >= INTERVALO_SCROLL) {

        ultimoScroll = millis();

        String cinta = apiTexto + "   ";
        int n = cinta.length();

        String ventana = "";

        for (int i = 0; i < 16; i++) {
            ventana += cinta[(scrollPos + i) % n];
        }

        lcdLinea(1, ventana);

        scrollPos = (scrollPos + 1) % n;
    }
}

// ==================== WIFI ENTERPRISE ====================

static const char *disconnectReason(uint8_t reason) {

    switch (reason) {
        case 2:   return "autenticacion expirada";
        case 15:  return "timeout del handshake";
        case 23:  return "fallo 802.1X";
        case 201: return "red no encontrada";
        case 202: return "fallo de autenticacion";
        case 203: return "fallo de asociacion";
        case 204: return "timeout del handshake";
        default:  return "";
    }
}

static void logDisconnect(WiFiEvent_t event, WiFiEventInfo_t info) {

    uint8_t reason = info.wifi_sta_disconnected.reason;

    Serial.printf(
        "\nWiFi desconectado, motivo %u %s\n",
        reason,
        disconnectReason(reason)
    );
}

static bool tryWiFiOnce() {

    WiFi.disconnect(true, true);
    delay(200);

    WiFi.setHostname(HOSTNAME);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);

    Serial.printf(
        "MAC %s, conectando a %s",
        WiFi.macAddress().c_str(),
        WIFI_SSID
    );

    WiFi.begin(
        WIFI_SSID,
        WPA2_AUTH_PEAP,
        EAP_IDENTITY,
        EAP_USERNAME,
        EAP_PASSWORD
    );

    uint32_t start = millis();

    while (WiFi.status() != WL_CONNECTED &&
           millis() - start < WIFI_ATTEMPT_MS) {

        delay(500);
        Serial.print(".");
    }

    if (WiFi.status() != WL_CONNECTED) {

        Serial.printf(
            "\nSin conexion tras %u s (WiFi.status = %d)\n",
            (unsigned)(WIFI_ATTEMPT_MS / 1000),
            WiFi.status()
        );

        return false;
    }

    return true;
}

static bool waitForLateConnection(uint32_t ms) {

    uint32_t start = millis();

    while (millis() - start < ms) {

        if (WiFi.status() == WL_CONNECTED) {
            return true;
        }

        delay(250);
    }

    return WiFi.status() == WL_CONNECTED;
}

void connectWiFi() {

    for (uint8_t attempt = 1;
         attempt <= WIFI_MAX_ATTEMPTS;
         attempt++) {

        bool connected = tryWiFiOnce();

        if (!connected && attempt < WIFI_MAX_ATTEMPTS) {

            Serial.printf(
                "Reintentando en %u s (intento %u de %u)\n",
                (unsigned)(WIFI_RETRY_DELAY_MS / 1000),
                attempt + 1,
                WIFI_MAX_ATTEMPTS
            );

            lcd.clear();
            lcd.print("Reintentando");
            lcd.setCursor(0, 1);
            lcd.print("WiFi ");
            lcd.print(attempt + 1);
            lcd.print("/");
            lcd.print(WIFI_MAX_ATTEMPTS);

            connected = waitForLateConnection(WIFI_RETRY_DELAY_MS);
        }

        if (connected) {

            WiFi.setSleep(false);

            Serial.printf(
                "Conectado: IP %s, senal %d dBm\n",
                WiFi.localIP().toString().c_str(),
                WiFi.RSSI()
            );

            return;
        }
    }

    Serial.println("No se pudo conectar, reiniciando");

    lcd.clear();
    lcd.print("Sin WiFi");

    delay(1000);
    ESP.restart();
}

void vigilarWiFi() {

    static uint32_t wifiLostSince = 0;
    static bool reconexionPedida = false;

    if (WiFi.status() != WL_CONNECTED) {

        if (wifiLostSince == 0) {

            wifiLostSince = millis();
            reconexionPedida = false;

            Serial.println("WiFi perdido, reconectando...");

        } else if (!reconexionPedida &&
                   millis() - wifiLostSince > WIFI_LOST_RETRY_MS) {

            Serial.println("WiFi sigue caido, forzando reconexion");

            WiFi.reconnect();
            reconexionPedida = true;

        } else if (millis() - wifiLostSince > WIFI_LOST_RESTART_MS) {

            Serial.println("WiFi caido demasiado tiempo, reiniciando");

            ESP.restart();
        }

    } else if (wifiLostSince != 0) {

        wifiLostSince = 0;

        WiFi.setSleep(false);

        Serial.printf(
            "WiFi de vuelta: IP %s\n",
            WiFi.localIP().toString().c_str()
        );
    }
}

// ==================== API REQUEST ====================

void consultarAlarma() {

    if (WiFi.status() != WL_CONNECTED) {

        Serial.println("WiFi disconnected. Cannot query API.");

        apiDisponible = false;
        apiTexto = "Sin WiFi";

        return;
    }

    HTTPClient http;

    http.setConnectTimeout(API_CONNECT_TIMEOUT_MS);
    http.setTimeout(API_TIMEOUT_MS);

    if (!http.begin(API_URL)) {

        apiDisponible = false;
        apiTexto = "Error API";

        return;
    }

    int httpCode = http.GET();

    if (httpCode == HTTP_CODE_OK) {

        String payload = http.getString();

        JsonDocument doc;

        DeserializationError error = deserializeJson(doc, payload);

        if (!error &&
            doc["success"] == true &&
            doc["personas"].is<bool>() &&
            doc["bata"].is<bool>() &&
            doc["modo_alarma"].is<bool>()) {

            personas = doc["personas"].as<bool>();
            bata = doc["bata"].as<bool>();
            modoAlarma = doc["modo_alarma"].as<bool>();

            apiDisponible = true;

            Serial.printf(
                "API | Personas: %s | Bata: %s | Modo alarma: %s | PIR: %s\n",
                personas ? "SI" : "NO",
                bata ? "SI" : "NO",
                modoAlarma ? "SI" : "NO",
                digitalRead(PIR) ? "HIGH" : "LOW"
            );

            if (modoAlarma) {
                apiTexto = "Modo alarma activo";
            } else if (!personas) {
                apiTexto = "Laboratorio vacio";
            } else if (bata) {
                apiTexto = "Bata correcta";
            } else {
                apiTexto = "Falta bata";
            }

        } else {

            Serial.println("Invalid API response:");
            Serial.println(payload);

            apiDisponible = false;
            apiTexto = "Respuesta invalida";
        }

    } else {

        Serial.printf(
            "HTTP request failed. Code: %d (%s)\n",
            httpCode,
            HTTPClient::errorToString(httpCode).c_str()
        );

        apiDisponible = false;

        apiTexto = httpCode > 0
            ? "Error HTTP " + String(httpCode)
            : "Sin conexion Raspberry";
    }

    http.end();
}

// ==================== SETUP ====================

void setup() {

    Serial.begin(115200);

    pinMode(PIR, INPUT);
    pinMode(LED_A, OUTPUT);
    pinMode(LED_B, OUTPUT);
    pinMode(AUDIO, OUTPUT);

    digitalWrite(LED_A, LOW);
    digitalWrite(LED_B, LOW);
    digitalWrite(AUDIO, LOW);

    servo.attach(SERVO_PIN);
    servo.write(0);

    lcd.begin(16, 2);
    lcd.print("Conectando WiFi");

    WiFi.onEvent(
        logDisconnect,
        ARDUINO_EVENT_WIFI_STA_DISCONNECTED
    );

    connectWiFi();

    lcd.clear();
}

// ==================== MAIN LOOP ====================

void loop() {

    // 1. Monitor WiFi

    vigilarWiFi();

    // 2. Query API every second

    if (millis() - ultimaConsulta >= INTERVALO_CONSULTA) {

        ultimaConsulta = millis();

        consultarAlarma();
    }

    // 3. Read PIR sensor

    bool pir = digitalRead(PIR);

    if (pir != antes) {
        Serial.println(pir ? "PIR: Movimiento" : "PIR: Sin movimiento");
    }

    // 4. Determine alarm state

    if (!apiDisponible) {

        alarmaActiva = false;

    } else if (modoAlarma) {

        // Security mode: PIR detects movement

        alarmaActiva = pir;

    } else {

        // Normal mode: camera checks people and lab coats

        alarmaActiva = personas && !bata;
    }

    // 5. Control alarm hardware

    if (alarmaActiva) {

        if (!alarmaAnterior) {

            Serial.println("ALARM ACTIVATED");

            t = millis();
            lado = true;

            digitalWrite(LED_A, HIGH);
            digitalWrite(LED_B, HIGH);

            tone(AUDIO, 1500);

        } else if (millis() - t >= INTERVALO_SIRENA_MS) {

            t = millis();
            lado = !lado;

            digitalWrite(LED_A, lado ? HIGH : LOW);
            digitalWrite(LED_B, lado ? HIGH : LOW);

            tone(AUDIO, lado ? 1500 : 1000);
        }

        if (servoPos == servoObjetivo) {
            servoObjetivo = (servoObjetivo == 0) ? 180 : 0;
        }

    } else if (alarmaAnterior) {

        digitalWrite(LED_A, LOW);
        digitalWrite(LED_B, LOW);

        noTone(AUDIO);
        digitalWrite(AUDIO, LOW);

        servoObjetivo = 0;

        Serial.println("ALARM DEACTIVATED");
    }

    // 6. Move servo

    actualizarServo();

    // 7. Update LCD

    actualizarLCD(pir);

    // 8. Save previous state

    antes = pir;
    alarmaAnterior = alarmaActiva;
}
