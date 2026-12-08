#!/usr/bin/env python3
"""Focused fixture/CLI refusal checks; execute only an explicitly supplied owned benchmark."""
import argparse
import csv
import io
from pathlib import Path
import subprocess
import tempfile
import unittest

PARSER = argparse.ArgumentParser()
PARSER.add_argument('--bench', required=True, type=Path)
PARSER.add_argument('--headers', required=True, type=Path)
ARGS, REMAINING = PARSER.parse_known_args()


class ContextFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='mainnet-context-')
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'headers.raw'
        # 521 authentic predecessors and four scored headers, from height one.
        self.raw = ARGS.headers.read_bytes()[:525 * 80]
        self.assertEqual(len(self.raw), 525 * 80)
        self.path.write_bytes(self.raw)

    def run_bench(self, *args):
        return subprocess.run([str(ARGS.bench.resolve()), str(self.path),
                               *(args or ('1', '521', '1', '2', '0'))],
                              capture_output=True, text=True, timeout=30)

    def test_authentic_subset_compares_reference_and_batch_cold_candidate(self):
        result = self.run_bench()
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
        self.assertEqual([row['mode'] for row in rows], ['reference', 'rolling'])
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row['checked_headers'], '4')
            self.assertEqual(row['first_measured_height'], '522')
            self.assertEqual(row['batch_headers'], '2')
            self.assertEqual(row['pow_workers'], '0')
        self.assertEqual(rows[0]['target_checksum'], rows[1]['target_checksum'])
        self.assertEqual(rows[0]['first_hash'], rows[1]['first_hash'])
        self.assertEqual(rows[0]['last_hash'], rows[1]['last_hash'])

    def test_alternating_order_is_declared_and_retains_all_rounds(self):
        result = self.run_bench('1', '521', '2', '2', '0')
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
        self.assertEqual([row['mode'] for row in rows],
                         ['reference', 'rolling', 'rolling', 'reference'])

    def test_truncated_header_is_refused(self):
        self.path.write_bytes(self.raw[:-1])
        self.assertNotEqual(self.run_bench().returncode, 0)

    def test_missing_sample_after_context_is_refused(self):
        self.path.write_bytes(self.raw[:521 * 80])
        self.assertNotEqual(self.run_bench().returncode, 0)

    def test_incomplete_endpoint_mtp_context_is_refused(self):
        self.assertNotEqual(self.run_bench('1', '520').returncode, 0)

    def test_wrong_network_genesis_anchor_is_refused(self):
        self.assertNotEqual(self.run_bench('0', '521').returncode, 0)

    def test_broken_header_link_is_refused(self):
        raw = bytearray(self.raw)
        raw[-80 + 4] ^= 1
        self.path.write_bytes(raw)
        self.assertNotEqual(self.run_bench().returncode, 0)

    def test_wrong_recorded_difficulty_is_refused(self):
        raw = bytearray(self.raw)
        raw[-80 + 72] ^= 1
        self.path.write_bytes(raw)
        self.assertNotEqual(self.run_bench().returncode, 0)

    def test_wrong_recorded_median_time_is_refused(self):
        raw = bytearray(self.raw)
        raw[-80 + 68:-80 + 72] = bytes(4)
        self.path.write_bytes(raw)
        self.assertNotEqual(self.run_bench().returncode, 0)

    def test_invalid_numeric_arguments_are_refused(self):
        for args in [('1x', '521'), ('-1', '521'), ('1', '521', '0'),
                     ('1', '521', '1', '2001'), ('1', '521', '1', '2', '9')]:
            with self.subTest(args=args):
                self.assertNotEqual(self.run_bench(*args).returncode, 0)


if __name__ == '__main__':
    unittest.main(argv=[__file__, *REMAINING])
