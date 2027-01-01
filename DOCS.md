# PIMA Alarms for Home Assistant

**[Guía completa de configuración en español](docs/CONFIGURACION.md)** · Incluye las combinaciones admitidas, los ajustes que impiden arrancar y ejemplos en YAML.

Connect a PIMA Hunter Pro (32, 96 or 144 zones) through the PIMA serial
home-automation interface or the legacy Ethernet interface.

**Version 2026.12.06 requires manual migration.** Read
[the upgrade guide](docs/UPGRADE-2026.12.md) before installing.
No deployment is performed by tests or by opening a pull request.

The installer login code is required by the PIMA protocol. Store it only in
the private add-on options, never in the repository or a command line.
It is separate from the optional remote command code and HTTP authorization token.

## Home Assistant panel

The optional switches `show_arm_home`, `show_arm_night` and `show_arm_away`
default to true. They select which arm actions the MQTT panel advertises to
Home Assistant. Disarm is a built-in action and remains subject to
`allow_remote_disarm` and the configured authentication policy. Hiding an action
does not restrict direct MQTT commands or filter reported states.
Home Assistant controls translated labels and their order. Some releases
keep earlier actions until the MQTT integration is reloaded. Plan a
maintenance window for that step, as it affects all MQTT devices.

The panel defaults to these six visibility settings:

```yaml
show_arm_home: true
show_arm_night: true
show_arm_away: true
show_arm_vacation: false
show_arm_custom_bypass: false
show_trigger: false
```

**Leave the last three off for normal use.** They are for previewing future
buttons. The bridge has no matching physical commands. Pressing one sends a
non-retained `panel_request` to the command topic without a code. The bridge
logs a warning and takes no action. It never arms the panel, bypasses a zone,
activates a siren or reports a new state for these requests. A request is not
proof that the alarm is armed. `show_trigger` controls the button only.
It does not change `triggered` detection or notifications.

The MQTT device shows the bridge software version. The separate Supervisor
device record may retain an older version until the Supervisor integration
reloads. Check the installed version on the app's update entity.

## Configuration

