# Security and deployment boundaries

This bridge can operate a physical alarm. The installer code is used only for
the PIMA protocol. Never reuse it as the HTTP token or remote command code.
Do not post configuration, credentials, private addresses, captured frames or
installation logs in public issues or pull requests. Report suspected security
problems through a private channel agreed with the maintainer.

## Secure defaults

- HTTP is disabled and its host port is not published by default. Enable it
  deliberately, use a random token of at least 32 URL-safe characters, and use
  TLS whenever binding beyond loopback. Only POST accepts commands; URL keys
  and GET mutations are removed.
- MQTT requires a username and password. TLS verifies the server certificate
  and hostname. Plaintext requires an explicit exception and exposes broker
  credentials and any command code to anyone able to observe the connection.
- Remote disarming is disabled by default on both transports. If you enable
  `allow_remote_disarm` without `command_code`, any client with publish access
  to the MQTT command topic can disarm the alarm. Check broker ACLs first.
  HTTP disarm always requires a Bearer token and a configured, matching code.
- When set, the server requires the separate 6-12 digit command code for
  every arm and disarm command on both transports. Keep it distinct from login.
  Code-bearing commands are limited to five attempts per minute, including
  successful attempts; all arm commands are limited to thirty per minute.
- Retained and duplicate MQTT deliveries are discarded. The bounded command
  queue gives each order five seconds from enqueueing to dispatch, including
  time waiting for the current poll and the initial panel read. An operation
  already sent can finish later. Failed physical commands are never retried
  automatically. Verify the actual alarm state before sending another.
  This does not provide cryptographic replay protection against an authorized
  client that deliberately submits a fresh copy; broker ACLs and TLS are essential.
- Protocol frames, HTTP URLs, authorization headers and command codes are not
  logged. State changes are not dumped to ordinary logs either.
- A stale, missing or unauthenticated status is unavailable, not disarmed.
  Availability requires a successful poll within fifteen seconds; output-query
  failures also invalidate the state when polling outputs. MQTT connectivity alone is not health.

## Broker authorization (apply separately during an approved deployment)

Use separate accounts for the bridge and Home Assistant. Deny anonymous access.
For the default topic prefix, the bridge may read `pima_alarm/command`, write
`pima_alarm/status`, `pima_alarm/zones`, `pima_alarm/last_success` and
`pima_alarm/LWT`, and publish only its own discovery
configuration topics. Home Assistant may write `pima_alarm/command` and read
the state, availability and discovery topics. Other IoT clients must have no
write permission on those topics, including state/discovery spoofing paths.
In external alert mode only, the trusted automation also needs publish access
to the exact status topic for non-retained events. This permission can spoof
panel state and alerts. Restrict it to a trusted publisher, avoid wildcard
grants, and keep it separate from command and discovery permissions.
During [panel migration](docs/UPGRADE-2026.12.md#panel-discovery-migration)
only, grant the bridge temporary read access to both exact panel discovery
topics and write access to the obsolete duplicate as well as the original.
Keep competing publishers and discovery consumers disconnected until retained
records have been checked. Revoke the extra grants afterward. Do not
paste a broad `readwrite #` rule into a shared broker.

The legacy PIMA Ethernet protocol itself has no TLS support here. Isolate that
connection with network segmentation and firewall rules, or use the serial
connection. Do not expose PIMA, MQTT or this API to the public Internet.

## Container and repository

The image starts a short root bootstrap to read Supervisor-owned options and
TLS files. It drops UID/GID to `pima`, clears supplementary groups except the
selected serial device group, and only then opens serial/network connections.
No Home Assistant configuration directory is mounted. `/ssl` remains read-only
for optional certificates; provision private keys with restrictive permissions.
UART mapping remains for serial installations; only the selected device group
is retained. Ethernet-only installations do not need serial access.

Before merging, configure the GitHub main-branch ruleset to require a pull
request and successful `Tests Python 3.12`, `Tests Python 3.13`,
`dependency-audit` and `container` checks. Keep force-push/deletion protections,
require review where another maintainer is available, and limit bypass rights.
Repository settings are not changed by this PR. No workflow pushes to main;
the changelog workflow produces a reviewable artifact with read-only permissions.

Runtime packages have pinned versions and PyPI hashes; the Python base and
GitHub actions use immutable digests/SHAs. CI tests both supported Python
versions, audits runtime dependencies weekly, builds the image and checks the
privilege drop. This is not a full OS-image CVE audit or a hardware certification.
Review Renovate updates and regenerate hashes when changing packages.

## Secret exposure response

Older HTTP access logs may contain URL keys; DEBUG logs may contain the installer
code. Review access to those logs privately and rotate credentials that were
exposed, coordinating installer-code changes with the alarm maintainer.
Deleting public text does not revoke a credential. Never commit live options,
certificate keys, backups or diagnostic captures. The source leak check is an
additional guard and does not replace manual review or historical secret scanning.
