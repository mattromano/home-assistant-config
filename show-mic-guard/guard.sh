#!/bin/bash
# Re-grant Kitchen Home's microphone on the Echo Shows if it has been revoked.
# Both lost it twice (Dec 2026); the app keeps recording until its process restarts, then goes silent.
for ip in 192.168.4.113 192.168.4.131; do
  adb connect $ip:5555 >/dev/null 2>&1
  out=$(timeout 20 adb -s $ip:5555 shell dumpsys package com.kitchenhome 2>/dev/null) || { echo "$ip: unreachable"; continue; }
  if ! grep -q "RECORD_AUDIO: granted=true" <<<"$out"; then
    timeout 20 adb -s $ip:5555 shell pm grant com.kitchenhome android.permission.RECORD_AUDIO \
      && echo "$ip: mic permission was missing, granted again"
  fi
done
