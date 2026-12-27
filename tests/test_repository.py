from pathlib import Path
import re

import pytest
import yaml
from pima_config import Settings, load_settings
from scripts.render_changelog import render

ROOT = Path(__file__).resolve().parents[1]


def test_release_text_is_only_data():
    text = '$(touch SHOULD_NOT_EXIST) `id` "quotes"\nsecond line'
    result = render({'release': {'tag_name': 'test', 'body': text}}, 'old history')
    assert text in result
    assert result.endswith('old history')
    assert not Path('SHOULD_NOT_EXIST').exists()


def test_workflows_pin_actions_and_do_not_interpolate_release_fields():
    for path in (ROOT / '.github/workflows').glob('*.yaml'):
        text = path.read_text(encoding='utf-8')
        yaml.load(text, Loader=yaml.BaseLoader)
        for action in re.findall(r'uses:\s+([^\s]+)', text):
            if not action.startswith('./'):
                assert re.search(r'@[a-f0-9]{40}$', action), action
        assert '${{ github.event.release.body }}' not in text
    changelog = (ROOT / '.github/workflows/update-changelog.yaml').read_text()
    assert 'contents: write' not in changelog
    assert 'git push' not in changelog


def test_addon_has_safe_defaults_and_no_config_write_mount():
    config = yaml.safe_load((ROOT / 'config.yaml').read_text())
    assert config['ports']['7777/tcp'] is None
    assert config['options']['http_enabled'] is False
    assert config['options']['allow_remote_disarm'] is False
    assert config['options']['mqtt_tls'] is True
    assert 'config:rw' not in config.get('map', [])
    for name in ('login', 'mqtt_pass', 'command_code', 'key'):
        assert config['schema'][name].startswith('password')


def test_session_keepalive_option():
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    name = 'session_keepalive_interval'
    options = dict(login='0123', mqtt_user='test', mqtt_pass='fake')
    assert Settings.from_dict(options).session_keepalive_interval == config['options'][name] == 0
    assert config['schema'][name] == 'int(0,3600)?'
    for value in (0, 60, 480, 3600):
        assert Settings.from_dict({**options, name: value}).session_keepalive_interval == value
    for invalid in (-1, 1, 59, 3601, True, 480.0, '480'):
        with pytest.raises(ValueError):
            Settings.from_dict({**options, name: invalid})


def test_adaptive_serial_renewal_is_opt_in():
    name = 'adaptive_serial_renewal'
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    labels = yaml.safe_load((ROOT / 'translations/es.yaml').read_text(encoding='utf-8'))
    options = dict(login='0123', mqtt_user='test', mqtt_pass='fake')
    assert labels['configuration'][name]['description']
    assert config['schema'][name] == 'bool?'
    assert config['options'][name] is False
    assert Settings.from_dict(options).adaptive_serial_renewal is False
    assert Settings.from_dict({**options, name: True}).adaptive_serial_renewal is True
    for invalid in (1, 0, 'true', 'false'):
        with pytest.raises(ValueError):
            Settings.from_dict({**options, name: invalid})


def test_renewal_pattern_extra_is_opt_in_and_bounded():
    name = 'renewal_pattern_extra_ms'
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    labels = yaml.safe_load((ROOT / 'translations/es.yaml').read_text(encoding='utf-8'))
    options = dict(login='0123', mqtt_user='test', mqtt_pass='fake')
    assert labels['configuration'][name]['description']
    assert config['schema'][name] == 'int(0,200)?'
    assert Settings.from_dict(options).renewal_pattern_extra_ms == config['options'][name] == 0
    for value in (0, 1, 100, 200):
        assert Settings.from_dict({**options, name: value}).renewal_pattern_extra_ms == value
    for invalid in (-1, 201, True, 100.0, '100'):
        with pytest.raises(ValueError):
            Settings.from_dict({**options, name: invalid})


