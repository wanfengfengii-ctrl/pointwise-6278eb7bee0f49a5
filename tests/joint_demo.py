"""联裁真实网页演示：停教室台后，从两桌实际 HTML 页面交叉批准、重选、断联实裁、收件验收。"""
import json
from html.parser import HTMLParser
from pathlib import Path

from tests.support import Lab, WorkPage, request


JOINT_FIXTURE = Path(__file__).resolve().parents[1] / 'samples' / 'joint-cut.json'


def load_fixture():
    return json.loads(JOINT_FIXTURE.read_text(encoding='utf-8'))


class FormCollector(HTMLParser):
    """收集页面上所有 POST 表单及其 hidden/text 字段（含文本框空值）。"""

    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'form' and attributes.get('method', '').lower() == 'post':
            self.current = {'action': attributes.get('action', ''), 'fields': {}}
        elif tag == 'input' and self.current is not None:
            input_type = (attributes.get('type') or 'text').lower()
            if input_type in ('hidden', 'text', ''):
                self.current['fields'][attributes['name']] = attributes.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form' and self.current is not None:
            self.forms.append(self.current)
            self.current = None


def collect_forms(html):
    parser = FormCollector()
    parser.feed(html)
    parser.close()
    return parser.forms


def find_form(forms, action, **expected):
    for form in forms:
        if form['action'] != action:
            continue
        if all(form['fields'].get(key) == value for key, value in expected.items()):
            return form
    raise AssertionError(f'未找到 {action} 且字段为 {expected} 的网页表单')


def desk_origin(lab, side):
    return lab.desks[side].origin


def get_page_forms(lab, side, key):
    body = request(desk_origin(lab, side), '/cut_page', query=key).expect().body
    return collect_forms(body), body


def submit_form(lab, side, form, status=200):
    response = request(desk_origin(lab, side), form['action'],
                       form['fields'], form=True).expect(status)
    return WorkPage(response.body).document()


def post_json(lab, side, path, payload, status=200):
    return request(desk_origin(lab, side), path, payload).expect(status).json()


