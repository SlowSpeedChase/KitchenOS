#!/usr/bin/env python3
"""Run the unit suite and the browser suite on HEAD; record a pass for that SHA.

`scripts/deploy_api.py stage` refuses a commit with no such record. Suite output
goes to the terminal; the record holds only the SHA, the result and the time.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

try:
    from scripts.deploy_api import DEFAULT_SHIP_CHECKS, record_path
except ImportError:  # run as `python scripts/ship_check.py`
    from deploy_api import DEFAULT_SHIP_CHECKS, record_path


class ShipCheckFailed(RuntimeError):
    pass


def run(args):
    """Like deploy_api.run, but the suites print as they go."""
    args = [str(a) for a in args]
    if args[0] == 'git':
        return subprocess.run(args, capture_output=True, text=True)
    env = {k: v for k, v in os.environ.items() if k != 'PYTEST_ADDOPTS'}
    return subprocess.run(args, env=env)


def ship_check(source, directory, python, runner=run):
    def git(*rest):
        result = runner(['git', '-C', str(source), *rest])
        if result.returncode:
            raise ShipCheckFailed('git failed in ' + str(source))
        return result.stdout

    sha = git('rev-parse', 'HEAD').strip()
    if git('status', '--porcelain').strip():
        raise ShipCheckFailed('uncommitted changes: the record would not describe this commit')
    record = record_path(directory, sha)
    record.unlink(missing_ok=True)
    suites = (('unit', [str(python), '-m', 'pytest', '-q']),
              ('browser', [str(python), '-m', 'pytest', 'tests/e2e', '-m', 'e2e', '-q']))
    for name, command in suites:
        if runner(command).returncode:
            raise ShipCheckFailed(name + ' suite failed')
    # The suites take minutes; the record must still describe the commit it names.
    if git('rev-parse', 'HEAD').strip() != sha:
        raise ShipCheckFailed('HEAD moved while the suites ran: no record written for ' + sha)
    if git('status', '--porcelain').strip():
        raise ShipCheckFailed('the tree changed while the suites ran: no record written for ' + sha)
    Path(directory).mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({'sha': sha, 'result': 'passed',
                                  'passed_at': time.strftime('%Y-%m-%dT%H:%M:%S')}))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--dir', type=Path, default=DEFAULT_SHIP_CHECKS)
    args = parser.parse_args()
    os.chdir(args.source)
    try:
        record = ship_check(args.source, args.dir, Path(sys.executable))
    except ShipCheckFailed as failure:
        print('FAIL: ship check: ' + str(failure))
        return 1
    print('PASS: ship check recorded at ' + str(record))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
