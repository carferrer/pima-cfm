# PIMA Alarms for Home Assistant

Connect a PIMA Hunter Pro (32, 96 or 144 zones) through the PIMA serial
home-automation interface or the legacy Ethernet interface.

**Version 2026.12.06 requires manual migration.** Read
[the upgrade guide](docs/UPGRADE-2026.12.md) before installing.
No deployment is performed by tests or by opening a pull request.

The installer login code is required by the PIMA protocol. Store it only in
the private add-on options, never in the repository or a command line.
It is separate from the optional remote command code and HTTP authorization token.

## Configuration

For serial installations upgrading from 2026.09.02 on an isolated network,
see the [local MQTT example without TLS](docs/UPGRADE-2026.12.md#example-for-20260902-with-local-mqtt-and-no-tls).

| Option | Default / purpose |
| --- | --- |
| login | Required installer code, 4-6 ASCII digits; kept as a string |
| zones | 32; supported values are 32, 96 and 144 |
| serialport | Explicit serial device, or autodetect only when exactly one exists |
| pima_host / pima_port | Alternative Ethernet connection; port defaults to 10001 |
| mqtt_host / mqtt_port | core-mosquitto / 8883 |
| mqtt_user / mqtt_pass | Required dedicated broker credentials |
| mqtt_tls | true; validates certificate and hostname |
| mqtt_ca | Optional private CA certificate file |
| mqtt_cert / mqtt_key | Optional client certificate and key, provided together |
| allow_insecure_mqtt | false; explicit exception for isolated plaintext MQTT |
| mqtt_topic | pima_alarm |
| mqtt_client_id | Empty; let the MQTT client generate an identifier |
| mqtt_discovery_prefix | homeassistant |
| mqtt_discovery_max_zone | 8; cannot exceed the configured number of zones |
| allow_remote_disarm | false |
| command_code | Optional independent 6-12 digit code; required if remote disarm is enabled; applies to all arm/disarm commands |
| http_enabled | false |
| http_host / port | 127.0.0.1 / 7777; loopback is inside the container |
| key | Required only when HTTP is enabled; random URL-safe token of at least 32 characters |
| ssl_cert / ssl_key | HTTPS certificate/key; TLS required beyond loopback |
| log_level | WARNING; protocol frames and secrets are never dumped |

Read [SECURITY.md](SECURITY.md) for broker ACLs, network isolation, credential
rotation and remaining deployment responsibilities. Broker setup and firewall
changes must be performed separately, with the installation owner's approval.

## HTTP API

Use a private client-side credential store to supply the Authorization header.
Do not place tokens in URLs or paste credential-bearing commands into shell history.

- GET /pima/status with Authorization: Bearer <token> returns a fresh status,
  or 503 if the alarm is unavailable.
- POST /pima with the same header and application/json accepts a validated
  command object. Fields: command = arm, mode = full_arm/home1/home2/disarm,
  optional partitions = integer array (default [1]), and code when configured.
- A 202 response acknowledges the queue only. Verify the resulting physical state.
  A command can expire or fail and will not be automatically retried.
- Invalid input returns 4xx; invalid authentication does not stop the server.

## MQTT

Commands use <mqtt_topic>/command with retain=false. Status and availability are
retained on <mqtt_topic>/status and <mqtt_topic>/LWT. Home Assistant discovery
publishes the required command template, including REMOTE_CODE when applicable.
The actual command code is never included in discovery. Never grant other IoT
clients write access to command, status, availability or discovery topics.

### Readings and availability

The following retained topics are relative to `mqtt_topic`. Grant the bridge
write access and Home Assistant read access before upgrading.

| Topic | What it reports |
|---|---|
| `/zones` | Open and alarmed zones from each changed, authenticated SYSTEM sample, including samples received while waiting for outputs. |
| `/status` | The latest complete sample with verified outputs. The alarm panel reports `triggered` while output 0 or 1 is active. |
| `/last_success` | UTC timestamp of the most recent valid SYSTEM reading, even without state changes. |
| `/LWT` | Availability of the complete alarm state. Missing outputs or a sample aged 15 seconds makes it unavailable. |

The diagnostic sensor **Última lectura correcta** remains visible during a
panel outage. It measures communication with the panel, not the age of the
last change or confirmation of siren state. A successful SYSTEM read can
advance it even if the subsequent output read fails. Reconnection replays
the original time. Consider excluding this frequent diagnostic from Recorder
history if storage is limited.

Use the [local verification instructions](docs/UPGRADE-2026.12.md#local-verification)
before proposing changes. Hardware validation remains a separate maintenance task.