def run_joint():
    fixture = load_fixture()
    opening = fixture['open']
    key = {'session': opening['session'], 'window': 'w1'}
    lab = Lab()
    summary = {}
    try:
        lab.start()
        lab.api('/open', opening)
        proof = lab.api('/freeze', fixture['proof'])
        lab.api('/bind', {**key, 'proof': proof['id']})
        issued = lab.api('/joint_issue', fixture['joint_issue'])
        if issued['pairs'] != [['A1', 'B1'], ['A2', 'B2']] or not issued['id']:
            raise AssertionError('联裁预发未返回固定发行号和两对候选')
        delivery = lab.api('/deliver', {'id': issued['id']})
        if {item['status'] for item in delivery['delivery']} != {'delivered'}:
            raise AssertionError('两对候选未成功投递到两桌')
        summary['issue'] = issued

        left_forms, left_html = get_page_forms(lab, 'left', key)
        right_forms, right_html = get_page_forms(lab, 'right', key)
        for html in (left_html, right_html):
            if 'A1' not in html or 'B1' not in html or 'A2' not in html or 'B2' not in html:
                raise AssertionError('两桌网页未同时显示 A1/B1 与 A2/B2')
            if '/joint_approve' not in html or '/joint_check' not in html:
                raise AssertionError('联裁页缺少批准或核对表单')
            if '/joint_cut' in html:
                raise AssertionError('候选阶段不应出现可实裁表单')

        # 此后全程停掉教室台，只靠两桌自己的库和环回来源。
        lab.stop_classroom()

        approve_a1b1 = find_form(left_forms, '/joint_approve', round='1',
                                 left='A1', right='B1')
        left_approval = submit_form(lab, 'left', approve_a1b1)['approval']
        summary['left_first_approval'] = left_approval

        # 右桌暂不可查：左桌仍可批准，但核对只能待核，且不能落刀/重选。
        lab.stop_desk('right')
        pending_check_form = find_form(left_forms, '/joint_check', round='1')
        pending_check_form['fields']['peer_approval_id'] = 'approval-not-yet'
        pending = submit_form(lab, 'left', pending_check_form)
        if pending['status'] != 'pending':
            raise AssertionError('对桌不可查时核对应继续待核')
        no_decision_cut = post_json(lab, 'left', '/joint_cut', {
            **key, 'round': 1, 'decision_id': 'decision-missing', 'choice': 'A1'}, 409)
        changed = post_json(lab, 'left', '/joint_approve', {
            **key, 'round': 1, 'left': 'A2', 'right': 'B2'}, 409)
        locked_second = post_json(lab, 'left', '/joint_approve', {
            **key, 'round': 2, 'left': 'A2', 'right': 'B2'}, 409)
        summary['offline_left'] = {
            'pending_check': pending['status'], 'cut_without_decision': no_decision_cut['error'],
            'changed_round_one': changed['error'], 'second_round_locked': locked_second['error']}
        lab.start_desk('right')

        right_forms, _ = get_page_forms(lab, 'right', key)
        right_approval = submit_form(
            lab, 'right', find_form(right_forms, '/joint_approve', round='1',
                                    left='A2', right='B2'))['approval']
        summary['right_first_approval'] = right_approval

        # 交叉批准号核对首轮分歧（真实网页表单）。
        left_forms, _ = get_page_forms(lab, 'left', key)
        left_check = find_form(left_forms, '/joint_check', round='1')
        left_check['fields']['peer_approval_id'] = right_approval['id']
        left_dispute = submit_form(lab, 'left', left_check)
        right_forms, _ = get_page_forms(lab, 'right', key)
        right_check = find_form(right_forms, '/joint_check', round='1')
        right_check['fields']['peer_approval_id'] = left_approval['id']
        right_dispute = submit_form(lab, 'right', right_check)
        if left_dispute['status'] != 'disputed' or right_dispute['status'] != 'disputed':
            raise AssertionError('同轮选了不同对应正式记为分歧')
        summary['first_round'] = 'disputed'

        # 第二轮两桌都改选 A2/B2。
        left_forms, _ = get_page_forms(lab, 'left', key)
        left_second = submit_form(
            lab, 'left', find_form(left_forms, '/joint_approve', round='2',
                                   left='A2', right='B2'))['approval']
        right_forms, _ = get_page_forms(lab, 'right', key)
        right_second = submit_form(
            lab, 'right', find_form(right_forms, '/joint_approve', round='2',
                                    left='A2', right='B2'))['approval']

        left_forms, _ = get_page_forms(lab, 'left', key)
        left_check2 = find_form(left_forms, '/joint_check', round='2')
        left_check2['fields']['peer_approval_id'] = right_second['id']
        left_decided = submit_form(lab, 'left', left_check2)
        right_forms, _ = get_page_forms(lab, 'right', key)
        right_check2 = find_form(right_forms, '/joint_check', round='2')
        right_check2['fields']['peer_approval_id'] = left_second['id']
        right_decided = submit_form(lab, 'right', right_check2)
        if left_decided['status'] != 'decided' or right_decided['status'] != 'decided':
            raise AssertionError('第二轮同对应正式决定未成立')
        if left_decided['decision']['id'] != right_decided['decision']['id']:
            raise AssertionError('两桌取得的共同决定号不一致')
        decision = left_decided['decision']
        summary['decision'] = decision

        # 明确的 409 负面试交：旧轮、错裁口、错窗。
        bad_old_round = post_json(lab, 'left', '/joint_cut', {
            **key, 'round': 1, 'decision_id': decision['id'], 'choice': 'A2'}, 409)
        bad_choice = post_json(lab, 'left', '/joint_cut', {
            **key, 'round': 2, 'decision_id': decision['id'], 'choice': 'A1'}, 409)
        bad_window = post_json(lab, 'left', '/joint_cut', {
            'session': opening['session'], 'window': 'w2', 'round': 2,
            'decision_id': decision['id'], 'choice': 'A2'}, 409)
        summary['rejected_trials'] = {
            'old_round': bad_old_round['error'], 'wrong_choice': bad_choice['error'],
            'wrong_window': bad_window['error']}

        # 分别断开对桌，仅凭共同决定在真实网页确认本侧实裁。
        lab.stop_desk('right')
        left_forms, _ = get_page_forms(lab, 'left', key)
        left_cut_form = find_form(left_forms, '/joint_cut',
                                  decision_id=decision['id'], choice='A2')
        left_actual = submit_form(lab, 'left', left_cut_form)
        summary['left_actual'] = left_actual

        lab.start_desk('right')
        lab.stop_desk('left')
        right_forms, _ = get_page_forms(lab, 'right', key)
        right_cut_form = find_form(right_forms, '/joint_cut',
                                   decision_id=decision['id'], choice='B2')
        right_actual = submit_form(lab, 'right', right_cut_form)
        summary['right_actual'] = right_actual

        # 重开本桌（原库原端口）后重投同一实裁，复领原单。
        lab.start_desk('left')
        replay = submit_form(lab, 'left', left_cut_form)
        if replay['id'] != left_actual['id']:
            raise AssertionError('重开后重复实裁未复领原单')
        reopened_approval = request(
            desk_origin(lab, 'left'), '/joint_approval',
            query={'id': left_second['id']}).expect().json()
        reopened_decision = request(
            desk_origin(lab, 'left'), '/joint_decision',
            query={'id': decision['id']}).expect().json()
        if reopened_approval['id'] != left_second['id'] or reopened_decision != decision:
            raise AssertionError('重开后原批准或决定号查档不一致')
        summary['replayed_actual_id'] = replay['id']

        # 恢复教室台：先收一张试验收（缺一张不成留样），再收齐签存。
        lab.start_classroom()
        first_receipt = lab.api('/receipt', {
            **key, 'desk': 'left', 'id': left_actual['id']})['receipt']
        if first_receipt != left_actual:
            raise AssertionError('教室台收件未原单返回')
        missing = lab.api('/assemble', {
            **key, 'left': left_actual['id'], 'right': right_actual['id']}, status=404)
        lab.api('/receipt', {**key, 'desk': 'right', 'id': right_actual['id']})
        sealed = lab.api('/assemble', {
            **key, 'left': left_actual['id'], 'right': right_actual['id']})
        archived = lab.api('/archive', query={'id': sealed['id']})
        if archived != sealed:
            raise AssertionError('按验收号读回的留样与签存不一致')
        if missing['error'] != 'missing_actual':
            raise AssertionError('只收一张时应报缺少实裁单')
        expected_sources = {
            'left': left_actual, 'right': right_actual,
            'decision_id': decision['id'], 'pair': ['A2', 'B2']}
        if (archived['decision_id'], archived['pair'],
                archived['left']['id'], archived['right']['id']) != (
                    expected_sources['decision_id'], expected_sources['pair'],
                    left_actual['id'], right_actual['id']):
            raise AssertionError('联裁留样未固定决定号、整对和两份实裁出处')
        for side, source in (('left', archived['left']), ('right', archived['right'])):
            for field_name in ('id', 'desk', 'side', 'proof', 'issue_id', 'round',
                               'decision_id', 'choice'):
                if field_name not in source:
                    raise AssertionError(f'{side} 实裁出处缺少 {field_name}')
        summary['missing_one'] = missing['error']
        summary['archive'] = archived
        return summary
    finally:
        lab.stop()


def main():
    try:
        result = run_joint()
    except AssertionError as exc:
        print(f'联裁业务检查失败：{exc}')
        return 1
    except (OSError, RuntimeError) as exc:
        print(f'联裁演示环境或运行失败：{exc}')
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
