// What every THEA node shares:
//   * Wi-Fi from the phone over Bluetooth (no Wi-Fi password in the code)
//   * MQTT over TLS, only to a hub signed by the home's own CA
//   * its own login; online/offline status the broker reports if it dies
//   * password-protected updates over the home network
//   * a watchdog that reboots it if it ever hangs
//   * relays that switch themselves off if the hub goes quiet or they run too long,
//     and that tell the hub what they actually did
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
//   * off at boot, during an update, after maxOnMin, and if the hub is gone offlineOffMin
//   * after running too long it refuses to start again for TRIP_LOCKOUT_MIN
//   * never restarts within MIN_OFF_S of stopping (protects the pump and contactor)
//   * reports {"device","on","why"} as kind "relay" on every change and on reconnect,
//     so the hub always knows the real state
class Relay {
 public:
  static const uint32_t MIN_OFF_S = 60;
  static const uint32_t TRIP_LOCKOUT_MIN = 30;

  Relay(const char *device, int pin, uint32_t maxOnMin, bool activeHigh = true,
        uint32_t offlineOffMin = 2);
  void begin();
  bool set(bool on, const char *why);      // false if it refused to switch on
  bool on() const { return on_; }
  uint32_t onForMs() const { return on_ ? millis() - since_ : 0; }
  void guard();                            // call every loop(): max run time, hub lost
  bool handles(const char *device) const;
  void command(JsonDocument &cmd);         // {"action":"on"|"off"}
  const char *device() const { return device_; }
  void report();                           // tell the hub the current state

  static void allOff(const char *why);     // every relay on this node, e.g. before an update
  static void reportAll();

 private:
  const char *device_;
  int pin_;
  uint32_t maxOnMs_, offlineOffMs_;
  bool activeHigh_, on_ = false;
  uint32_t since_ = 0;                     // when it last switched
  bool locked_ = false;                    // tripped on run time: no restart for a while
  uint32_t lockedAt_ = 0;
  const char *why_ = "boot";
  bool reported_ = false;
};

}  // namespace thea
