#!/bin/sh
# Compile every node type with dummy secrets. Nothing is flashed.
cd "$(dirname "$0")" && exec "${PIO:-pio}" run -e room_check -e kitchen_check -e energy_check \
  -e water_check -e inverter_check -e door_check "$@"
