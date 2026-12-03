"""Synthetic regression of the trusted history handoff, not a CI integration."""
from collections import Counter
from dataclasses import replace
import json

from examples.release_passport.checked_handoff import LineagePin, guarded_review
from examples.release_passport.handoff import prepare, review
from examples.release_passport.test_handoff import fixture, receipts


def go():
    modes = Counter()
    for n in range(160):
        inv, pin, cases, keys = fixture(n)
        first,_=prepare(inv,pin,cases,review_id='first',now=50)
        lineage=LineagePin('continue',inv.environment,pin.inventory_sha256,'second',
                           tuple((r,p.sha256) for r,(_,p) in first.items()))
        declared={row:replace(case,discovery=replace(case.discovery,consumers=('finance',)),
                              prior=first[row][1]) for row,case in cases.items()}
        if n%2:
            # The latest authorized snapshot still sees finance, but the caller
            # failed to supply the open reporting obligation from prior review.
            declared={row:replace(case,prior=None) for row,case in declared.items()}
        now=receipts(inv,pin,declared,keys,'second')
        legacy=review(inv,pin,declared,now,review_id='second',now=50)
        guarded=guarded_review(inv,pin,declared,now,lineage=lineage,review_id='second',now=50)
        expected='HOLD' if n%2 else 'READY_FOR_REVIEW'
        if guarded.verdict!=expected or guarded.release_approved:
            raise AssertionError((n,guarded,expected))
        if n%2 and legacy.verdict=='READY_FOR_REVIEW':
            modes['old_missing_history_false_ready']+=1
        if guarded.verdict=='READY_FOR_REVIEW':
            modes['expected_continuations_ready']+=1
        if guarded.verdict=='HOLD':
            modes['missing_predecessor_held']+=1
    assert modes == {'expected_continuations_ready':80,'old_missing_history_false_ready':80,
                     'missing_predecessor_held':80}
    return {'cases':160,**modes,'scope':'supplied independent expected predecessor hashes; no durable connector'}


if __name__=='__main__':
    print(json.dumps(go(),sort_keys=True,indent=2))
