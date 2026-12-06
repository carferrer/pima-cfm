"""Render release data as text. Never interpolate release fields into shell code."""
import argparse
import json
from pathlib import Path


def render(event, previous):
    release = event.get('release') or {}
    tag = release.get('tag_name') or 'unreleased'
    body = release.get('body') or ''
    if not isinstance(tag, str) or not isinstance(body, str):
        raise ValueError('Invalid release fields')
    return f'# Version {tag}\n\n{body}\n\n{previous}'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--event', required=True)
    parser.add_argument('--changelog', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    event = json.loads(Path(args.event).read_text(encoding='utf-8'))
    previous = Path(args.changelog).read_text(encoding='utf-8')
    Path(args.output).write_text(render(event, previous), encoding='utf-8')


if __name__ == '__main__':
    main()
