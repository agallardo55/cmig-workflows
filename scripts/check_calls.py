"""Resolve app caller uses against a local, fetched immutable release; execute no jobs."""
import argparse
from pathlib import Path
import re
import subprocess
import yaml


def read_yaml(text):
    data = yaml.safe_load(text)
    if True in data:
        data['on'] = data.pop(True)
    return data


def verify(library, caller):
    repo = str(Path(library).resolve())
    def git(*args):
        return subprocess.check_output(['git', '-c', f'safe.directory={repo}', '-C', repo, *args], text=True).strip()
    data = read_yaml(Path(caller).read_text())
    for job in data['jobs'].values():
        use = job.get('uses', '')
        match = re.fullmatch(r'agallardo55/cmig-workflows/(\.github/workflows/[a-z-]+\.yml)@(v[0-9][A-Za-z0-9_.-]*)', use)
        if not match:
            raise ValueError('Caller must use an explicit cmig-workflows release')
        path, ref = match.groups()
        sha = git('rev-parse', f'refs/tags/{ref}^{{commit}}')
        target = read_yaml(git('show', f'{sha}:{path}'))
        contract = target['on']['workflow_call']
        passed = set(job.get('with', {}))
        inputs = contract.get('inputs', {})
        if passed - inputs.keys():
            raise ValueError('Unknown reusable input')
        if any(v.get('required') and k not in passed and 'default' not in v for k, v in inputs.items()):
            raise ValueError('Missing required reusable input')
        print(f'{caller}: {use} resolves to {sha}:{path} (schema only; no jobs executed)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', required=True)
    parser.add_argument('callers', nargs='+')
    args = parser.parse_args()
    for caller in args.callers:
        verify(args.library, caller)
