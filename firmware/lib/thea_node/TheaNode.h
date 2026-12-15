// What every THEA node shares:
//   * Wi-Fi from the phone over Bluetooth (no Wi-Fi password in the code)
//   * MQTT over TLS, only to a hub signed by the home's own CA
//   * its own login; online/offline status the broker reports if it dies
//   * password-protected updates over the home network
//   * a watchdog that reboots it if it ever hangs
//   * relays that switch themselves off if the hub goes quiet or they run too long
// Talks only to the hub on the home network. No cloud.
#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>

#include "thea_config.h"

namespace thea {

using CommandHandler = void (*)(const char *device, JsonDocument &cmd);
using TagsHandler = void (*)(JsonArray tags);

void begin(CommandHandler onCommand = nullptr);
void control(const char *device);          // receive thea/<home>/cmd/<device>
void wantTags(TagsHandler onTags);         // receive the household tag allowlist
void loop();                               // call every loop()
bool publish(const char *kind, JsonDocument &doc);
bool connected();
bool wifiUp();
uint32_t offlineMs();                      // how long the hub has been unreachable (0 = reachable)

// A relay (motor contactor, geyser) that fails safe on its own.
class Relay {
 public:
  Relay(const char *device, int pin, uint32_t maxOnMin, bool activeHigh = true,
        uint32_t offlineOffMin = 2);
  void begin();
  void set(bool on, const char *why);
  bool on() const { return on_; }
  uint32_t onForMs() const { return on_ ? millis() - since_ : 0; }
  void guard();                            // call every loop(): max run time, hub lost
  bool handles(const char *device) const;
  void command(JsonDocument &cmd);         // {"action":"on"|"off"}
  const char *device() const { return device_; }

 private:
  const char *device_;
  int pin_;
  uint32_t maxOnMs_, offlineOffMs_;
  bool activeHigh_, on_ = false;
  uint32_t since_ = 0;
};

}  // namespace thea
