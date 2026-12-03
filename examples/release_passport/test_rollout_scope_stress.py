"""Additional seeded business-state replays against a fixed outcome oracle."""
from collections import Counter
from dataclasses import replace
import hashlib
import json
import random
import unittest

from examples.release_passport.rollout_scope import AuthorityPin, Inventory, Run, inventory_digest, review


def h(value):
    return hashlib.sha256(value.encode()).hexdigest()


KINDS = (
    'clean', 'stale_generation', 'same_generation_smaller', 'missing_test',
    'duplicate_test', 'failed_business_test', 'other_artifact_test', 'expired_pin',
    'incomplete_inventory', 'different_revision_test',
    'reordered', 'false_complete_different_origin',
)


def stress():
    rng = random.Random(613930)
    seen = Counter()
    actual = [(f'region-{a}', f'kind-{b}', f'cohort-{c}') for a in range(8) for b in range(6) for c in range(4)]
    for index in range(1_200):
        event=KINDS[index%len(KINDS)]
        expected_rows=tuple(rng.sample(actual,rng.randrange(6,37)))
        artifact=h('artifact/'+str(index)); epoch=f'gen-{index:04}'
        authoritative=Inventory('test-env',epoch,artifact,('region','kind','cohort'),expected_rows,True,10,500)
        true_hash=inventory_digest(authoritative)
        pin=AuthorityPin('test-env',epoch,artifact,true_hash,240)
        evidence=tuple(Run(row,artifact,true_hash,'PASS') for row in expected_rows)
        received=authoritative
        if event=='stale_generation':
            received=replace(received,generation=epoch+'-earlier',reachable=expected_rows[:-1])
        elif event=='same_generation_smaller':
            received=replace(received,reachable=expected_rows[:-1])
        elif event=='missing_test':
            evidence=evidence[:-1]
        elif event=='duplicate_test':
            evidence=evidence+evidence[:1]
        elif event=='failed_business_test':
            evidence=evidence[:-1]+(replace(evidence[-1],outcome='FAIL'),)
        elif event=='other_artifact_test':
            evidence=evidence[:-1]+(replace(evidence[-1],artifact=h('unrelated')),)
        elif event=='expired_pin':
            pin=replace(pin,expires_at=50)
        elif event=='incomplete_inventory':
            received=replace(received,complete=False)
        elif event=='different_revision_test':
            evidence=evidence[:-1]+(replace(evidence[-1],inventory_sha256=h('stale revision')),)
        elif event=='reordered':
            received=replace(received,reachable=tuple(reversed(expected_rows)))
            evidence=tuple(reversed(evidence))
        elif event=='false_complete_different_origin':
            stale=replace(received,reachable=expected_rows[:-1])
            evidence=tuple(Run(row,artifact,inventory_digest(stale),'PASS') for row in stale.reachable)
            received=stale
        result=review(received,pin,evidence,now=50)
        expected='READY_FOR_REVIEW' if event in {'clean','reordered'} else 'HOLD'
        if result.verdict!=expected or result.release_approved:
            raise AssertionError((index,event,result,expected))
        seen[(event,expected)]+=1
    return {f'{event}:{decision}':count for (event,decision),count in sorted(seen.items())}


class RolloutStressTest(unittest.TestCase):
    def test_seeded_business_replays(self):
        counts=stress()
        self.assertEqual(sum(counts.values()),1_200)
        self.assertEqual(sum(n for k,n in counts.items() if k.endswith('HOLD')),1_000)


if __name__=='__main__':
    print(json.dumps(stress(),sort_keys=True))
