import json
import time
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dataclasses import asdict, replace

from examples.release_passport.rollout_scope import inventory_digest
from examples.release_passport.test_rollout_scope import scope, runs


class RolloutReviewCliTest(unittest.TestCase):
    def invoke(self, *, draft=None, empty_evidence=False, same_pin=False, clock=False, expired=False):
        with TemporaryDirectory() as td:
            root = Path(td)
            inv, pin = scope()
            if clock:
                now = int(time.time())
                inv = replace(inv, issued_at=now-90, expires_at=now+90)
                pin = replace(pin, inventory_sha256=inventory_digest(inv), expires_at=now-1 if expired else now+90)
            ip, ap, ep = (root / name for name in ('inventory.json','authority.json','runs.json'))
            ip.write_text(json.dumps(asdict(inv)) if draft is None else draft, encoding='utf-8')
            ap.write_text(json.dumps(asdict(pin)), encoding='utf-8')
            ep.write_text(json.dumps([] if empty_evidence else [asdict(r) for r in runs(inv)]), encoding='utf-8')
            return subprocess.run(
                [sys.executable,'-m','examples.release_passport.rollout_review',
                 '--inventory',str(ip),'--authority',str(ip if same_pin else ap),
                 '--runs',str(ep),*(() if clock else ('--now','50'))], capture_output=True,check=False,text=True)

    def test_cli_current_evidence(self):
        got=self.invoke()
        self.assertEqual(got.returncode,0,got.stderr)
        payload=json.loads(got.stdout)
        self.assertEqual(payload['verdict'],'READY_FOR_REVIEW')
        self.assertFalse(payload['release_approved'])
        self.assertEqual(payload['mode'], 'OFFLINE_REPLAY')
        self.assertFalse(payload['ci_evidence_authenticated'])

    def test_cli_hold_for_missing_duplicate_or_collocated_pin(self):
        trials=(self.invoke(empty_evidence=True),self.invoke(draft='{"x":1,"x":2}'),self.invoke(same_pin=True))
        for got in trials:
            with self.subTest(got=got):
                self.assertEqual(got.returncode,2)
                self.assertEqual(json.loads(got.stdout)['verdict'],'HOLD')

    def test_default_clock_is_not_a_replay_and_respects_expiry(self):
        ready=self.invoke(clock=True)
        expired=self.invoke(clock=True,expired=True)
        self.assertEqual(ready.returncode,0,ready.stderr)
        self.assertEqual(json.loads(ready.stdout)['mode'],'OFFLINE_REVIEW')
        self.assertEqual(expired.returncode,2)
        self.assertIn('inventory_or_authority_not_current',json.loads(expired.stdout)['blockers'])

    def test_oversize_input_holds(self):
        got=self.invoke(draft=' '*((2*1024*1024)+1))
        self.assertEqual(got.returncode,2)
        self.assertEqual(json.loads(got.stdout)['verdict'],'HOLD')
