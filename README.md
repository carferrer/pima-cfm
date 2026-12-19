# Home Assistant Add-on: PIMA Alarms

**[Guía de configuración en español](docs/CONFIGURACION.md)** · Parámetros, valores predeterminados, incompatibilidades y ejemplos de configuración.

![Supports amd64 Architecture][amd64-shield] 

## About

Use this add-on to add support for PIMA Alarms. See [here](https://github.com/carferrer/pima-cfm) for more details.


[amd64-shield]: https://img.shields.io/badge/amd64-yes-green.svg
# Security update 2026.12.06

This version changes authentication and secure defaults. Read
[the migration guide](docs/UPGRADE-2026.12.md), [configuration](DOCS.md), and
[security guidance](SECURITY.md) before installing. HTTP and remote disarming
are disabled by default; MQTT requires credentials and defaults to verified TLS.
