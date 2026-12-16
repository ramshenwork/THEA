#!/bin/sh
# Compile every node type with dummy secrets. Nothing is flashed.
PIO="${PIO:-pio}"
case "$PIO" in */*) PIO="$(cd "$(dirname "$PIO")" && pwd)/$(basename "$PIO")";; esac
cd "$(dirname "$0")" && exec "$PIO" run -e room_check -e kitchen_check -e energy_check \
  -e water_check -e inverter_check -e door_check "$@"