def test_output_options_are_independent_and_preserve_legacy_defaults():
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    options = dict(login='0123', mqtt_user='test', mqtt_pass='fake')
    legacy = Settings.from_dict(options)
    assert legacy.cleanup_legacy_panel is False
    assert config['options']['cleanup_legacy_panel'] is False
    assert config['schema']['cleanup_legacy_panel'] == 'bool?'
    with pytest.raises(ValueError):
        Settings.from_dict({**options, 'cleanup_legacy_panel': 'true'})
    for name in ('poll_outputs', 'trigger_from_outputs'):
        assert getattr(legacy, name) is True
        assert config['options'][name] is True
        assert config['schema'][name] == 'bool?'
        with pytest.raises(ValueError):
            Settings.from_dict({**options, name: 'false'})
    guide = (ROOT / 'docs/UPGRADE-2026.12.md').read_text(encoding='utf-8')
    example = guide.split('## External alerts', 1)[1].split('```yaml', 1)[1].split('```', 1)[0]
    external = Settings.from_dict({**options, **yaml.safe_load(example)})
    assert external.poll_outputs and not external.trigger_from_outputs
    assert not Settings.from_dict({**options, 'poll_outputs': False}).poll_outputs


def test_versions_and_optional_panel_switches():
    import pima_server
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    assert pima_server.VERSION == config['version']
    assert f"version='{pima_server.VERSION}'" in (ROOT / 'setup.py').read_text(encoding='utf-8')
    assert f"ARG BUILD_VERSION={pima_server.VERSION}" in (ROOT / 'Dockerfile').read_text()
    options = dict(login='0123', mqtt_user='test', mqtt_pass='fake')
    enabled = ('show_arm_home', 'show_arm_night', 'show_arm_away')
    disabled = ('show_arm_vacation', 'show_arm_custom_bypass', 'show_trigger')
    labels = yaml.safe_load((ROOT / 'translations/es.yaml').read_text(encoding='utf-8'))
    for name in enabled + disabled:
        default = name in enabled
        assert config['schema'][name] == 'bool?'
        assert config['options'][name] is default
        assert getattr(Settings.from_dict(options), name) is default
        assert getattr(Settings.from_dict({**options, name: not default}), name) is not default
        assert labels['configuration'][name]['description']
        with pytest.raises(ValueError):
            Settings.from_dict({**options, name: 'false'})


def test_plain_mqtt_upgrade_example():
    guide = (ROOT / 'docs/UPGRADE-2026.12.md').read_text(encoding='utf-8')
    example = guide.split('## Example for 2026.09.02', 1)[1].split('```yaml', 1)[1].split('```', 1)[0]
    options = yaml.safe_load(example)
    config = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    assert options.keys() <= config['schema'].keys()
    assert options['login'] == '<installer-code>'
    options.update(login='0123', serialport='/dev/simulated', mqtt_user='test', mqtt_pass='fake')
    settings = Settings.from_dict({**config['options'], **options})
    assert settings.login == '0123'
    assert settings.mqtt_port == 1883
    assert settings.allow_insecure_mqtt and not settings.mqtt_tls
    assert not settings.http_enabled and not settings.allow_remote_disarm


def test_docker_does_not_copy_entire_workspace():
    docker = (ROOT / 'Dockerfile').read_text()
    assert 'COPY . ' not in docker
    assert 'jq' not in docker
    assert 'setup.py install' not in docker
    assert 'git' not in docker
    assert '--require-hashes' in docker
    assert all('@sha256:' in line for line in docker.splitlines() if line.startswith('FROM'))


def test_launcher_has_no_secret_argument_expansion():
    shell = (ROOT / 'run.sh').read_text()
    assert 'exec python' in shell
    assert '--options-file' in shell
    assert '$ARGS' not in shell
    assert '--login' not in shell


def test_runtime_dependencies_are_pinned_with_hashes():
    requirements = (ROOT / 'requirements.txt').read_text()
    for block in requirements.split('\n'):
        if block and not block.startswith(' '):
            assert '==' in block
    assert requirements.count('--hash=sha256:') >= 3


def test_invalid_config_error_contains_no_data(tmp_path):
    path = tmp_path / 'private.json'
    path.write_text('{"secret":"synthetic-value"', encoding='utf-8')
    with pytest.raises(ValueError) as exc:
        load_settings(path)
    assert 'synthetic-value' not in str(exc.value)
    assert str(path) not in str(exc.value)
