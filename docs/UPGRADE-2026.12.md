# Upgrade to 2026.12.06 (manual migration required)

This is a breaking security update. Preparing or merging this PR does not modify
the running Home Assistant installation. Do not publish/install a release until
the migration and a maintenance window have been reviewed. The add-on declares
`breaking_versions` so Supervisor can identify the configuration change.

1. Make a private backup of the current add-on configuration and record the
   installed image version. Do not commit the backup. Ensure the physical alarm
   remains operable from its keypad throughout testing.
2. Create dedicated broker credentials and topic ACLs as described in SECURITY.md.
   Set `mqtt_user`, `mqtt_pass`, `mqtt_tls: true`, `mqtt_port: 8883` and the broker
   CA path in `mqtt_ca` when using a private CA. Client certificates are optional
   (`mqtt_cert` plus `mqtt_key`). Certificate verification cannot be disabled.
   If the broker has no TLS listener, explicitly choose `mqtt_tls: false`,
   `allow_insecure_mqtt: true`, and its actual port (commonly 1883), restricted
   to an isolated local connection. This exception transmits credentials and
   command codes without encryption; it must not cross an untrusted network.
3. Keep `allow_remote_disarm: false` unless remote disarming is required. To
   enable it, choose a separate 6-12 digit `command_code` and enable the option.
   Do not reuse the installer code. Discovery will ask for the command code for
   both arming and disarming. Automations must include it when configured.
4. HTTP is off by default. MQTT-only installations need no HTTP key or published
   port. Existing `port` and `key` fields do not enable HTTP. If needed, set
   `http_enabled`, `http_host`, `port`, a random `key`, and TLS certificate/key
   paths. The container port is 7777; keep that internal port when using the
   add-on's port mapping. Enable the host mapping separately. Non-loopback
   bindings require TLS; loopback is inside the container, not the host.
5. HTTP clients must use `Authorization: Bearer <token>` and GET `/pima/status`
   for reads, POST `/pima` with an `application/json` body for commands. Query
   keys and mutating GET requests are rejected. POST returns 202 for a queued
   command, not proof that the alarm changed state; inspect the resulting status.
6. Old retained MQTT commands must be removed privately during migration.
   The bridge rejects retained/duplicate deliveries and expires queued work,
   but broker authorization must still prevent untrusted publishers.
7. Test serial/Ethernet connection, loss/recovery, availability, arming and
   deliberately authorized disarming on the actual device in a maintenance
   window. Verify 32/96/144-zone mapping for the installed model. Local tests
   simulate the protocol; they cannot certify device timing or hardware behavior.
8. Roll back to the recorded image and private configuration if needed, restore
   the prior discovery configuration, and keep network/ACL containment in place.
   A rollback restores the old software's vulnerabilities.

## Example for 2026.09.02 with local MQTT and no TLS

Use this only on a trusted, isolated connection. MQTT credentials, commands
and sensor data travel in clear text. Keep the broker off the public Internet.
Leave TLS enabled on any existing encrypted clients.

Back up your private settings and stop PIMA before the manual update. Save
the new options before starting it again. Replace the four placeholders
locally and keep your current serial path, zone count, discovery limit,
broker host, port and topic prefixes. Keep your existing `mqtt_client_id`
if set. Do not configure `pima_host` alongside `serialport`.

```yaml
log_level: WARNING
login: "<installer-code>"
serialport: "/dev/serial/by-id/<serial-device>"
zones: "32"
poll_outputs: true
trigger_from_outputs: true
mqtt_discovery_max_zone: 8
mqtt_host: core-mosquitto
mqtt_port: 1883
mqtt_user: "<broker-user>"
mqtt_pass: "<broker-password>"
mqtt_topic: pima_alarm
mqtt_discovery_prefix: homeassistant
mqtt_tls: false
allow_insecure_mqtt: true
allow_remote_disarm: false
http_enabled: false
```

