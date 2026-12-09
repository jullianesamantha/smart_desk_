// Copy this file to include/secrets.h and fill it in. secrets.h is gitignored; never commit it.
// Without secrets.h the desk still builds and reports over the USB cable only.
#pragma once

#define WIFI_SSID     "your-hotspot"          // 2.4 GHz only; enterprise (802.1X) networks do not work
#define WIFI_PASS     "your-wifi-password"
#define BACKEND_HOST  "192.168.x.x"           // the laptop's address; the backend prints it at startup
#define BACKEND_PORT  8000
#define DEVICE_TOKEN  "same-long-random-string-as-DEVICE_TOKEN-in-backend-env"
