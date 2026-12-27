"""Validated configuration. Secret values never appear in errors or argv."""
from dataclasses import dataclass
import json
from pathlib import Path
import re


@dataclass(repr=False)
class Settings:
    login: str = ''
    zones: int = 32
    poll_outputs: bool = True
    session_keepalive_interval: int = 0
    trigger_from_outputs: bool = True
    cleanup_legacy_panel: bool = False
    show_arm_home: bool = True
    show_arm_night: bool = True
    show_arm_away: bool = True
    show_arm_vacation: bool = False
    show_arm_custom_bypass: bool = False
    show_trigger: bool = False
    serialport: str = ''
    pima_host: str = ''
    pima_port: int = 10001
    mqtt_host: str = 'core-mosquitto'
    mqtt_port: int = 8883
    mqtt_user: str = ''
    mqtt_pass: str = ''
    mqtt_client_id: str = ''
    mqtt_topic: str = 'pima_alarm'
    mqtt_discovery_prefix: str = 'homeassistant'
    mqtt_discovery_max_zone: int = 8
    mqtt_tls: bool = True
    mqtt_ca: str = ''
    mqtt_cert: str = ''
    mqtt_key: str = ''
    allow_insecure_mqtt: bool = False
    allow_remote_disarm: bool = False
    command_code: str = ''
    http_enabled: bool = False
    http_host: str = '127.0.0.1'
    port: int = 7777
    key: str = ''
    ssl_cert: str = ''
    ssl_key: str = ''
    log_level: str = 'WARNING'
    adaptive_serial_renewal: bool = False
    renewal_pattern_extra_ms: int = 0

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or set(data) - set(cls.__dataclass_fields__):
            raise ValueError('Unknown configuration options or invalid object.')
        settings = cls()
        for name, value in data.items():
            if value is None:
                continue
            default = getattr(settings, name)
            if name == 'zones' and isinstance(value, str) and value in ('32', '96', '144'):
                value = int(value)
            if type(value) is not type(default):
                raise ValueError(f'Invalid type for option {name}.')
            setattr(settings, name, value)
        if not re.fullmatch(r'[0-9]{4,6}', settings.login):
            raise ValueError('login must contain 4 to 6 ASCII digits.')
        if settings.zones not in (32, 96, 144):
            raise ValueError('Unsupported zones value.')
        interval = settings.session_keepalive_interval
        if interval and not 60 <= interval <= 3600:
            raise ValueError('session_keepalive_interval must be 0 or 60 to 3600 seconds.')
        if not 0 <= settings.renewal_pattern_extra_ms <= 200:
            raise ValueError('renewal_pattern_extra_ms must be 0 to 200 milliseconds.')
        if not 0 <= settings.mqtt_discovery_max_zone <= settings.zones:
            raise ValueError('Invalid discovery zone limit.')
        if settings.log_level not in ('CRITICAL', 'ERROR', 'WARNING', 'INFO', 'DEBUG'):
            raise ValueError('Invalid log_level.')
        for name in ('mqtt_port', 'pima_port', 'port'):
            if not 1 <= getattr(settings, name) <= 65535:
                raise ValueError(f'Invalid {name}.')
        for name in ('mqtt_topic', 'mqtt_discovery_prefix'):
            if not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', getattr(settings, name)):
                raise ValueError(f'Invalid {name}. Wildcards are not allowed.')
        if settings.pima_host and settings.serialport:
            raise ValueError('Select either serial or Ethernet, not both.')
        if settings.command_code and (not re.fullmatch(r'[0-9]{6,12}', settings.command_code)
                                      or settings.command_code == settings.login):
            raise ValueError('command_code must be 6-12 digits and differ from login.')
        if settings.mqtt_host:
            if not settings.mqtt_user or not settings.mqtt_pass:
                raise ValueError('MQTT requires a dedicated username and password.')
            if not settings.mqtt_tls and not settings.allow_insecure_mqtt:
                raise ValueError('Plain MQTT requires explicit allow_insecure_mqtt opt-in.')
            if bool(settings.mqtt_cert) != bool(settings.mqtt_key):
                raise ValueError('MQTT client certificate and key must be configured together.')
        if settings.http_enabled:
            if len(settings.key) < 32 or not re.fullmatch(r'[A-Za-z0-9_-]+', settings.key):
                raise ValueError('HTTP key must be at least 32 URL-safe characters.')
            if settings.port < 1024:
                raise ValueError('HTTP port must be unprivileged (>=1024).')
            if settings.http_host not in ('127.0.0.1', '::1', 'localhost') and not settings.ssl_cert:
                raise ValueError('Non-loopback HTTP requires a TLS certificate.')
            if settings.ssl_key and not settings.ssl_cert:
                raise ValueError('ssl_key requires ssl_cert.')
        if not settings.http_enabled and not settings.mqtt_host:
            raise ValueError('Enable at least one transport.')
        return settings


def load_settings(path):
    try:
        with Path(path).open('rb') as source:
            content = source.read(65537)
        if len(content) > 65536:
            raise ValueError('Configuration is too large.')
        return Settings.from_dict(json.loads(content))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError('Cannot read the configuration JSON file.') from None
