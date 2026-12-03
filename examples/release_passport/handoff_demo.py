"""Local scenario: turn off the legacy export without breaking partner statements.

Data is synthetic. The teams run checks locally; the reviewer sees only signed
verdicts, never their input rows. No runtime service or deployment action.
"""
from collections import Counter
from dataclasses import asdict, replace
import json

from examples.release_passport.handoff import prepare, review
from examples.release_passport.passport import issue_receipt
from examples.release_passport.rollout_scope import inventory_digest
from examples.release_passport.test_handoff import fixture, h

REFERENCE = [('settle-1', 8000, 'RUB'), ('settle-2', 7000, 'RUB'), ('settle-3', 9500, 'USD')]


def consumer_check(owner, rows):
    if owner == 'finance':
        # The finance check intentionally totals the correct provider data, not the partner's view.
        actual = Counter()
        for _, amount, currency in REFERENCE:
            actual[currency] += amount
        return actual == {'RUB':15000, 'USD':9500}
    return Counter(rows) == Counter(REFERENCE)


def go():
    inventory,pin,cases,keys=fixture()
    stages=[]
    previous=None
    prev_receipts=None
    for idx,kind in enumerate(['missing_page','new_candidate_old_receipts','new_candidate_verified']):
        review_id=f'handoff-{idx}'
        if idx:
            inventory=replace(inventory, artifact=h('fixed fixture'), generation='candidate-2')
            pin=replace(pin, artifact=inventory.artifact, generation=inventory.generation,
                        inventory_sha256=inventory_digest(inventory))
            cases={row:replace(scope,prior=previous[row][1]) for row,scope in cases.items()}
        plans, blockers=prepare(inventory,pin,cases,review_id=review_id,now=50)
        assert not blockers
        if kind=='new_candidate_old_receipts':
            batch=prev_receipts
        else:
            batch={}
            for row,(policy,plan) in plans.items():
                observed=REFERENCE[:-1] if kind=='missing_page' and row==('west',) else REFERENCE
                local_runs=[]
                for check in policy.checks:
                    matched=consumer_check(check.consumer,observed)
                    data={'format':'local-check-digest-v1','checks_passed':matched,
                          'case':row,'check':check.check_id,'owner':check.consumer}
                    # Only the hash and PASS/FAIL leave the team.
                    local_runs.append(issue_receipt(plan,check,keys[check.consumer],
                                     result='PASS' if matched else 'FAIL',
                                     result_sha256=h(json.dumps(data,sort_keys=True)),issued_at=49,expires_at=65))
                batch[row]=tuple(local_runs)
        prev_receipts=batch
        previous=plans
        d=review(inventory,pin,cases,batch,review_id=review_id,now=50)
        stages.append({'name':kind,'http_status_at_provider':200,**asdict(d)})
    assert [s['verdict'] for s in stages]==['HOLD','HOLD','READY_FOR_REVIEW']
    assert all(not s['release_approved'] for s in stages)
    return {'scope':'local synthetic example','stages':stages}


if __name__=='__main__':
    print(json.dumps(go(),sort_keys=True,indent=2))
