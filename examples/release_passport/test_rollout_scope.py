import random
import unittest
from dataclasses import replace

from examples.release_passport.rollout_scope import (
    Inventory, AuthorityPin, Run, inventory_digest, review,
)


def hx(char):
    return char * 64


def scope(i=0):
    # Two declared axes, including coexistence with an old version.
    inv = Inventory('staging-lab', f'authority-rev-{i}', hx('a'), ('region','version'),
                    (('east','old'), ('east','new'), ('west','old')), True, 10, 90)
    pin = AuthorityPin(inv.environment, inv.generation, inv.artifact, inventory_digest(inv), 80)
    return inv, pin


def runs(inv, *, result='PASS'):
    return tuple(Run(row, inv.artifact, inventory_digest(inv), result) for row in inv.reachable)


class RolloutScopeTest(unittest.TestCase):
    def test_current_exact_coverage_ready_only(self):
        inv, pin = scope()
        d = review(inv, pin, runs(inv), now=50)
        self.assertEqual(d.verdict, 'READY_FOR_REVIEW')
        self.assertFalse(d.release_approved)

    def test_stale_plausible_map_did_hide_a_reachable_case(self):
        inv, pin = scope(2)
        stale = replace(inv, generation='authority-rev-1', reachable=inv.reachable[:-1])
        self.assertEqual(review(stale, pin, runs(stale), now=50).verdict, 'HOLD')

    def test_mislabelled_current_generation_cannot_drop_case(self):
        inv, pin = scope()
        reduced = replace(inv, reachable=inv.reachable[:-1])
        result = review(reduced, pin, runs(reduced), now=50)
        self.assertIn('inventory_digest_mismatch', result.blockers)

    def test_no_partial_duplicated_or_wrong_case_evidence(self):
        inv, pin = scope()
        q = runs(inv)
        for data in (q[:-1], q+q[:1], q[:-1]+(replace(q[-1], coordinates=('south','old')),)):
            with self.subTest(data=data):
                self.assertEqual(review(inv,pin,data,now=50).verdict,'HOLD')

    def test_negative_and_uncertain_test_results(self):
        inv, pin = scope()
        for result in ('FAIL','ERROR','SKIP'):
            self.assertEqual(review(inv,pin,runs(inv,result=result),now=50).verdict,'HOLD')

    def test_expired_mismatched_environment_candidate_or_untrusted_pin(self):
        inv, pin = scope()
        for ds,p,now in ((inv,pin,80),(inv,pin,90),(inv,pin,True),(inv,pin,9),
             (inv,replace(pin,environment='other'),50),(inv,replace(pin,artifact=hx('d')),50),
             (inv,None,50),(replace(inv,complete=False),pin,50)):
            self.assertEqual(review(ds,p,runs(inv),now=now).verdict,'HOLD')

    def test_old_run_rejected_after_inventory_drift(self):
        old, _ = scope()
        inv = replace(old, reachable=old.reachable+(('west','new'),))
        pin=AuthorityPin(inv.environment,inv.generation,inv.artifact,inventory_digest(inv),80)
        self.assertEqual(review(inv,pin,runs(old),now=50).verdict,'HOLD')
        self.assertEqual(review(inv,pin,runs(inv),now=50).verdict,'READY_FOR_REVIEW')

    def test_canonical_permutations_and_coverage_mutation(self):
        rng=random.Random(307)
        for i in range(200):
            inv,pin=scope(i)
            sample=rng.sample([(f'r{a}', f'c{b}') for a in range(12) for b in range(4)],rng.randrange(2,15))
            inv=replace(inv,reachable=tuple(sample))
            pin=replace(pin,inventory_sha256=inventory_digest(inv))
            shuffled=replace(inv,reachable=tuple(reversed(sample)))
            self.assertEqual(inventory_digest(inv),inventory_digest(shuffled))
            self.assertEqual(review(shuffled,pin,runs(inv),now=50).verdict,'READY_FOR_REVIEW')
            self.assertEqual(review(replace(inv,reachable=inv.reachable[:-1]),pin,runs(inv),now=50).verdict,'HOLD')

    def test_invalid_snapshots_and_wire_types_do_not_throw(self):
        inv,pin=scope()
        for bad in (None,{},replace(inv,reachable=()),replace(inv,reachable=inv.reachable+inv.reachable[:1]),
                replace(inv,reachable=(('x',),)), replace(inv,axes=('region','region')),
                replace(inv,issued_at=False),replace(inv,reachable=((3,'x'),))):
            self.assertEqual(review(bad,pin,(),now=50).verdict,'HOLD')
        for data in (None,{},(None,),runs(inv)+(object(),)):
            self.assertEqual(review(inv,pin,data,now=50).verdict,'HOLD')


if __name__=='__main__': unittest.main()
