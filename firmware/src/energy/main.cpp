// THEA energy node, at the main board: power per circuit, and the geyser switch.
//   thea/<home>/_/power {"circuit":"geyser","watts":2010}   every POWER_EVERY_S
// obeys thea/<home>/cmd/<relay device> {"action":"on"|"off"}
// Each relay turns itself off after its maximum run time, or if the hub goes quiet.
// Mains wiring: have an electrician fit the CT clamps, contactor and enclosure.

#include <Arduino.h>
#include <PZEM004Tv30.h>
#include <TheaNode.h>

struct Circuit { const char *id; uint8_t addr; };
struct RelayCfg { const char *device; int pin; uint32_t maxOnMin; };
Circuit circuits[] = CIRCUITS;
RelayCfg relayCfg[] = RELAYS;
const int CIRCUIT_COUNT = sizeof(circuits) / sizeof(circuits[0]);
const int RELAY_COUNT = sizeof(relayCfg) / sizeof(relayCfg[0]);

PZEM004Tv30 *meters[CIRCUIT_COUNT];
thea::Relay *relays[RELAY_COUNT];
uint32_t lastTx = 0;

void onCommand(const char *device, JsonDocument &cmd) {
  for (int i = 0; i < RELAY_COUNT; i++)
    if (relays[i]->handles(device)) relays[i]->command(cmd);
}

void setup() {
  Serial.begin(115200);
  for (int i = 0; i < CIRCUIT_COUNT; i++)
    meters[i] = new PZEM004Tv30(Serial2, PIN_PZEM_RX, PIN_PZEM_TX, circuits[i].addr);
  for (int i = 0; i < RELAY_COUNT; i++) {
    relays[i] = new thea::Relay(relayCfg[i].device, relayCfg[i].pin, relayCfg[i].maxOnMin,
                                RELAY_ACTIVE_HIGH, 5);
    relays[i]->begin();
  }
  thea::begin(onCommand);
}

void loop() {
  thea::loop();
  for (int i = 0; i < RELAY_COUNT; i++) relays[i]->guard();
  if (thea::connected() && millis() - lastTx >= POWER_EVERY_S * 1000UL) {
    lastTx = millis();
    for (int i = 0; i < CIRCUIT_COUNT; i++) {
      float w = meters[i]->power();
      if (isnan(w)) { Serial.printf("meter %s not answering\n", circuits[i].id); continue; }
      JsonDocument d;
      d["circuit"] = circuits[i].id;
      d["watts"] = round(w);
      thea::publish("power", d);
      thea::loop();
    }
  }
  delay(20);
}
