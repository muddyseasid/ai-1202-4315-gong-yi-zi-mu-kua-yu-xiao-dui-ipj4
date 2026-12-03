import json
import os
from pathlib import Path
import subprocess
import sys
from itertools import count

from captionvol.dispatch.allocation import Candidate, allocate_sheets, match_edges
from captionvol.primitives import Problem
from captionvol.http_api import dispatch as http_dispatch
from tests import Workspace


FEED_SEQ = count(1)


def make_film(key, *, chain=('en', 'zh', 'yue'), reviewers=('transcript', 'rare-dialect'),
              bounds=(6, 31, 38, 60), credits=1, at=1796176800,
              opens=None, closes=None, revision=1, label=None,
              tags=('字幕', '复校'), audience=('reader', 'reviewer'), group='north'):
    source_lang, previous_lang, target_lang = chain
    return {
        'key': key, 'revision': revision, 'label': label or f'{key} 复校片',
        'body': f'{key} 公益短片字幕复校，包含语言链与时间轴校对。',
        'market': 'caption', 'group': group,
        'opens': at - 7200 if opens is None else opens,
        'closes': at + 86400 if closes is None else closes,
        'audience': list(audience), 'tags': list(tags),
        'fields': {
            'credits': credits, 'cue_bounds': list(bounds),
            'previous_lang': previous_lang, 'reviewers': list(reviewers),
            'source_lang': source_lang, 'target_lang': target_lang,
        },
    }


def make_volunteer(vid, *, skills, at=1796176800, query='复校', source='en', target='yue',
                   min_seconds=20, require_credit=True, joined_at=None, role='reviewer',
                   request=None, limit=10):
    return {
        'id': vid, 'request': request or f'q-{vid}', 'role': role, 'query': query, 'limit': limit,
        'joined_at': at - 1000 if joined_at is None else joined_at,
        'facts': {'source_lang': source, 'target_lang': target, 'available': list(skills),
                  'min_seconds': min_seconds, 'require_credit': require_credit},
    }