Keep the installer code quoted to preserve leading zeroes. The two MQTT
switches above are both required for plaintext. Port 1883 alone does not
disable TLS. Check the permissions below before starting PIMA. Verify the
diagnostic timestamp and zone changes before relying on any automations.

## MQTT discovery and retained state

Allow the bridge to publish and Home Assistant to subscribe to the new
`<mqtt_topic>/zones` and `<mqtt_topic>/last_success` topics. Keep the existing
status, availability, command and discovery permissions. Open and alarming
zone sensors keep their discovery paths and unique IDs. Discovery now reads
their values from `/zones` so they can update before the output response.
Manual subscribers to `/status` still receive complete snapshots only.

Verify that the diagnostic timestamp advances while zones are unchanged,
and that an output timeout makes the panel unavailable without clearing a
triggered alarm. On rollback, restore the previous discovery configuration
and remove only the new sensor's discovery and retained data if appropriate.

## External alerts

If a trusted automation already decides whether to send a critical notification,
override these two options in the example above to keep collecting siren data.

```yaml
poll_outputs: true
trigger_from_outputs: false
```

- The bridge keeps publishing retained JSON snapshots. Only the trusted
  automation sends the exact **non-retained** text `triggered` on
  `<mqtt_topic>/status` when notifications are enabled. When muted, omit that
  event. Keep local actions independent. No command or mute entity is required
  by the bridge. See [broker permissions](../SECURITY.md).
- The external template also accepts plain `arming` and `disarming`. Text
  events are transient. The next valid panel snapshot (including a reconnect)
  restores the partition state. A status message cannot operate the alarm.
- Check for previous discovery publishers before switching. Keep the existing
  bridge topic `<mqtt_discovery_prefix>/alarm_control_panel/pima_alarm/pima_alarm/config`
  and unique ID `pima_alarm`. Back up and retire conflicting overrides, including
  any retained configuration on the shorter `.../alarm_control_panel/pima_alarm/config`
  path, during migration. The bridge never deletes another publisher's panel.
- Compare `outputs` and `alarmed zones` in the same `/status` snapshot with
  the automation's decision. A physical alarm alone will no longer generate
  `triggered` in external mode, even if the automation is offline. Verify both
  muted and unmuted behavior and independent protection before relying on it.
- Only consider `poll_outputs: false` after validation. It skips output requests
  entirely, including after commands. This also selects external alerts even if
  `trigger_from_outputs` was left at its default. Restore both options to
  `true` for automatic siren-based detection.

## Other compatibility changes

- Command partitions are a JSON array of unique integers from 1 to 16; strings,
  booleans and comma-separated query lists are rejected.
- A selected serial device is required if discovery finds zero or multiple
  `/dev/serial/by-path` entries. The runtime keeps only that device's group.
- CLI secret flags are removed. Start with `--options-file /path/to/private.json`;
  file permissions must restrict that file to the service owner. Manual root
  installations need the `pima` system account, or should run as an existing
  unprivileged service account with access to the chosen serial device.
- The HTTP listener has at most eight concurrent requests, a three-second socket
  timeout and a ten-second total request deadline. Commands run in a separate
  bounded worker queue; MQTT's network callback never performs alarm I/O.
- Paho MQTT uses the version 2 callback API. Runtime dependencies are pinned.
- The changelog workflow emits an artifact; maintainers integrate it through a
  reviewed PR instead of a workflow pushing directly to main.
- `image_tag: latest` was removed: Supervisor selects the tag from `version`.

## Local verification

Use an isolated virtual environment, install `requirements.txt` with
`pip install --require-hashes -r requirements.txt`, then install
`requirements-dev.txt`. Run `python -m pytest -q`, `python -m ruff check .` and
`python scripts/check_public_files.py`. Tests use synthetic credentials and
fakes, never the running alarm or Home Assistant. CI additionally builds the
container and tests dropping root with networking disabled.
