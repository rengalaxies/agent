from dataclasses import replace
from hashlib import sha256
from random import Random
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from examples.release_passport.handoff import CaseScope, prepare, review
from examples.release_passport.passport import Discovery, Policy, TrustedCheck, issue_receipt
from examples.release_passport.rollout_scope import AuthorityPin, Inventory, inventory_digest


def h(t):
    return sha256(t.encode()).hexdigest()


def fixture(n=0):
    env = 'test/handoff'
    artifact = h(f'candidate {n}')
    provider_sha = h(f'provider {n}')[:40]
    inventory = Inventory(env, f'g{n}', artifact, ('cohort',), (('east',), ('west',)), True, 10, 90)
    pin = AuthorityPin(env, inventory.generation, artifact, inventory_digest(inventory), 80)
    key_a, key_b = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    checks = tuple(TrustedCheck(i, 'business-operation', h('schema:'+i), 'ci:'+i,
                   k.public_key().public_bytes_raw().hex())
                   for i,k in [('finance',key_a),('reporting',key_b)])
    # The trusted policy and pins can be identical for both cohorts. The signed
    # handoff must still not accept a receipt from one cohort in the other.
    policy=Policy('approved',env,'exports','GET /v1/export',checks,('finance',))
    discovery=Discovery(env,'exports','GET /v1/export',('reporting',),True,True,provider_sha,h('existing code'))
    configs={row:CaseScope(policy,discovery,provider_sha,
                           (('finance',h('old finance')[:40]),('reporting',h('reporting')[:40])))
             for row in inventory.reachable}
    return inventory,pin,configs,{'finance':key_a,'reporting':key_b}


def receipts(inventory,pin,configs,keys,trial='review-1'):
    plans,blockers=prepare(inventory,pin,configs,review_id=trial,now=50)
    if blockers:
        raise AssertionError(blockers)
    return {row:tuple(issue_receipt(plan,c,keys[c.consumer],result='PASS',
                 result_sha256=h('Synthetic test result'),issued_at=49,expires_at=65)
                 for c in policy.checks if c.consumer in plan.required_consumers)
            for row,(policy,plan) in plans.items()}


def attempt(inventory,pin,configs,signed, trial='review-1'):
    return review(inventory,pin,configs,signed,review_id=trial,now=50)


class HandoffTest(unittest.TestCase):
    def test_current_signed_independent_checks(self):
        i,p,c,k=fixture()
        r=attempt(i,p,c,receipts(i,p,c,k))
        self.assertEqual(r.verdict,'READY_FOR_REVIEW')
        self.assertFalse(r.release_approved)

    def test_no_scope_no_result(self):
        i,p,c,k=fixture()
        for draft in (replace(i,reachable=i.reachable[:-1]),replace(i,complete=False)):
            self.assertEqual(attempt(draft,p,c,receipts(i,p,c,k)).verdict,'HOLD')
        self.assertEqual(attempt(i,p,{('east',):c[('east',)]},{}).verdict,'HOLD')

    def test_never_use_raw_pass_or_another_cohort(self):
        i,p,c,k=fixture()
        e=receipts(i,p,c,k)
        for value in ('PASS', e[('west',)]):
            wrong=e|{('east',):value}
            self.assertEqual(attempt(i,p,c,wrong).verdict,'HOLD')

    def test_old_receipt_not_reused_when_scope_changes(self):
        i,p,c,k=fixture()
        e=receipts(i,p,c,k)
        draft=replace(i,generation='v2')
        new_pin=replace(p,generation='v2',inventory_sha256=inventory_digest(draft))
        self.assertEqual(attempt(draft,new_pin,c,e).verdict,'HOLD')
        self.assertEqual(attempt(draft,new_pin,c,receipts(draft,new_pin,c,k)).verdict,'READY_FOR_REVIEW')

    def test_missing_evidence_does_not_discard_known_case(self):
        i,p,c,k=fixture()
        e=receipts(i,p,c,k)
        r=attempt(i,p,c,{('east',):e[('east',)]})
        self.assertEqual(r.verdict,'HOLD')
        self.assertEqual(r.reviewable,(('east',),))

    def test_duplicate_same_event_is_idempotent_but_missing_checks_hold(self):
        i,p,c,k=fixture()
        e=receipts(i,p,c,k)
        repeated=e|{('east',):e[('east',)] + e[('east',)]}
        self.assertEqual(attempt(i,p,c,repeated).verdict,'READY_FOR_REVIEW')
        self.assertEqual(attempt(i,p,c,e|{('east',):e[('east',)][:1]}).verdict,'HOLD')

    def test_retains_obligation_when_discovery_becomes_empty(self):
        i,p,c,k=fixture()
        old,_=prepare(i,p,c,review_id='review-1',now=50)
        c2={row:replace(entry,discovery=replace(entry.discovery,consumers=()),
                        prior=old[row][1]) for row,entry in c.items()}
        ready=receipts(i,p,c2,k,'review-2')
        self.assertEqual(attempt(i,p,c2,ready,'review-2').verdict,'READY_FOR_REVIEW')
        shortened={row: rr[:1] for row,rr in ready.items()}
        self.assertEqual(attempt(i,p,c2,shortened,'review-2').verdict,'HOLD')

    def test_authoritative_case_inputs_are_versioned_and_consumer_pins_unique(self):
        i,p,c,k=fixture()
        good=receipts(i,p,c,k)
        bad=c|{('east',):replace(c[('east',)],provider_source='1'*40)}
        self.assertEqual(attempt(i,p,bad,good).verdict,'HOLD')
        bad=c|{('east',):replace(c[('east',)],consumer_sources=c[('east',)].consumer_sources*2)}
        self.assertEqual(attempt(i,p,bad,good).verdict,'HOLD')

    def test_malformed_receipt_is_a_hold_not_a_crash(self):
        i,p,c,k=fixture()
        e=receipts(i,p,c,k)
        malformed=replace(e[('east',)][0],payload={**e[('east',)][0].payload,'result':object()})
        self.assertEqual(attempt(i,p,c,e|{('east',):(malformed,)}).verdict,'HOLD')


if __name__=='__main__': unittest.main()
