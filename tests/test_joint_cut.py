"""联裁窗业务断言：交叉批准、分歧重选、共同决定、断联实裁、收件验收与查档。"""
import json
import sqlite3
from pathlib import Path
from unittest import TestCase

from paper_core import Database
from tests.support import Lab, WorkPage, request, scenario


FIXTURE = json.loads((Path(__file__).resolve().parents[1] / 'samples' / 'joint-cut.json')
                     .read_text(encoding='utf-8'))
SESSION = FIXTURE['open']['session']


def key(window='w1', session=SESSION):
    return {'session': session, 'window': window}


def jreq(lab, side, path, payload=None, *, query=None, status=200):
    return request(lab.desks[side].origin, path, payload, query=query).expect(status).json()


def approve(lab, side, round_number, left, right, window='w1', status=200):
    return jreq(lab, side, '/joint_approve',
                {**key(window), 'round': round_number, 'left': left, 'right': right},
                status=status)


def check(lab, side, round_number, peer_approval_id, window='w1', status=200):
    return jreq(lab, side, '/joint_check',
                {**key(window), 'round': round_number,
                 'peer_approval_id': peer_approval_id}, status=status)


def cut(lab, side, round_number, decision_id, choice, window='w1', status=200):
    return jreq(lab, side, '/joint_cut',
                {**key(window), 'round': round_number,
                 'decision_id': decision_id, 'choice': choice}, status=status)


def count_table(db_path, table):
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
    finally:
        connection.close()


