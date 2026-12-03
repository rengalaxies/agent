from dataclasses import replace
import unittest

from examples.release_passport.checked_handoff import LineagePin, guarded_review
from examples.release_passport.handoff import prepare
from examples.release_passport.test_handoff import fixture, receipts


class CheckedHandoffTest(unittest.TestCase):
    def test_independent_explicit_first(self):
        inv,pin,c,k=fixture()
        e=receipts(inv,pin,c,k)
        l=LineagePin('first',inv.environment,pin.inventory_sha256,'review-1',())
        self.assertEqual(guarded_review(inv,pin,c,e,lineage=l,review_id='review-1',now=50).verdict,'READY_FOR_REVIEW')
        self.assertEqual(guarded_review(inv,pin,c,e,lineage=None,review_id='review-1',now=50).verdict,'HOLD')
        self.assertEqual(guarded_review(inv,pin,c,e,lineage=l,review_id='unregistered',now=50).verdict,'HOLD')

    def test_omitted_predecessor_cannot_drop_obligation(self):
        inv,pin,c,k=fixture()
        prev,_=prepare(inv,pin,c,review_id='review-1',now=50)
        l=LineagePin('continue',inv.environment,pin.inventory_sha256,'review-2',
                     tuple((r,p.sha256) for r,(_,p) in prev.items()))
        c2={r:replace(s,discovery=replace(s.discovery,consumers=()),prior=prev[r][1]) for r,s in c.items()}
        e=receipts(inv,pin,c2,k,'review-2')
        self.assertEqual(guarded_review(inv,pin,c2,e,lineage=l,review_id='review-2',now=50).verdict,'READY_FOR_REVIEW')
        attempted=c2|{('east',):replace(c2[('east',)],prior=None)}
        self.assertEqual(guarded_review(inv,pin,attempted,e,lineage=l,review_id='review-2',now=50).verdict,'HOLD')
        other=c2|{('east',):replace(c2[('east',)],prior=prev[('west',)][1])}
        self.assertEqual(guarded_review(inv,pin,other,e,lineage=l,review_id='review-2',now=50).verdict,'HOLD')

    def test_removed_or_unbound_cohort_needs_owner(self):
        inv,pin,c,k=fixture()
        prev,_=prepare(inv,pin,c,review_id='review-1',now=50)
        c2={r:replace(s,prior=prev[r][1]) for r,s in c.items()}
        e=receipts(inv,pin,c2,k,'review-2')
        l=LineagePin('continue',inv.environment,pin.inventory_sha256,'review-2',
                     tuple((r,p.sha256) for r,(_,p) in prev.items()))
        for bad in (replace(l,predecessors=l.predecessors[:-1]),replace(l,inventory_sha256='5'*64),
                    replace(l,predecessors=l.predecessors+l.predecessors[:1])):
            self.assertEqual(guarded_review(inv,pin,c2,e,lineage=bad,review_id='review-2',now=50).verdict,'HOLD')
