"""Emit independent completion records; never change original CASE/END events."""
import argparse
import json
from pathlib import Path
import re

PREFIX = 'COMPLETION_AUDIT_JSON='
END = 'COMPLETION_AUDIT_END_JSON='


def main():
    parser = argparse.ArgumentParser(description=__doc__);parser.add_argument('--work', type=Path, required=True)
    work = parser.parse_args().work.resolve(strict=True)
    schedule = json.loads((work / 'fixed-schedule.json').read_text())
    if len(schedule) != 16 or len({row['name'] for row in schedule}) != 16:
        raise ValueError('Expected original fixed 16-case schedule')
    count = 0;missing = []
    for row in schedule:
        name = row['name']
        if re.fullmatch(r'pair-0[1-4]-(cli|gui)-(A|B)', name) is None:
            raise ValueError('Unsafe completion case name')
        path = work / (name + '-completion-audit.json')
        if not path.is_file() or path.is_symlink():
            missing.append(name);continue
        value = json.loads(path.read_text())
        if any(value.get(k) != row[k] for k in ('pair', 'interface', 'arm', 'name', 'schedule_index')):
            raise ValueError('Completion record schedule differs')
        payload = json.dumps(value, separators=(',', ':'), allow_nan=False)
        if len(payload.encode()) >= 16384:raise ValueError('Completion record exceeds fixed line cap')
        print(PREFIX + payload, flush=True);count += 1
    print(END + json.dumps({'schema': 1, 'expected': 16, 'exported': count, 'missing': missing,
                            'original_events_unchanged': True, 'model_computed': False}, separators=(',', ':')), flush=True)
    return int(count != 16)


if __name__ == '__main__':raise SystemExit(main())