class JointLabTests(TestCase):
    def setUp(self):
        self.lab = Lab()
        self.addCleanup(self.lab.stop)
        self.lab.start()
        self.lab.session = SESSION
        self.lab.api('/open', FIXTURE['open'])
        self.proof = self.lab.api('/freeze', FIXTURE['proof'])
        self.lab.api('/bind', {**key(), 'proof': self.proof['id']})

    def issue_and_deliver(self):
        issued = self.lab.api('/joint_issue', FIXTURE['joint_issue'])
        delivery = self.lab.api('/deliver', {'id': issued['id']})
        self.assertEqual({item['status'] for item in delivery['delivery']}, {'delivered'})
        return issued

    # ---------- 预发校验与互斥 ----------

    def test_issue_requires_binding_and_exactly_two_disjoint_legal_pairs(self):
        unbound = self.lab.api('/joint_issue', {
            'session': SESSION, 'window': 'w2',
            'pairs': [['A1', 'B1'], ['A2', 'B2']]}, status=409)
        self.assertEqual(unbound['error'], 'unbound_window')

        one_pair = self.lab.api('/joint_issue', {**key(), 'pairs': [['A1', 'B1']]}, status=400)
        self.assertEqual(one_pair['error'], 'invalid_pairs')

        illegal = self.lab.api('/joint_issue', {
            **key(), 'pairs': [['A1', 'B2'], ['A2', 'B2']]}, status=409)
        self.assertEqual(illegal['error'], 'pair_not_triable')

        shared_proof = self.lab.api('/freeze', {
            'pattern': '共用左裁口',
            'left': [{'label': 'A1', 'mm': 12}, {'label': 'A2', 'mm': 12}],
            'right': [{'label': 'B1', 'mm': 6}, {'label': 'B2', 'mm': 18}],
            'pairs': [['A1', 'B1'], ['A1', 'B2']]})
        self.lab.api('/bind', {**key('w2'), 'proof': shared_proof['id']})
        shared = self.lab.api('/joint_issue', {
            **key('w2'), 'pairs': [['A1', 'B1'], ['A1', 'B2']]}, status=409)
        self.assertEqual(shared['error'], 'shared_cut')

        issued = self.issue_and_deliver()
        replay = self.lab.api('/joint_issue', FIXTURE['joint_issue'])
        self.assertEqual(replay['id'], issued['id'])
        # 两对顺序或内容变化都属于改参，复领同一窗时返回 409。
        reordered = {'session': SESSION, 'window': 'w1',
                     'pairs': [['A2', 'B2'], ['A1', 'B1']]}
        changed = self.lab.api('/joint_issue', reordered, status=409)
        self.assertEqual(changed['error'], 'joint_issue_conflict')

    def test_joint_and_ordinary_issue_are_mutually_exclusive(self):
        self.issue_and_deliver()
        blocked = self.lab.api('/initialize_issue', {
            **key(), 'candidates': {'left': ['A1'], 'right': ['B1']}}, status=409)
        self.assertEqual(blocked['error'], 'joint_issue_exists')
        # 联裁窗也拿不到普通领页许可（无普通发行版）。
        self.lab.api('/issue_page', {**key(), 'desk': 'left', 'revision': 1}, status=404)

        other = Lab()
        self.addCleanup(other.stop)
        other.start()
        fx = FIXTURE
        other.api('/open', fx['open'])
        proof = other.api('/freeze', fx['proof'])
        other.api('/bind', {**key(), 'proof': proof['id']})
        other.api('/initialize_issue', {
            **key(), 'candidates': {'left': ['A1', 'A2'], 'right': ['B1', 'B2']}})
        conflict = other.api('/joint_issue', fx['joint_issue'], status=409)
        self.assertEqual(conflict['error'], 'ordinary_issue_exists')

    # ---------- 批准幂等 / 冲突 / 第二轮资格 ----------

    def test_approval_reclaim_conflict_and_round_gate(self):
        self.issue_and_deliver()
        first = approve(self.lab, 'left', 1, 'A1', 'B1')
        self.assertEqual(first['approval']['round'], 1)
        self.assertEqual(first['approval']['pair'], ['A1', 'B1'])
        self.assertEqual(approve(self.lab, 'left', 1, 'A1', 'B1'), first)
        changed = approve(self.lab, 'left', 1, 'A2', 'B2', status=409)
        self.assertEqual(changed['error'], 'approval_conflict')
        locked = approve(self.lab, 'left', 2, 'A2', 'B2', status=409)
        self.assertEqual(locked['error'], 'second_round_locked')
        bad_round = jreq(self.lab, 'left', '/joint_approve',
                         {**key(), 'round': 3, 'left': 'A2', 'right': 'B2'}, status=400)
        self.assertEqual(bad_round['error'], 'invalid_round')
        unknown_pair = approve(self.lab, 'right', 1, 'A1', 'B2', status=400)
        self.assertEqual(unknown_pair['error'], 'unknown_pair')

    def test_check_without_own_approval_conflicts(self):
        self.issue_and_deliver()
        result = check(self.lab, 'left', 1, 'approval-whatever', status=409)
        self.assertEqual(result['error'], 'approval_required')

    def test_peer_unreachable_keeps_pending_and_locks_second_round(self):
        self.issue_and_deliver()
        approve(self.lab, 'left', 1, 'A1', 'B1')
        self.lab.stop_desk('right')
        pending = check(self.lab, 'left', 1, 'approval-missing')
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(pending['round'], 1)
        self.assertIn('read_error', pending)
        # 待核不是分歧，不能进入第二轮。
        locked = approve(self.lab, 'left', 2, 'A2', 'B2', status=409)
        self.assertEqual(locked['error'], 'second_round_locked')
        no_cut = cut(self.lab, 'left', 1, 'decision-unknown', 'A1', status=409)
        self.assertEqual(no_cut['error'], 'decision_required')

    # ---------- 分支一：首轮同对当轮出片 ----------

    def test_first_round_same_pair_decides_and_cuts(self):
        issued = self.issue_and_deliver()
        left = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        right = approve(self.lab, 'right', 1, 'A1', 'B1')['approval']
        left_check = check(self.lab, 'left', 1, right['id'])
        right_check = check(self.lab, 'right', 1, left['id'])
        self.assertEqual(left_check['status'], 'decided')
        self.assertEqual(right_check['status'], 'decided')
        self.assertEqual(left_check['decision']['id'], right_check['decision']['id'])
        self.assertEqual(left_check['decision']['round'], 1)
        decision_id = left_check['decision']['id']
        # 首轮已一致，不存在“首轮分歧”，第二轮仍关闭。
        approve(self.lab, 'left', 2, 'A2', 'B2', status=409)

        left_actual = cut(self.lab, 'left', 1, decision_id, 'A1')
        right_actual = cut(self.lab, 'right', 1, decision_id, 'B1')
        self.assertEqual((left_actual['side'], right_actual['side']), ('left', 'right'))
        for actual in (left_actual, right_actual):
            self.assertEqual(actual['issue_id'], issued['id'])
            self.assertEqual(actual['decision_id'], decision_id)
            self.assertEqual(actual['pair'], ['A1', 'B1'])
        self.assertEqual(cut(self.lab, 'left', 1, decision_id, 'A1'), left_actual)

        self.lab.api('/receipt', {**key(), 'desk': 'left', 'id': left_actual['id']})
        self.lab.api('/receipt', {**key(), 'desk': 'right', 'id': right_actual['id']})
        sealed = self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': right_actual['id']})
        self.assertEqual(sealed['pair'], ['A1', 'B1'])
        self.assertEqual(sealed['decision_id'], decision_id)
        archived = self.lab.api('/archive', query={'id': sealed['id']})
        self.assertEqual(archived, sealed)

    # ---------- 分支二：第二轮仍异对，两侧均无实裁资格 ----------

    def test_second_round_still_differs_leaves_no_cuts(self):
        self.issue_and_deliver()
        l1 = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        r1 = approve(self.lab, 'right', 1, 'A2', 'B2')['approval']
        self.assertEqual(check(self.lab, 'left', 1, r1['id'])['status'], 'disputed')
        self.assertEqual(check(self.lab, 'right', 1, l1['id'])['status'], 'disputed')

        l2 = approve(self.lab, 'left', 2, 'A1', 'B1')['approval']
        r2 = approve(self.lab, 'right', 2, 'A2', 'B2')['approval']
        lc2 = check(self.lab, 'left', 2, r2['id'])
        rc2 = check(self.lab, 'right', 2, l2['id'])
        self.assertEqual((lc2['status'], rc2['status']), ('disputed', 'disputed'))
        self.assertNotIn('decision', lc2)
        # 旧的首轮批准仍可按原号查询。
        self.assertEqual(jreq(self.lab, 'left', '/joint_approval', query={'id': l1['id']}), l1)
        # 没有本桌决定，任何实裁都被拒绝且不留新单。
        cut(self.lab, 'left', 2, 'decision-absent', 'A1', status=409)
        cut(self.lab, 'right', 2, 'decision-absent', 'B2', status=409)
        self.assertEqual(count_table(self.lab.root / 'left.sqlite3', 'joint_actuals'), 0)
        self.assertEqual(count_table(self.lab.root / 'right.sqlite3', 'joint_actuals'), 0)
        self.assertEqual(count_table(self.lab.class_db, 'assemblies'), 0)

    # ---------- 主路径：分歧、重选、同决定、断联实裁、重开复领、收件验收 ----------

    def test_dispute_reselect_offline_cut_reopen_and_archive(self):
        issued = self.issue_and_deliver()
        self.lab.stop_classroom()  # 之后教室台全程离线。

        left_first = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        self.lab.stop_desk('right')
        pending = check(self.lab, 'left', 1, 'approval-not-found')
        self.assertEqual(pending['status'], 'pending')
        cut(self.lab, 'left', 1, 'decision-missing', 'A1', status=409)
        self.lab.start_desk('right')

        right_first = approve(self.lab, 'right', 1, 'A2', 'B2')['approval']
        self.assertEqual(check(self.lab, 'left', 1, right_first['id'])['status'], 'disputed')
        self.assertEqual(check(self.lab, 'right', 1, left_first['id'])['status'], 'disputed')

        left_second = approve(self.lab, 'left', 2, 'A2', 'B2')['approval']
        right_second = approve(self.lab, 'right', 2, 'A2', 'B2')['approval']
        left_decided = check(self.lab, 'left', 2, right_second['id'])
        right_decided = check(self.lab, 'right', 2, left_second['id'])
        self.assertEqual(left_decided['status'], 'decided')
        decision = left_decided['decision']
        self.assertEqual(decision['id'], right_decided['decision']['id'])
        self.assertEqual(decision['pair'], ['A2', 'B2'])

        # 明确枚举的 409：旧轮、错窗、错裁口、未取得决定；均不留新单。
        cut(self.lab, 'left', 1, decision['id'], 'A2', status=409)
        cut(self.lab, 'left', 2, decision['id'], 'A1', status=409)
        cut(self.lab, 'left', 2, decision['id'], 'A2', window='w2', status=409)
        cut(self.lab, 'left', 2, 'decision-unknown', 'A2', status=409)
        self.assertEqual(count_table(self.lab.root / 'left.sqlite3', 'joint_actuals'), 0)

        # 断开对桌后各自实裁。
        self.lab.stop_desk('right')
        left_actual = cut(self.lab, 'left', 2, decision['id'], 'A2')
        self.lab.start_desk('right')
        self.lab.stop_desk('left')
        right_actual = cut(self.lab, 'right', 2, decision['id'], 'B2')

        # 重开本桌（原库原端口），按原号查档并复领原单。
        self.lab.start_desk('left')
        self.assertEqual(cut(self.lab, 'left', 2, decision['id'], 'A2')['id'], left_actual['id'])
        self.assertEqual(jreq(self.lab, 'left', '/joint_approval',
                              query={'id': left_second['id']})['id'], left_second['id'])
        self.assertEqual(jreq(self.lab, 'left', '/joint_decision',
                              query={'id': decision['id']}), decision)
        self.assertEqual(jreq(self.lab, 'left', '/receipt',
                              query={'id': left_actual['id']}), left_actual)

        # 恢复教室台：错窗收件 409；先收一张试验收缺少实裁；收齐后签存。
        self.lab.start_classroom()
        wrong_window = self.lab.api('/receipt', {
            **key('w2'), 'desk': 'left', 'id': left_actual['id']}, status=409)
        self.assertEqual(wrong_window['error'], 'wrong_joint_receipt_scope')
        first = self.lab.api('/receipt', {
            **key(), 'desk': 'left', 'id': left_actual['id']})['receipt']
        self.assertEqual(first, left_actual)
        missing = self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': right_actual['id']}, status=404)
        self.assertEqual(missing['error'], 'missing_actual')
        self.assertEqual(count_table(self.lab.class_db, 'assemblies'), 0)

        self.lab.api('/receipt', {**key(), 'desk': 'right', 'id': right_actual['id']})
        swapped = self.lab.api('/assemble', {
            **key(), 'left': right_actual['id'], 'right': left_actual['id']}, status=409)
        self.assertEqual(swapped['error'], 'wrong_actual_scope')
        sealed = self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': right_actual['id']})
        self.assertEqual(sealed['decision_id'], decision['id'])
        self.assertEqual(sealed['pair'], ['A2', 'B2'])
        self.assertEqual(sealed['left'], left_actual)
        self.assertEqual(sealed['right'], right_actual)
        self.assertEqual(sealed['left']['id'], left_actual['id'])
        self.assertEqual(sealed['right']['id'], right_actual['id'])
        for source in (sealed['left'], sealed['right']):
            for field_name in ('id', 'desk', 'side', 'proof', 'issue_id', 'round',
                               'decision_id', 'choice'):
                self.assertIn(field_name, source)
        # 重复验收同两单复领原留样；换单 409。
        self.assertEqual(self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': right_actual['id']}), sealed)
        conflict = self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': left_actual['id']}, status=409)
        self.assertEqual(conflict['error'], 'fixed_assembly')
        archived = self.lab.api('/archive', query={'id': sealed['id']})
        self.assertEqual(archived, sealed)
        self.assertEqual(count_table(self.lab.class_db, 'assemblies'), 1)
        scenario(
            'joint_cross_approve_reselect',
            {'candidates': [['A1', 'B1'], ['A2', 'B2']],
             'first_round': {'left': ['A1', 'B1'], 'right': ['A2', 'B2']},
             'second_round': ['A2', 'B2'], 'classroom_stopped': True},
            {'first_round': 'disputed', 'second_round': 'decided',
             'pair': ['A2', 'B2'], 'offline_cuts': True,
             'negative_trials': ['stale_round', 'wrong_window', 'wrong_choice']},
            {'first_round': 'disputed', 'second_round': 'decided',
             'decision_id': decision['id'], 'pair': sealed['pair'],
             'archive_id': archived['id']},
            {'decision_id': decision['id'], 'pair': ['A2', 'B2'],
             'left_source': left_actual['id'], 'right_source': right_actual['id']},
            {'decision_id': archived['decision_id'], 'pair': archived['pair'],
             'left_source': archived['left']['id'], 'right_source': archived['right']['id']},
            ['lesson/console.py', 'joint/book.py', 'cut/joint.py', 'cut/joint_page.py',
             'join/assembly.py', 'join/joint_assembly.py', 'join/archive.py'],
            '两桌同轮正式批准异对才记分歧，首轮分歧后唯一一次重选同对，'
            '共同决定号两桌一致；断联只裁本侧裁口，旧轮错窗错口未决定均 409 不留单，'
            '助教凭同一决定下两张正式实裁单验收并按原号查档')

    def test_decision_mismatch_cannot_assemble(self):
        self.issue_and_deliver()
        l1 = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        r1 = approve(self.lab, 'right', 1, 'A2', 'B2')['approval']
        check(self.lab, 'left', 1, r1['id'])
        check(self.lab, 'right', 1, l1['id'])
        l2 = approve(self.lab, 'left', 2, 'A2', 'B2')['approval']
        r2 = approve(self.lab, 'right', 2, 'A2', 'B2')['approval']
        decision = check(self.lab, 'left', 2, r2['id'])['decision']
        check(self.lab, 'right', 2, l2['id'])
        left_actual = cut(self.lab, 'left', 2, decision['id'], 'A2')
        right_actual = cut(self.lab, 'right', 2, decision['id'], 'B2')
        self.lab.api('/receipt', {**key(), 'desk': 'left', 'id': left_actual['id']})

        # 直接在教室台库伪造一张决定号不同的右侧实裁出处。
        rogue = dict(right_actual)
        rogue['id'] = 'actual-rogue-decision'
        rogue['decision_id'] = 'decision-' + '0' * 32
        db = Database(self.lab.class_db)
        with db.transaction(write=True) as connection:
            connection.execute('INSERT INTO joint_actuals VALUES (?, ?, ?, ?, ?, ?, ?)',
                               (rogue['id'], SESSION, 'w1', 'right', 'right',
                                rogue['decision_id'], json.dumps(rogue, ensure_ascii=False)))
        mismatch = self.lab.api('/assemble', {
            **key(), 'left': left_actual['id'], 'right': rogue['id']}, status=409)
        self.assertEqual(mismatch['error'], 'decision_mismatch')
        self.assertEqual(count_table(self.lab.class_db, 'assemblies'), 0)

    # ---------- 真实网页表单可被通用解析器读取并提交 ----------

    def test_identical_candidates_delivered_to_both(self):
        issued = self.issue_and_deliver()
        # 两桌网页必须出现同一个发行号与同样两对候选。
        for side in ('left', 'right'):
            body = request(self.lab.desks[side].origin, '/cut_page', query=key()).expect().body
            self.assertIn(issued['id'], body)
            self.assertIn('A1/B1', body)
            self.assertIn('A2/B2', body)

    def test_form_negative_cut_renders_409_error_code(self):
        issued = self.issue_and_deliver()
        left = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        right = approve(self.lab, 'right', 1, 'A1', 'B1')['approval']
        decision = check(self.lab, 'left', 1, right['id'])['decision']
        check(self.lab, 'right', 1, left['id'])
        form = {
            'operation': 'cut', 'session': SESSION, 'window': 'w1', 'round': '1',
            'decision_id': decision['id'], 'choice': 'B1',  # 左桌错填右裁口
        }
        response = request(self.lab.desks['left'].origin, '/joint_cut',
                           form, form=True).expect(409)
        self.assertIn('wrong_choice', response.body)
        self.assertEqual(count_table(self.lab.root / 'left.sqlite3', 'joint_actuals'), 0)

    def test_assemble_joint_actuals_under_wrong_window_conflicts(self):
        self.issue_and_deliver()
        l1 = approve(self.lab, 'left', 1, 'A1', 'B1')['approval']
        r1 = approve(self.lab, 'right', 1, 'A1', 'B1')['approval']
        decision = check(self.lab, 'left', 1, r1['id'])['decision']
        check(self.lab, 'right', 1, l1['id'])
        left_actual = cut(self.lab, 'left', 1, decision['id'], 'A1')
        right_actual = cut(self.lab, 'right', 1, decision['id'], 'B1')
        self.lab.api('/receipt', {**key(), 'desk': 'left', 'id': left_actual['id']})
        self.lab.api('/receipt', {**key(), 'desk': 'right', 'id': right_actual['id']})
        # w2 已开课但未办联裁；把联裁单拿到 w2 验收必须 409 且不留样。
        wrong = self.lab.api('/assemble', {
            **key('w2'), 'left': left_actual['id'], 'right': right_actual['id']}, status=409)
        self.assertIn(wrong['error'], ('unbound_window', 'wrong_actual_scope'))
        self.assertEqual(count_table(self.lab.class_db, 'assemblies'), 0)

    def test_joint_page_forms_work_with_stock_parser(self):
        self.issue_and_deliver()
        page = self.lab.workpage('left')  # 不得因缺少 operation/choice 而解析失败
        self.assertIn(('joint_approve', 'r1:A1/B1'), page.forms)
        self.assertIn(('joint_approve', 'r1:A2/B2'), page.forms)
        self.assertIn(('joint_check', 'round-1'), page.forms)
        body = request(self.lab.desks['left'].origin, '/cut_page', query=key()).expect().body
        self.assertNotIn('/joint_cut', body)

        chosen = self.lab.submit('left', page.forms['joint_approve', 'r1:A1/B1'])
        self.assertEqual(chosen['approval']['pair'], ['A1', 'B1'])
        # 同表单重投复领。
        again = self.lab.submit('left', page.forms['joint_approve', 'r1:A1/B1'])
        self.assertEqual(again, chosen)

        right_page = self.lab.workpage('right')
        right_chosen = self.lab.submit(
            'right', right_page.forms['joint_approve', 'r1:A1/B1'])
        left_page = self.lab.workpage('left')
        check_form = left_page.forms['joint_check', 'round-1']
        check_form.fields['peer_approval_id'] = right_chosen['approval']['id']
        checked = self.lab.submit('left', check_form)
        self.assertEqual(checked['status'], 'decided')
        decision_id = checked['decision']['id']

        refreshed = self.lab.workpage('left')
        cut_form = refreshed.forms['cut', 'A1']
        actual = self.lab.submit('left', cut_form)
        self.assertEqual(actual['decision_id'], decision_id)
        self.assertEqual(actual['choice'], 'A1')
        self.assertEqual(self.lab.submit('left', cut_form)['id'], actual['id'])
