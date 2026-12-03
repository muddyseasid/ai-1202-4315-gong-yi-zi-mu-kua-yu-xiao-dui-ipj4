"""派单结果的响应装配。

片单中的每条短片沿用 ``revision_claim.present.public_entry`` 的行契约
（key/group/revision/label/details/reason/until/rank/sources/matched/score），
协调员在派单响应里读到的排位与单人复校查询完全一致。
"""

from ..revision_claim.present import public_entry


def sheet_rows(decided_allowed, excluded_keys):
    """把业务裁决后的合格候选渲染为带排位的片单行，并执行整批排除闸门。"""
    rows = []
    candidates = []
    rank = 0
    for decision in decided_allowed:
        key = decision.hit.row['key']
        if key in excluded_keys:
            continue
        rank += 1
        rows.append(public_entry(decision, rank))
        candidates.append(_candidate(decision, rank))
    return tuple(rows), tuple(candidates)


def _candidate(decision, rank):
    from .allocation import Candidate

    return Candidate(key=decision.hit.row['key'], revision=decision.hit.row['revision'],
                     rank=rank, score=round(decision.value, 6))


def coordinator_view(coordinator):
    if coordinator is None:
        return None
    name = getattr(coordinator, 'name', None)
    role = getattr(coordinator, 'role', None)
    if name is None and isinstance(coordinator, dict):
        return dict(coordinator)
    return {'name': name, 'role': role}


def volunteer_view(prepared, allocation):
    vol = prepared.vol
    owned = allocation.films_of.get(prepared.index, ())
    row_by_key = {row['key']: row for row in prepared.rows}
    rank_by_key = {candidate.key: candidate.rank for candidate in prepared.candidates}

    assignments = []
    for key in owned:
        row = row_by_key.get(key)
        if row is None:
            continue
        item = {'film': key, 'revision': row['revision'], 'rank': rank_by_key.get(key, row['rank']),
                'basis': allocation.basis.get((prepared.index, key)), 'row': row}
        assignments.append(item)
    # 主派单取该志愿者片单内排位最靠前的一张；capacity=1 时即唯一派单。
    assignments.sort(key=lambda item: (item['rank'], item['film']))
    primary = assignments[0] if assignments else None

    facts = vol.message.get('facts') or {}
    return {
        'id': vol.vid,
        'name': vol.name,
        'role': vol.role,
        'registration': vol.index + 1,
        'joined_at': vol.joined_at,
        'request': vol.request,
        'skills': list(vol.skills),
        'source_lang': facts.get('source_lang'),
        'target_lang': facts.get('target_lang'),
        'sheet': list(prepared.rows),
        'eligible': len(prepared.rows),
        'metrics': prepared.metrics,
        'filters': dict(prepared.filters),
        'query': prepared.query_view,
        'assigned': primary['row'] if primary else None,
        'assignment': _assignment_ref(primary) if primary else None,
        'assignments': [_assignment_ref(item) for item in assignments],
        'assignment_basis': primary['basis'] if primary else None,
        'status': 'assigned' if primary else 'waiting',
    }


def _assignment_ref(item):
    return {'volunteer': None, 'film': item['film'], 'revision': item['revision'],
            'rank': item['rank'], 'basis': item['basis']}


def conflict_views(allocation, sheets):
    """列出存在多名合格志愿者的争议片及其最终归属。"""
    vid_by_index = {index: sheet.vol.vid for index, sheet in enumerate(sheets)}
    eligible = {}
    revision = {}
    for sheet in sheets:
        for candidate in sheet.candidates:
            eligible.setdefault(candidate.key, []).append(sheet.index)
            revision[candidate.key] = candidate.revision
    conflicts = []
    for key, indexes in eligible.items():
        if allocation.film_degree.get(key, len(indexes)) < 2:
            continue
        owner_index = allocation.owner.get(key)
        conflicts.append({
            'film': key,
            'revision': revision.get(key),
            'degree': len(indexes),
            'eligible_volunteers': [vid_by_index[i] for i in sorted(indexes)],
            'owner': vid_by_index.get(owner_index) if owner_index is not None else None,
            'basis': allocation.basis.get((owner_index, key)) if owner_index is not None else None,
        })
    conflicts.sort(key=lambda item: (item['degree'], item['film']))
    return conflicts


def build_response(request, edition, view, prepared, allocation, excluded, coordinator):
    volunteers = [volunteer_view(item, allocation) for item in prepared]
    vid_by_index = {vol.index: vol.vid for vol in request.volunteers}

    assignments = []
    for vi, films in allocation.films_of.items():
        for key in films:
            candidate = next((c for c in prepared[vi].candidates if c.key == key), None)
            assignments.append({
                'volunteer': vid_by_index[vi],
                'registration': vi + 1,
                'film': key,
                'revision': candidate.revision if candidate else None,
                'rank': candidate.rank if candidate else None,
                'score': candidate.score if candidate else None,
                'basis': allocation.basis.get((vi, key)),
            })
    assignments.sort(key=lambda item: (item['registration'], item['rank'] or 0, item['film']))

    pool_films = set(allocation.film_degree)
    owned_films = set(allocation.owner)
    unassigned = [
        {'film': key, 'revision': next((c.revision for sheet in prepared for c in sheet.candidates
                                        if c.key == key), None),
         'reason': 'VOLUNTEER_CAPACITY_EXHAUSTED'}
        for key in sorted(pool_films - owned_films)
    ]
    excluded_view = [dict(value) for _, value in sorted(excluded.items())]
    waiting = [vol.vol.vid for vol in prepared if not allocation.films_of.get(vol.index)]
    conflicts = conflict_views(allocation, prepared)

    edge_count = sum(len(item.candidates) for item in prepared)
    return {
        'operation': 'dispatch',
        'status': 'dispatched',
        'batch': request.batch,
        'at': request.at,
        'policy': request.policy,
        'capacity': request.capacity,
        'edition': edition.number,
        'edition_stamp': edition.stamp,
        'signal_head': view.sequence,
        'coordinator': coordinator_view(coordinator),
        'volunteers': volunteers,
        'assignments': assignments,
        'conflicts': conflicts,
        'excluded': excluded_view,
        'unassigned_films': unassigned,
        'waiting_volunteers': waiting,
        'metrics': {
            'volunteers': len(request.volunteers),
            'candidate_edges': edge_count,
            'eligible_films': len(pool_films),
            'assigned_volunteers': len({vi for vi, films in allocation.films_of.items() if films}),
            'assigned_films': len(allocation.owner),
            'excluded_before_open': len(excluded),
            'contested_films': len(conflicts),
            'capacity_per_volunteer': request.capacity,
        },
        'versions': {'terms': edition.number, 'index': edition.number,
                     'policy': edition.number, 'dispatch': edition.number},
    }
