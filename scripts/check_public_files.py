"""Small leak guard for tracked sources; reports locations, never matched secrets.

This supplements manual diff review, not a complete historical secret scanner.
"""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    'private key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'GitHub token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b'),
    'AWS access key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
    'private IPv4 address': re.compile(r'\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b'),
    'local user path': re.compile(r'(?i)(?:[A-Z]:[\\/]+Users[\\/]+|/(?:home|Users)/)[^\s\"\']+'),
}
FORBIDDEN_SUFFIXES = {'.pem', '.key', '.p12', '.pfx', '.log'}


def inspect_files(paths):
    problems = []
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        if path.name.startswith('.env') or path.name.startswith('options.') or path.suffix in FORBIDDEN_SUFFIXES:
            problems.append(f'{relative}: forbidden sensitive-file name')
        try:
            content = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        for line, text in enumerate(content.splitlines(), 1):
            for label, pattern in PATTERNS.items():
                if pattern.search(text):
                    problems.append(f'{relative}:{line}: possible {label}')
    return problems


def main():
    try:
        result = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        paths = [ROOT / name for name in result.stdout.decode().split('\0') if name]
    except (OSError, subprocess.CalledProcessError):
        paths = [p for p in ROOT.rglob('*') if p.is_file()
                 and not any(part in ('.git', '.pytest_cache', '.ruff_cache', '__pycache__')
                             or part.startswith('.venv') for part in p.relative_to(ROOT).parts)]
    problems = inspect_files(paths)
    for problem in problems:
        print(problem)
    print(f'Checked {len(paths)} files; {len(problems)} potential leaks.')
    return bool(problems)


if __name__ == '__main__':
    sys.exit(main())