For serial installations upgrading from 2026.09.02 on an isolated network,
see the [local MQTT example without TLS](docs/UPGRADE-2026.12.md#example-for-20260902-with-local-mqtt-and-no-tls).

| Option | Default / purpose |
| --- | --- |
| login | Required installer code, 4-6 ASCII digits; kept as a string |
| zones | 32; supported values are 32, 96 and 144 |
| poll_outputs | true. Read physical outputs after each SYSTEM poll and arm/disarm response. |
| session_keepalive_interval | 0 disables the experiment. Otherwise 60–3600 seconds between serial probes, only when poll_outputs is false. |
| adaptive_serial_renewal | false. Experimental timing for the first LOGIN during an active serial poll. See [adaptive renewal](#adaptive-serial-renewal). |
| renewal_pattern_extra_ms | 0 disables the extra wait. Accepts 0–200 ms. Requires adaptive serial renewal. See [renewal timing experiment](#renewal-timing-experiment). |
| trigger_from_outputs | true. Use outputs 0 and 1 for the MQTT panel's triggered state when polled. |
| cleanup_legacy_panel | false. Temporary, verified [duplicate discovery cleanup](docs/UPGRADE-2026.12.md#panel-discovery-migration) with discovery consumers disconnected. |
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
| allow_remote_disarm | false. Explicitly enable to permit remote disarming. |
| command_code | Separate 6-12 digit string. Optional for MQTT, mandatory for HTTP disarm. If set, required on every arm and disarm command. |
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
  HTTP disarm requires the Bearer token, `allow_remote_disarm: true` and the
  correct configured code. Without a configured code, HTTP disarm returns
  403 even when MQTT disarm is allowed.
- A 202 response acknowledges the queue only. Verify the resulting physical state.
  A command can expire or fail and will not be automatically retried.
- Invalid input returns 4xx; invalid authentication does not stop the server.

## MQTT

Omit `command_code` to use the original MQTT commands without a keypad prompt.
With `allow_remote_disarm: true` and no code, **any client allowed to publish
to the command topic can disarm the panel**. Restrict publish permissions first.
If a code is set, the panel asks for it on arm and disarm, and automations
must supply it too.

Commands use <mqtt_topic>/command with retain=false. Status and availability are
retained on <mqtt_topic>/status and <mqtt_topic>/LWT. Home Assistant discovery
publishes the required command template, including REMOTE_CODE when applicable.
The actual command code is never included in discovery. Never grant other IoT
clients write access to command, status, availability or discovery topics.

The panel uses `<mqtt_discovery_prefix>/alarm_control_panel/pima_alarm/config`.
Before upgrading check for a retained duplicate and follow the
[panel migration guide](docs/UPGRADE-2026.12.md#panel-discovery-migration).
Normal reconnects never clear either panel topic.

### Serial commands and session expiry

The original five-second limit runs from queuing an arm or disarm request
to sending it to the panel. It includes waiting for the port and any login
needed before transmission. The same rules apply to MQTT and HTTP.

- If the panel sends a valid IDLE before dispatch, the bridge renews the
  session first. It checks the original deadline, availability and shutdown
  again before using the authenticated SYSTEM reply slot. If cancelled,
  the bridge acknowledges that frame and skips the physical command.
- If IDLE arrives after dispatch, the bridge renews to read the actual
  state. It never repeats the physical command. A new valid IDLE may allow
  one additional LOGIN. This exchange skips the adaptive polling delay.

### Confirming arm and disarm commands

The bridge checks all requested partitions in the first complete, authenticated
reply. If any still show another mode, it checks normal readings for up to six
more seconds. This adds no queries, holds no port lock between readings and
never repeats the command. A new command supersedes the previous check.
Neither a login nor a command acknowledgement alone confirms the mode.

When arming partition 1, an unchanged snapshot (even with a different command
acknowledgement) can wait so it does not replace a temporary `arming` indication.
Changes to partitions, zones, faults or outputs still go through immediately.
Disarm requests and MQTT reconnects always report the actual available state.
The bridge never invents an armed state. The rules for `triggered`, required
outputs, availability and the last successful reading stay the same.

If the check times out or the status becomes unavailable, look for
`Alarm command not confirmed` at WARNING level. The next complete reading
clears any deferred status update, even if the mode is unchanged. Check the
panel before deciding whether to send another command.

### Readings and availability

The following retained topics are relative to `mqtt_topic`. Grant the bridge
write access and Home Assistant read access before upgrading.

| Topic | What it reports |
|---|---|
| `/zones` | Open and alarmed zones from each changed, authenticated SYSTEM sample, including samples received while waiting for outputs. |
| `/status` | Panel snapshot with verified outputs when polled. Otherwise `outputs` is JSON `null`. |
| `/last_success` | UTC timestamp of the most recent valid SYSTEM reading, even without state changes. |
| `/LWT` | Availability of the complete alarm state. A failed required read or a sample aged 15 seconds makes it unavailable. |

### Choosing the source of triggered

| poll_outputs | trigger_from_outputs | MQTT panel behavior |
|---|---|---|
| true | true | Default. Output 0 or 1 sets `triggered`. |
| true | false | Monitor real outputs but leave the alert decision to an external automation. |
| false | either | SYSTEM only. External alerts only, with no independent siren detection. |

Alarmed zones remain independent sensors in every mode. They never substitute for
verified outputs. With polling enabled a failed output read still invalidates
the panel even when an external automation controls alerts. With polling disabled,
a valid authenticated SYSTEM sample suffices for availability. MQTT and HTTP
return `outputs: null` for unobserved outputs and `outputs: []` for verified inactivity.

See [external alerts](docs/UPGRADE-2026.12.md#external-alerts) before changing
either option. Check that the external source covers the required alarm types.

### Experimental serial session maintenance

The default of `0` preserves existing behavior. To test whether occasional
read requests extend the panel's session with external alerts, use:

```yaml
poll_outputs: false
trigger_from_outputs: false
session_keepalive_interval: 480
```

With this example, after eight minutes the next eligible authenticated
SYSTEM frame receives a single READ OUTPUTS in place of its usual IDLE
acknowledgement. A valid OUTPUTS reply receives its own acknowledgement.
The timer restarts after login, reconnection, a confirmed
arm/disarm response or an attempted probe. Pending commands take priority.
An exchange already in progress can delay a new command. Its five-second
dispatch deadline still applies. TCP connections and regular output polling
never issue additional probes.

The output bits are discarded. They cannot change `triggered`, advance the
timestamp or extend the 15-second availability window. An interleaved valid
SYSTEM is processed normally. An IDLE can still initiate normal login.
A missing reply is not retried. Serial I/O errors still cause a disconnect.

An OUTPUTS reply alone does not establish that the panel extends its session.
Compare login frequency, gaps between SYSTEM samples and availability over
equal periods with the same panel interval. At DEBUG level look for
`Serial session probe`. The log distinguishes an OUTPUTS reply from an
interleaved SYSTEM frame. Set the interval back to `0` to stop the experiment.

### Adaptive serial renewal

Leave `adaptive_serial_renewal: false` for the existing immediate response.
With `true`, an early, valid IDLE during normal serial polling can delay the
first LOGIN until 1.6 seconds after the last authenticated SYSTEM sample.
The requested delay is capped at 200 ms. For example, an IDLE at 1.5 seconds
adds 100 ms. At 1.6 seconds or later the base wait is zero. The timing
is experimental and the panel may still need a retry.

Pending commands skip this delay. During the wait the bridge checks for
commands and shutdown every 20 ms. The serial exchange still has to finish
before a command can use the port. The five-second command deadline and
15-second freshness check stay in force. A retry never adds this wait.
Startup, TCP, commands and replies to maintenance probes are unchanged.
The option works independently of `poll_outputs` and `session_keepalive_interval`.

For a comparison, change only this option. Compare the fraction of renewals
that need a retry, the gaps between successful readings and any availability
losses. DEBUG logs show the sample age and actual wait separately from the
LOGIN exchange. Restore `false` if delays, command expirations or failures
increase. No MQTT discovery changes are needed.

### Renewal timing experiment

Leave `renewal_pattern_extra_ms: 0` to keep the previous behavior. This
option only takes effect when `adaptive_serial_renewal` is enabled on a
serial connection. The bridge measures the interval from the authenticated
SYSTEM that confirmed the previous renewal to the last authenticated SYSTEM
before the first IDLE. It uses a monotonic clock at frame reception, before
the ACK. Startup and recovery need a successful renewal to establish a new
reference.

If the interval rounded to milliseconds is **595720–595760 ms inclusive**,
the bridge adds the configured time to the base wait before the first LOGIN.
The total requested wait stays within 200 ms. Pending commands skip the wait
and a new command interrupts it. The bridge skips the extra time when the
last sample is within 200 ms of expiring. Retries and replies to maintenance
probes keep their existing timing.

For example, to try 100 ms with adaptive renewal already enabled, change
only `renewal_pattern_extra_ms` to `100`. A match with a 130 ms base wait
requests 200 ms in total. A match with a zero base wait requests 100 ms.
This pattern is an observation from one installation. Its effect on retries
has yet to be verified on hardware.

Compare similar periods with the same panel interval. At DEBUG level,
`Serial renewal pattern` reports a match and the planned extra time.
`Serial renewal timing` reports the actual total wait. Count retries both
among matches and across all renewals. Check for longer gaps, expired
commands and availability losses. Restore `renewal_pattern_extra_ms: 0` to
end the trial while keeping adaptive renewal enabled.

### Serial recovery and renewal

When an established serial poll receives zero bytes for seven seconds,
the bridge marks the panel offline immediately. It listens once more on
the same port without sending anything first. A second timeout closes
the port and starts reconnect delays of 1, 2, 4, 8 seconds and so on,
capped at 60 seconds. A failed initial connection, an I/O error or
unrecoverable invalid data skips the extra listen. Normal operation
resumes only after a fresh authenticated status and any required outputs.
Commands remain blocked while offline.

During an active serial renewal, a fresh valid IDLE directly after LOGIN
permits one more LOGIN instead of the usual acknowledgement. Further
IDLEs are acknowledged while waiting for SYSTEM, with a limit of four
reply frames in total. Silence or a failed write cannot trigger a resend.
The startup handshake and TCP are unchanged. See
[serial commands and session expiry](#serial-commands-and-session-expiry)
for the distinction between a LOGIN retry and a physical command.

At DEBUG level, look for `Serial renewal` and `Serial status`. Diagnostics
include elapsed time, bytes received and failed CRC candidates. The scanner
checks overlapping frames, so the CRC count is not a count of lost samples.
Serial I/O warnings identify the operation without printing the frame,
credentials or exception text.

### Diagnostic timestamp

The diagnostic sensor **Última lectura correcta** remains visible during a
panel outage. It measures communication with the panel, not the age of the
last change or confirmation of siren state. A successful SYSTEM read can
advance it even if the subsequent output read fails. Reconnection replays
the original time. Consider excluding this frequent diagnostic from Recorder
history if storage is limited.

Use the [local verification instructions](docs/UPGRADE-2026.12.md#local-verification)
before proposing changes. Hardware validation remains a separate maintenance task.
