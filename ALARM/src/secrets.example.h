// Copy this file to secrets.h (git-ignored) and fill it in.
// Never put real credentials in main.cpp: this repository is public.
#pragma once

#define WIFI_SSID     "Tec"

// WPA2-Enterprise (PEAP): anonymous identity, then the account's user name and
// password. All four values are required.
#define EAP_IDENTITY  "anonymous"
#define EAP_USERNAME  "A01234567@tec.mx"
#define EAP_PASSWORD  "your-password"
