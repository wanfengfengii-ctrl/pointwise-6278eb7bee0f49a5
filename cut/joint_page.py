"""联裁 /cut_page 网页：候选整对、批准、核对、决定与本侧实裁表单。"""
import json
from html import escape

from paper_core import data_block, page, url


def _hidden(values):
    return ''.join(
        f'<input type="hidden" name="{name}" value="{escape(str(value), quote=True)}">'
        for name, value in values.items()
    )


def _approve_form(session, window, round_number, pair):
    left, right = pair
    values = {
        'operation': 'joint_approve',
        'choice': f'r{round_number}:{left}/{right}',
        'session': session, 'window': window, 'round': round_number,
        'left': left, 'right': right,
    }
    return (f'<form method="post" action="/joint_approve">{_hidden(values)}'
            f'<button>第{round_number}轮批准整对 {escape(left)}/{escape(right)}</button></form>')


def _check_form(session, window, round_number):
    values = {'operation': 'joint_check', 'choice': f'round-{round_number}',
              'session': session, 'window': window, 'round': round_number}
    return (f'<form method="post" action="/joint_check">{_hidden(values)}'
            '<label>对桌原批准号 <input name="peer_approval_id" required></label>'
            f'<button>核对第{round_number}轮</button></form>')


def _cut_form(session, window, decision, side):
    choice = decision['pair'][0 if side == 'left' else 1]
    # operation 标记沿用通用网页解析器的 ('cut', 裁口) 键约定；业务以 action=/joint_cut 为准。
    values = {'operation': 'cut', 'session': session, 'window': window,
              'round': decision['round'], 'decision_id': decision['id'], 'choice': choice}
    return (f'<form method="post" action="/joint_cut">{_hidden(values)}'
            f'<button>按决定确认本侧实裁 {escape(choice)}</button></form>')


def _id_link(path, identifier):
    return f'<a href="{escape(url(path, id=identifier))}">{escape(identifier)}</a>'


def joint_page(session, window, desk, side, snapshot):
    issue = snapshot['issue']
    pairs = issue['pairs']
    approvals = {item['round']: item for item in snapshot['approvals']}
    decisions = {item['round']: item for item in snapshot['decisions']}
    disputes = set(snapshot['disputes'])
    actual = snapshot['actual']

    heading = f'{desk} · {window} 联裁'
    summary = (f'<p>课次 {escape(session)} · 冻结稿 {escape(issue["proof"])} · '
               f'本侧 {escape("左桌" if side == "left" else "右桌")} · '
               f'对桌 {escape(issue["peer_desk"])}</p>')

    sections = ['<article><h2>两对候选（候选本身不能实裁）</h2><ul>'
                + ''.join(f'<li>{escape(left)} / {escape(right)}</li>' for left, right in pairs)
                + '</ul></article>']

    if actual is not None:
        sections.append(
            '<article><h2>本桌已实裁</h2>'
            f'<p>{escape(actual["choice"])} · 单号 {_id_link("/receipt", actual["id"])}</p>'
            f'<p>决定 {_id_link("/joint_decision", actual["decision_id"])}</p></article>')

    for round_number in (1, 2):
        if round_number == 2 and 1 not in disputes and 2 not in approvals:
            continue
        approval = approvals.get(round_number)
        state = decisions.get(round_number)
        disputed = round_number in disputes
        body = ''
        if approval is not None:
            pair = '/'.join(approval['pair'])
            body += (f'<p>本桌批准：{escape(pair)} · 原批准号 '
                     f'{_id_link("/joint_approval", approval["id"])}</p>')
        else:
            body += ''.join(_approve_form(session, window, round_number, pair) for pair in pairs)
        if state is not None:
            body += (f'<p class="decided">第{round_number}轮共同决定：'
                     f'{escape("/".join(state["pair"]))} · 决定号 '
                     f'{_id_link("/joint_decision", state["id"])}</p>')
            if actual is None:
                body += _cut_form(session, window, state, side)
        elif disputed:
            body += f'<p class="disputed">第{round_number}轮已正式记为分歧。</p>'
            if round_number == 1:
                body += '<p>可在下方进行第二轮重选。</p>'
        if state is not None or disputed:
            # 结论已固定；仍允许用对桌批准号复核对并复领同一结论。
            body += '<details><summary>凭对桌批准号复核</summary>' \
                    + _check_form(session, window, round_number) + '</details>'
        elif approval is not None:
            body += '<p>填入对桌原批准号完成同轮核对：</p>' + _check_form(session, window, round_number)
        else:
            body += '<p>也可在批准后填写对桌批准号核对：</p>' + _check_form(session, window, round_number)
        title = f'第 {round_number} 轮' + ('（重选）' if round_number == 2 else '')
        sections.append(f'<article><h2>{title}</h2>{body}</article>')

    if 2 in disputes and 2 not in decisions and actual is None:
        sections.append('<article><h2>第二轮仍异对</h2><p>本窗不能落刀，两侧均无实裁资格。</p></article>')

    # 以 pre#result 暴露同一办理状态，便于网页自动化按统一约定读取。
    state_document = {
        'session': session, 'window': window, 'issue_id': issue['id'], 'pairs': pairs,
        'approvals': snapshot['approvals'], 'decisions': snapshot['decisions'],
        'disputes': sorted(disputes), 'actual': actual,
    }
    sections.append(data_block(state_document))
    return page(heading, summary + ''.join(sections))


def joint_result_page(title, result, session, window):
    back = escape(url('/cut_page', session=session, window=window))
    content = f'<p><a href="{back}">返回本桌联裁页</a></p>' + data_block(result)
    return page(title, content)
