// Pulls in this node's settings. A real build reads config/<node>/node_config.h
// (git-ignored, filled from `python -m thea node-secret`). The *_check builds
// only prove the code compiles: they use the example file with dummy secrets
// and an unreachable hub, so a check build can never join a real home.
#pragma once

#ifdef THEA_CI_CHECK
  #include "node_config.example.h"
  #undef MQTT_HOST
  #undef MQTT_PASS
  #undef PROV_POP
  #undef OTA_PASSWORD
  #define MQTT_HOST    "compile-check.invalid"
  #define MQTT_PASS    "compile-check-only-not-a-secret"
  #define PROV_POP     "compile-check"
  #define OTA_PASSWORD "compile-check-only"
#else
  #if !__has_include("node_config.h")
    #error "Copy config/<node>/node_config.example.h to node_config.h, then fill it from `python -m thea node-secret`"
  #endif
  #include "node_config.h"
#endif

#ifndef PIN_PROV_BTN
  #define PIN_PROV_BTN 0
#endif
#ifndef MQTT_USER
  #define MQTT_USER THEA_NODE
#endif

namespace thea_cfg {
constexpr bool sameStr(const char *a, const char *b) {
  return *a == *b && (*a == 0 || sameStr(a + 1, b + 1));
}
}
static_assert(!thea_cfg::sameStr(MQTT_PASS, "CHANGE_ME"), "Set MQTT_PASS (python -m thea node-secret)");
static_assert(!thea_cfg::sameStr(PROV_POP, "CHANGE_ME"), "Set PROV_POP (python -m thea node-secret)");
static_assert(!thea_cfg::sameStr(OTA_PASSWORD, "CHANGE_ME"), "Set OTA_PASSWORD (python -m thea node-secret)");
static_assert(sizeof(MQTT_PASS) > 16, "MQTT_PASS is too short");