class TestDispatchAllocation(Workspace):
    def publish_films(self, rows, *, batch=None, aliases=None, expected=None):
        batch = batch or f'dispatch-feed-{next(FEED_SEQ)}'
        self.desk.stage({'batch': batch, 'rows': rows})
        if expected is None:
            expected = self.desk.inspect()['edition']
        return self.desk.release({
            'batch': batch, 'expected': expected, 'at': self.at,
            'aliases': self.case['aliases'] if aliases is None else aliases,
        })

    def dispatch(self, volunteers, *, at=None, batch='test-dispatch', capacity=1,
                policy='balanced', extra=None):
        packet = {'batch': batch, 'at': self.at if at is None else at,
                  'policy': policy, 'capacity': capacity, 'volunteers': volunteers}
        if extra:
            packet.update(extra)
        return self.desk.dispatch(packet, self.operator)

    def owners(self, result):
        return {item['film']: item['volunteer'] for item in result['assignments']}

    def test_headline_rare_film_goes_to_its_only_capable_volunteer(self):
        # 早报名、技能全面的 general 若按报名顺序先选，会拿走 late-specialist
        # 唯一能做的小语种急片；全局稀缺匹配必须把急片留给窄技能志愿者。
        rare = make_film('rare-urgent', label='小语种急片 英粤复校',
                         reviewers=['transcript', 'rare-dialect'], bounds=[0, 60, 61, 120],
                         closes=self.at + 3600)
        common = make_film('common-track', label='常规英粤时间轴',
                          reviewers=['transcript', 'timing'], bounds=[2, 88])
        self.publish_films([rare, common])

        early = make_volunteer('early-general', skills=['transcript', 'timing', 'rare-dialect'],
                               joined_at=self.at - 100000)
        late = make_volunteer('late-specialist', skills=['transcript', 'rare-dialect'],
                              joined_at=self.at - 1000)
        result = self.dispatch([early, late], batch='headline')

        self.assertEqual(result['edition'], 1)
        self.assertEqual(result['versions'], {'terms': 1, 'index': 1, 'policy': 1, 'dispatch': 1})
        self.assertEqual(self.owners(result),
                         {'rare-urgent': 'late-specialist', 'common-track': 'early-general'})
        by_id = {v['id']: v for v in result['volunteers']}
        self.assertEqual([row['key'] for row in by_id['early-general']['sheet']],
                         ['rare-urgent', 'common-track'])
        self.assertEqual([row['key'] for row in by_id['late-specialist']['sheet']],
                         ['rare-urgent'])
        self.assertEqual(by_id['late-specialist']['assignment_basis'], 'VOLUNTEER_ONLY_OPTION')
        self.assertEqual(by_id['early-general']['assignment_basis'], 'ONLY_ELIGIBLE_VOLUNTEER')
        conflict = result['conflicts'][0]
        self.assertEqual(conflict['film'], 'rare-urgent')
        self.assertEqual(conflict['eligible_volunteers'], ['early-general', 'late-specialist'])
        self.assertEqual(conflict['owner'], 'late-specialist')
        self.assertEqual(result['metrics']['candidate_edges'], 3)
        self.assertEqual(result['metrics']['assigned_volunteers'], 2)
        self.assertEqual(result['metrics']['assigned_films'], 2)
        self.assertEqual(result['metrics']['contested_films'], 1)
        self.assertEqual(result['waiting_volunteers'], [])

    def test_registration_order_breaks_identical_claims_and_early_wins_only_film(self):
        self.publish_films([make_film('solo-film', reviewers=['transcript'])])
        first = make_volunteer('v-first', skills=['transcript'], joined_at=self.at - 9000)
        second = make_volunteer('v-second', skills=['transcript'], joined_at=self.at - 1000)
        result = self.dispatch([first, second], batch='tie-registration')
        self.assertEqual(self.owners(result), {'solo-film': 'v-first'})
        self.assertEqual(result['waiting_volunteers'], ['v-second'])
        by_id = {v['id']: v for v in result['volunteers']}
        self.assertEqual(by_id['v-first']['status'], 'assigned')
        self.assertIsNotNone(by_id['v-first']['assigned'])
        self.assertEqual(by_id['v-second']['status'], 'waiting')
        self.assertIsNone(by_id['v-second']['assigned'])
        # 未派单的志愿者仍拿到自己的可认领片单。
        self.assertEqual([r['key'] for r in by_id['v-second']['sheet']], ['solo-film'])

    def test_same_film_is_dispatched_to_at_most_one_volunteer(self):
        self.publish_films([make_film('film-a', reviewers=['transcript']),
                            make_film('film-b', label='另一部复校片', reviewers=['transcript'])])
        volunteers = [make_volunteer(f'vol-{i}', skills=['transcript'], joined_at=self.at - i)
                      for i in range(3)]
        result = self.dispatch(volunteers, batch='exclusive')
        films = [item['film'] for item in result['assignments']]
        people = [item['volunteer'] for item in result['assignments']]
        self.assertEqual(sorted(films), ['film-a', 'film-b'])
        self.assertEqual(len(films), len(set(films)))
        self.assertEqual(len(people), len(set(people)))
        self.assertEqual(result['waiting_volunteers'], ['vol-2'])
        self.assertEqual(result['metrics']['assigned_volunteers'], 2)

    def test_preopen_claimed_film_is_excluded_from_whole_batch(self):
        claimed = make_film('claim-film', label='开批前已认领片')
        free = make_film('free-film', label='空闲复校片')
        self.publish_films([claimed, free])
        self.desk.update({
            'event': 'claim-before-open', 'target': 'claim-film', 'revision': 1,
            'kind': 'reservation', 'at': self.at,
            'data': {'request': 'batch-claim-ticket', 'opens': self.at, 'closes': self.at + 3600,
                     'skills': ['transcript', 'rare-dialect'], 'path': ['en', 'yue'], 'units': 1},
        })
        early = make_volunteer('early-general', skills=['transcript', 'rare-dialect'])
        late = make_volunteer('late-specialist', skills=['transcript', 'rare-dialect'])
        result = self.dispatch([early, late], at=self.at, batch='claimed-exclusion')

        self.assertEqual(len(result['excluded']), 1)
        exclusion = result['excluded'][0]
        self.assertEqual(exclusion['key'], 'claim-film')
        self.assertEqual(exclusion['reason'], 'ALREADY_CLAIMED_BEFORE_OPEN')
        self.assertEqual(exclusion['claim_request'], 'batch-claim-ticket')
        for view in result['volunteers']:
            self.assertNotIn('claim-film', [row['key'] for row in view['sheet']])
            self.assertIn('CUE_REVIEW_ALREADY_CLAIMED', view['filters'])
        self.assertEqual(self.owners(result), {'free-film': 'early-general'})
        self.assertEqual(result['metrics']['excluded_before_open'], 1)

    def test_preopen_stopped_film_is_excluded_from_whole_batch(self):
        stopped = make_film('stop-film', label='开批前停校片')
        free = make_film('free-film', label='仍可派复校片')
        self.publish_films([stopped, free])
        self.desk.update({'event': 'stop-before-open', 'target': 'stop-film', 'revision': 1,
                          'kind': 'block', 'at': self.at - 100, 'data': {}})
        volunteer = make_volunteer('only-vol', skills=['transcript', 'rare-dialect'])
        result = self.dispatch([volunteer], batch='stop-exclusion')
        self.assertEqual([item['key'] for item in result['excluded']], ['stop-film'])
        self.assertEqual(result['excluded'][0]['reason'], 'STOPPED_BEFORE_OPEN')
        self.assertEqual([row['key'] for row in result['volunteers'][0]['sheet']], ['free-film'])
        self.assertEqual(self.owners(result), {'free-film': 'only-vol'})

    def test_rollback_reissues_whole_batch_from_same_rolled_back_edition(self):
        first = make_film('rare-urgent', reviewers=['transcript', 'rare-dialect'],
                          bounds=[0, 60, 61, 120])
        common = make_film('common-track', reviewers=['transcript', 'timing'], bounds=[2, 88])
        self.publish_films([first, common], batch='rb-base')
        volunteers = [
            make_volunteer('early-general', skills=['transcript', 'timing', 'rare-dialect'],
                           request='rb-q-early', joined_at=self.at - 100000),
            make_volunteer('late-specialist', skills=['transcript', 'rare-dialect'],
                           request='rb-q-late', joined_at=self.at - 1000),
        ]
        before = self.dispatch(volunteers, batch='rb-before')
        self.assertEqual(before['edition'], 1)
        before_sheets = [[row['key'] for row in v['sheet']] for v in before['volunteers']]
        before_owners = self.owners(before)

        added = make_film('new-arrival', label='切换版新增复校片')
        self.desk.stage({'batch': 'rb-delta', 'rows': [added]})
        self.desk.release({'batch': 'rb-delta', 'expected': 1, 'at': self.at + 100,
                           'aliases': self.case['aliases']})
        switched = self.dispatch(volunteers, batch='rb-switched')
        self.assertEqual(switched['edition'], 2)
        self.assertIn('new-arrival',
                      [row['key'] for v in switched['volunteers'] for row in v['sheet']])

        restored = self.desk.restore({'expected': 2, 'target': 1, 'at': self.at + 500})
        self.assertEqual(restored['edition'], 3)
        after = self.dispatch(volunteers, batch='rb-after')
        # 整批召回、排位与派单都来自回滚后的同一版（序列 3，内容回到版 1）。
        self.assertEqual(after['edition'], 3)
        self.assertEqual(set(after['versions'].values()), {3})
        after_sheets = [[row['key'] for row in v['sheet']] for v in after['volunteers']]
        self.assertEqual(after_sheets, before_sheets)
        self.assertEqual(self.owners(after), before_owners)
        self.assertNotIn('new-arrival',
                         [row['key'] for v in after['volunteers'] for row in v['sheet']])

    def test_queries_alias_shape_and_http_route(self):
        self.publish_films([make_film('http-film', reviewers=['transcript'])])
        packet = {'at': self.at, 'queries': [make_volunteer('http-vol', skills=['transcript'])]}
        status, answer = http_dispatch(self.desk, 'POST', '/api/dispatch', packet)
        self.assertEqual(status, 200)
        self.assertEqual(answer['operation'], 'dispatch')
        self.assertEqual(answer['edition'], 1)
        self.assertEqual(self.owners(answer), {'http-film': 'http-vol'})
        self.assertEqual(answer['coordinator'], {'name': 'anonymous', 'role': 'reader'})

    def test_capacity_allows_one_volunteer_multiple_orders_and_keeps_rank_primary(self):
        self.publish_films([make_film('film-a', reviewers=['transcript'], bounds=[0, 60, 61, 120]),
                            make_film('film-b', reviewers=['transcript'], bounds=[2, 88])])
        volunteer = make_volunteer('wide-vol', skills=['transcript'])
        result = self.dispatch([volunteer], batch='capacity-two', capacity=2)
        owners = self.owners(result)
        self.assertEqual(owners, {'film-a': 'wide-vol', 'film-b': 'wide-vol'})
        view = result['volunteers'][0]
        self.assertEqual([item['film'] for item in view['assignments']], ['film-a', 'film-b'])
        self.assertEqual(view['assigned']['key'], 'film-a')
        self.assertEqual(view['assignment']['rank'], 1)
        self.assertEqual(result['metrics']['assigned_films'], 2)

    def test_all_volunteers_without_evidence_return_empty_batch(self):
        self.publish_films([make_film('film-a', reviewers=['transcript'])])
        volunteer = make_volunteer('lost-vol', skills=['transcript'], query='zxqvvpermuted')
        result = self.dispatch([volunteer], batch='empty-evidence')
        self.assertEqual(result['status'], 'dispatched')
        self.assertEqual(result['assignments'], [])
        self.assertEqual(result['volunteers'][0]['sheet'], [])
        self.assertEqual(result['volunteers'][0]['status'], 'waiting')
        self.assertEqual(result['waiting_volunteers'], ['lost-vol'])
        self.assertEqual(result['metrics']['candidate_edges'], 0)

    def test_dispatch_inherits_anchored_query_time_without_batch_at(self):
        # 仓库既有测试习惯把固定 at 放在每条查询里；包级 at 缺省时批次沿用该时刻，
        # 不能落到执行机的当前时钟而让锚定台账的时间窗全部过期。
        self.install_catalog()
        en = {**self.case['normal'], 'id': 'anchored-en', 'role': 'reviewer'}
        fr = make_volunteer('anchored-fr', skills=['timing'], source='fr', target='zh',
                            require_credit=False)
        fr['at'] = self.at
        result = self.desk.dispatch({'batch': 'anchored-time', 'volunteers': [en, fr]}, self.operator)
        self.assertEqual(result['at'], self.at)
        self.assertEqual(result['edition'], 1)
        self.assertEqual(self.owners(result), {'desk-a': 'anchored-en', 'desk-b': 'anchored-fr'})
        en_view = next(v for v in result['volunteers'] if v['id'] == 'anchored-en')
        self.assertIn('desk-a', [row['key'] for row in en_view['sheet']])

    def test_packet_validation_is_strict(self):
        self.publish_films([make_film('f', reviewers=['transcript'])])
        with self.assertRaisesRegex(Problem, 'DISPATCH_NO_VOLUNTEERS'):
            self.desk.dispatch({'at': self.at, 'volunteers': []})
        with self.assertRaisesRegex(Problem, 'UNKNOWN_DISPATCH_POLICY'):
            self.dispatch([make_volunteer('v', skills=['transcript'])], policy='magic')
        bad = make_volunteer('v', skills=['transcript'])
        bad['facts']['unknown_fact'] = 1
        with self.assertRaisesRegex(Problem, 'UNKNOWN_QUERY_FACT'):
            self.dispatch([bad])

    def test_cli_dispatch_against_bootstrap_sample(self):
        packet_path = Path(self.path).parent / 'dispatch-packet.json'
        packet = {'at': self.case['at'], 'batch': 'cli-dispatch', 'volunteers': [
            {'id': 'cli-en', 'request': 'cli-en-q', 'role': 'reviewer',
             'query': self.case['normal']['query'], 'limit': 6,
             'facts': self.case['normal']['facts']},
            {'id': 'cli-fr', 'request': 'cli-fr-q', 'role': 'reviewer', 'query': '复校',
             'facts': {'source_lang': 'fr', 'target_lang': 'zh', 'available': ['timing'],
                       'min_seconds': 20, 'require_credit': False}},
        ]}
        packet_path.write_text(json.dumps(packet, ensure_ascii=False), encoding='utf-8')
        env = {**os.environ, 'PYTHONPATH': 'src', 'PYTHONDONTWRITEBYTECODE': '1'}
        root = Path(__file__).resolve().parents[1]
        boot = subprocess.run([sys.executable, '-m', 'captionvol', '--db', str(self.path), 'bootstrap'],
                              cwd=root, env=env, capture_output=True, text=True)
        self.assertEqual(boot.returncode, 0, boot.stderr)
        run = subprocess.run([sys.executable, '-m', 'captionvol', '--db', str(self.path),
                              'dispatch', '--input', str(packet_path)],
                             cwd=root, env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        answer = json.loads(run.stdout)
        self.assertEqual(answer['edition'], 1)
        owners = {item['film']: item['volunteer'] for item in answer['assignments']}
        self.assertEqual(owners['desk-a'], 'cli-en')
        self.assertEqual(owners['desk-b'], 'cli-fr')


from unittest import TestCase


class TestPureAllocation(TestCase):
    def sheet(self, vid, entries):
        class _Sheet:
            pass
        sheet = _Sheet()
        sheet.vid = vid
        sheet.candidates = tuple(Candidate(key=key, revision=1, rank=rank) for key, rank in entries)
        return sheet

    def test_canonical_scarcity_match(self):
        sheets = [
            self.sheet('early', [('rare', 1), ('common', 2)]),
            self.sheet('specialist', [('rare', 1)]),
        ]
        allocation = allocate_sheets(sheets, capacity=1)
        self.assertEqual(allocation.owner, {'common': 0, 'rare': 1})
        self.assertEqual(allocation.basis[(1, 'rare')], 'VOLUNTEER_ONLY_OPTION')
        self.assertEqual(allocation.basis[(0, 'common')], 'ONLY_ELIGIBLE_VOLUNTEER')
        self.assertEqual(allocation.flow, 2)

    def test_direct_edge_api_is_deterministic(self):
        edges = [(0, 'f', 1), (1, 'f', 1), (0, 'g', 1)]
        first = match_edges(2, ['f', 'g'], edges, capacity=1)
        second = match_edges(2, ['g', 'f'], list(reversed(edges)), capacity=1)
        self.assertEqual(first.owner, second.owner)
        self.assertEqual(first.owner, {'g': 0, 'f': 1})

    def test_capacity_allows_one_volunteer_multiple_films(self):
        sheets = [self.sheet('one', [('f1', 1), ('f2', 2)])]
        allocation = allocate_sheets(sheets, capacity=2)
        self.assertEqual(allocation.owner, {'f1': 0, 'f2': 0})
        self.assertEqual(allocation.films_of[0], ['f1', 'f2'])
