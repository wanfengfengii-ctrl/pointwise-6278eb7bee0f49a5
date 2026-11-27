"""左右桌本地的联裁办件：整对批准、同轮核对、共同决定与本侧实裁。

两桌各用独立 SQLite 库；共同决定号由发行号、轮次和整对确定性派生，
因此两桌分别核对也会得到同一个编号，无需教室台或对桌在线协调编号。
"""
import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import uuid4

from paper_core import (Problem, dump, fields, loopback_origin, remote_json,
                        require, text, url)


JOINT_DESK_SCHEMA = '''
    CREATE TABLE IF NOT EXISTS joint_issues (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, window TEXT NOT NULL,
        proof TEXT NOT NULL, pairs TEXT NOT NULL,
        desk TEXT NOT NULL, side TEXT NOT NULL,
        peer_desk TEXT NOT NULL, peer_side TEXT NOT NULL, peer_origin TEXT NOT NULL,
        document TEXT NOT NULL, UNIQUE (session, window)
    );
    CREATE TABLE IF NOT EXISTS joint_approvals (
        id TEXT PRIMARY KEY, issue_id TEXT NOT NULL,
        session TEXT NOT NULL, window TEXT NOT NULL, round INTEGER NOT NULL,
        desk TEXT NOT NULL, side TEXT NOT NULL, pair TEXT NOT NULL, document TEXT NOT NULL,
        UNIQUE (session, window, round)
    );
    CREATE TABLE IF NOT EXISTS joint_decisions (
        id TEXT PRIMARY KEY, issue_id TEXT NOT NULL,
        session TEXT NOT NULL, window TEXT NOT NULL, round INTEGER NOT NULL,
        pair TEXT NOT NULL, document TEXT NOT NULL,
        UNIQUE (session, window, round)
    );
    CREATE TABLE IF NOT EXISTS joint_disputes (
        issue_id TEXT NOT NULL, session TEXT NOT NULL, window TEXT NOT NULL,
        round INTEGER NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY (session, window, round)
    );
    CREATE TABLE IF NOT EXISTS joint_actuals (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, window TEXT NOT NULL,
        desk TEXT NOT NULL, side TEXT NOT NULL, document TEXT NOT NULL,
        UNIQUE (session, window)
    );
'''

# 网页表单为兼容通用表单解析会附带 operation/choice 标记，业务入口忽略它们。
BROWSER_MARKERS = ('operation', 'choice')


def parse_round(value):
    if type(value) is int:
        round_number = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        round_number = int(value)
    else:
        round_number = None
    require(round_number in (1, 2), 400, 'invalid_round', '联裁轮次只能是 1 或 2')
    return round_number


def decision_identifier(issue_id, round_number, pair):
    basis = dump({'issue': issue_id, 'pair': list(pair), 'round': round_number})
    return 'decision-' + sha256(basis.encode('utf-8')).hexdigest()[:32]


@dataclass(frozen=True)
class JointApproval:
    id: str
    session: str
    window: str
    issue_id: str
    round: int
    desk: str
    side: str
    pair: list

    def data(self):
        return asdict(self)


@dataclass(frozen=True)
class JointDecision:
    id: str
    session: str
    window: str
    issue_id: str
    round: int
    pair: list

    def data(self):
        return asdict(self)


@dataclass(frozen=True)
class JointActual:
    id: str
    session: str
    window: str
    desk: str
    side: str
    proof: str
    issue_id: str
    round: int
    decision_id: str
    pair: list
    choice: str

    def data(self):
        return asdict(self)

    @classmethod
    def from_data(cls, data):
        names = ('id', 'session', 'window', 'desk', 'side', 'proof', 'issue_id',
                 'round', 'decision_id', 'pair', 'choice')
        fields(data, names)
        values = {key: text(data[key], key) for key in names if key not in ('round', 'pair')}
        round_number = data['round']
        pair = data['pair']
        require(type(round_number) is int and round_number in (1, 2),
                400, 'invalid_joint_actual', '联裁实裁单轮次无效')
        require(isinstance(pair, list) and len(pair) == 2
                and all(isinstance(edge, str) and edge for edge in pair),
                400, 'invalid_joint_actual', '联裁实裁单整对无效')
        require(values['side'] in ('left', 'right'), 400, 'invalid_joint_actual', '侧别无效')
        return cls(**values, round=round_number, pair=list(pair))


def _approval_from_row(row):
    return JointApproval(**{key: row[key] for key in
                            ('id', 'session', 'window', 'issue_id', 'round', 'desk', 'side')},
                         pair=json.loads(row['pair']))


def _decision_from_row(row):
    return JointDecision(row['id'], row['session'], row['window'], row['issue_id'],
                         row['round'], json.loads(row['pair']))


class JointDesk:
    def __init__(self, db, desk, side):
        self.db = db
        self.desk = text(desk, '桌次')
        require(side in ('left', 'right'), 400, 'invalid_side', '工作台须指定左桌或右桌')
        self.side = side
        db.install(JOINT_DESK_SCHEMA)

    # ---------- 教室台投递 ----------

    def receive_delivery(self, document):
        fields(document, ('issue', 'desk', 'side', 'peer'))
        issue_raw = document['issue']
        fields(issue_raw, ('id', 'session', 'window', 'proof', 'pairs'))
        issue_id = text(issue_raw['id'], '联裁发行号')
        session = text(issue_raw['session'], '课次')
        window = text(issue_raw['window'], '拼窗')
        proof = text(issue_raw['proof'], '冻结稿号')
        raw_pairs = issue_raw['pairs']
        require(isinstance(raw_pairs, list) and len(raw_pairs) == 2,
                400, 'invalid_joint_issue', '联裁候选须为恰好两对')
        pairs = []
        for pair in raw_pairs:
            require(isinstance(pair, list) and len(pair) == 2,
                    400, 'invalid_joint_issue', '每对须是两条裁口组成的整对')
            pairs.append([text(pair[0], '左裁口'), text(pair[1], '右裁口')])
        desk = text(document['desk'], '桌次')
        side = document['side']
        require(side in ('left', 'right'), 400, 'invalid_side', '投递侧别无效')
        require((desk, side) == (self.desk, self.side), 409, 'wrong_desk', '这份联裁发行属于另一桌')
        peer = document['peer']
        fields(peer, ('desk', 'side', 'origin'))
        peer_desk = text(peer['desk'], '对桌')
        peer_side = peer['side']
        require(peer_side in ('left', 'right') and peer_side != side,
                400, 'invalid_peer', '对桌侧别无效')
        peer_origin = loopback_origin(peer['origin'])
        encoded = dump({'id': issue_id, 'session': session, 'window': window,
                        'proof': proof, 'pairs': pairs})
        with self.db.transaction(write=True) as connection:
            same_id = connection.execute(
                'SELECT * FROM joint_issues WHERE id = ?', (issue_id,)).fetchone()
            same_case = connection.execute(
                'SELECT * FROM joint_issues WHERE session = ? AND window = ?',
                (session, window)).fetchone()
            existing = same_id or same_case
            if existing is not None:
                require(existing['id'] == issue_id and existing['document'] == encoded
                        and existing['desk'] == desk and existing['side'] == side
                        and existing['peer_origin'] == peer_origin,
                        409, 'joint_delivery_conflict', '联裁发行与本桌已收记录冲突')
            else:
                connection.execute('''
                    INSERT INTO joint_issues
                        (id, session, window, proof, pairs, desk, side,
                         peer_desk, peer_side, peer_origin, document)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (issue_id, session, window, proof, dump(pairs), desk, side,
                      peer_desk, peer_side, peer_origin, encoded))
        return {'joint_id': issue_id}

    # ---------- 读取 ----------

    def has_case(self, session, window):
        with self.db.transaction() as connection:
            row = connection.execute(
                'SELECT 1 FROM joint_issues WHERE session = ? AND window = ?',
                (session, window)).fetchone()
        return row is not None

    def _issue(self, connection, session, window):
        row = connection.execute(
            'SELECT * FROM joint_issues WHERE session = ? AND window = ?',
            (session, window)).fetchone()
        require(row is not None, 404, 'unknown_case', '本桌未领取该联裁窗')
        return row

    def snapshot(self, session, window):
        with self.db.transaction() as connection:
            issue = self._issue(connection, session, window)
            approvals = [_approval_from_row(row).data() for row in connection.execute(
                'SELECT * FROM joint_approvals WHERE session = ? AND window = ? ORDER BY round',
                (session, window))]
            decisions = [_decision_from_row(row).data() for row in connection.execute(
                'SELECT * FROM joint_decisions WHERE session = ? AND window = ? ORDER BY round',
                (session, window))]
            disputes = [row['round'] for row in connection.execute(
                'SELECT round FROM joint_disputes WHERE session = ? AND window = ? ORDER BY round',
                (session, window))]
            actual_row = connection.execute(
                'SELECT document FROM joint_actuals WHERE session = ? AND window = ?',
                (session, window)).fetchone()
        return {
            'issue': {'id': issue['id'], 'proof': issue['proof'],
                      'pairs': json.loads(issue['pairs']),
                      'peer_desk': issue['peer_desk'], 'peer_side': issue['peer_side']},
            'approvals': approvals,
            'decisions': decisions,
            'disputes': disputes,
            'actual': json.loads(actual_row['document']) if actual_row else None,
        }

    def get_approval(self, approval_id):
        with self.db.transaction() as connection:
            row = connection.execute(
                'SELECT * FROM joint_approvals WHERE id = ?', (approval_id,)).fetchone()
        require(row is not None, 404, 'unknown_approval', '本桌未找到原批准号')
        return _approval_from_row(row).data()

    def get_decision(self, decision_id):
        with self.db.transaction() as connection:
            row = connection.execute(
                'SELECT * FROM joint_decisions WHERE id = ?', (decision_id,)).fetchone()
        require(row is not None, 404, 'unknown_decision', '本桌未找到共同决定号')
        return _decision_from_row(row).data()

    def get_actual_document(self, actual_id):
        with self.db.transaction() as connection:
            row = connection.execute(
                'SELECT document FROM joint_actuals WHERE id = ?', (actual_id,)).fetchone()
        require(row is not None, 404, 'unknown_joint_actual', '本桌未找到联裁实裁单')
        return json.loads(row['document'])

    # ---------- 批准 ----------

    def approve(self, data):
        fields(data, ('session', 'window', 'round', 'left', 'right'), BROWSER_MARKERS)
        session = text(data['session'], '课次')
        window = text(data['window'], '拼窗')
        round_number = parse_round(data['round'])
        pair = [text(data['left'], '左裁口'), text(data['right'], '右裁口')]
        with self.db.transaction(write=True) as connection:
            issue = self._issue(connection, session, window)
            existing_row = connection.execute('''
                SELECT * FROM joint_approvals WHERE session = ? AND window = ? AND round = ?
            ''', (session, window, round_number)).fetchone()
            if existing_row is not None:
                existing = _approval_from_row(existing_row)
                require(existing.pair == pair, 409, 'approval_conflict',
                        '同轮已批准另一整对，不能改参重领')
                return {'approval': existing.data()}
            pairs = json.loads(issue['pairs'])
            require(pair in pairs, 400, 'unknown_pair', '只能批准发行列出的整对候选')
            if round_number == 2:
                dispute = connection.execute('''
                    SELECT 1 FROM joint_disputes
                    WHERE session = ? AND window = ? AND round = 1
                ''', (session, window)).fetchone()
                require(dispute is not None, 409, 'second_round_locked',
                        '只有首轮取得正式分歧结论后才能重选一次')
            approval = JointApproval('approval-' + uuid4().hex, session, window, issue['id'],
                                     round_number, self.desk, self.side, pair)
            connection.execute('''
                INSERT INTO joint_approvals
                    (id, issue_id, session, window, round, desk, side, pair, document)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (approval.id, approval.issue_id, session, window, round_number,
                  self.desk, self.side, dump(pair), dump(approval.data())))
        return {'approval': approval.data()}

    # ---------- 核对 ----------

    def _finished_check(self, connection, session, window, round_number):
        decision_row = connection.execute('''
            SELECT * FROM joint_decisions WHERE session = ? AND window = ? AND round = ?
        ''', (session, window, round_number)).fetchone()
        if decision_row is not None:
            decision = _decision_from_row(decision_row)
            return {'status': 'decided', 'round': round_number, 'decision': decision.data()}
        dispute_row = connection.execute('''
            SELECT 1 FROM joint_disputes WHERE session = ? AND window = ? AND round = ?
        ''', (session, window, round_number)).fetchone()
        if dispute_row is not None:
            return {'status': 'disputed', 'round': round_number}
        return None

    def check(self, data):
        fields(data, ('session', 'window', 'round', 'peer_approval_id'), BROWSER_MARKERS)
        session = text(data['session'], '课次')
        window = text(data['window'], '拼窗')
        round_number = parse_round(data['round'])
        peer_approval_id = text(data['peer_approval_id'], '对桌批准号')

        with self.db.transaction() as connection:
            issue = self._issue(connection, session, window)
            finished = self._finished_check(connection, session, window, round_number)
            if finished is not None:
                return finished
            own_row = connection.execute('''
                SELECT * FROM joint_approvals WHERE session = ? AND window = ? AND round = ?
            ''', (session, window, round_number)).fetchone()
            require(own_row is not None, 409, 'approval_required', '本桌须先完成该轮正式批准才能核对')
            own = _approval_from_row(own_row)
            peer_origin = issue['peer_origin']
            peer_desk = issue['peer_desk']

        read_error = None
        peer = None
        try:
            document = remote_json(peer_origin, url('/joint_approval', id=peer_approval_id))
            require(isinstance(document, dict) and document.get('id') == peer_approval_id,
                    409, 'bad_peer_approval', '对桌批准号身份不符')
            peer = JointApproval(
                document['id'], text(document.get('session'), '课次'),
                text(document.get('window'), '拼窗'), text(document.get('issue_id'), '发行号'),
                document.get('round'), text(document.get('desk'), '桌次'),
                text(document.get('side'), '侧别'), document.get('pair'))
            require(type(peer.round) is int and peer.round == round_number,
                    409, 'peer_round_mismatch', '对桌批准不是同轮批准')
            require(isinstance(peer.pair, list) and len(peer.pair) == 2
                    and all(isinstance(edge, str) for edge in peer.pair),
                    409, 'bad_peer_approval', '对桌批准的整对无效')
            require((peer.session, peer.window, peer.issue_id, peer.desk, peer.side)
                    == (session, window, own.issue_id, peer_desk,
                        'right' if self.side == 'left' else 'left'),
                    409, 'peer_scope_mismatch', '对桌批准不属于同一联裁发行')
        except Problem as exc:
            peer = None
            read_error = {'status': exc.status, 'error': exc.code, 'message': str(exc)}
        except OSError as exc:
            peer = None
            read_error = {'error': 'peer_unavailable', 'message': str(exc)}

        if peer is None:
            # 对桌暂不可达或尚查不到同发行同轮批准：继续待核，绝不记为分歧。
            return {'status': 'pending', 'round': round_number, 'read_error': read_error}

        with self.db.transaction(write=True) as connection:
            finished = self._finished_check(connection, session, window, round_number)
            if finished is not None:
                return finished
            if own.pair == peer.pair:
                decision_id = decision_identifier(own.issue_id, round_number, own.pair)
                decision = JointDecision(decision_id, session, window, own.issue_id,
                                         round_number, own.pair)
                connection.execute('''
                    INSERT OR IGNORE INTO joint_decisions
                        (id, issue_id, session, window, round, pair, document)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (decision.id, decision.issue_id, session, window, round_number,
                      dump(decision.pair), dump(decision.data())))
                return {'status': 'decided', 'round': round_number, 'decision': decision.data()}
            connection.execute('''
                INSERT OR IGNORE INTO joint_disputes
                    (issue_id, session, window, round, document)
                VALUES (?, ?, ?, ?, ?)
            ''', (own.issue_id, session, window, round_number,
                  dump({'status': 'disputed', 'round': round_number,
                        'own': own.data(), 'peer': peer.data()})))
            return {'status': 'disputed', 'round': round_number}

    # ---------- 本侧实裁 ----------

    def cut(self, data):
        # round 可省略时由决定补全；缺少决定号按“未取得本桌决定”返回 409。
        fields(data, ('session', 'window', 'choice'),
               ('round', 'decision_id', *BROWSER_MARKERS))
        session = text(data['session'], '课次')
        window = text(data['window'], '拼窗')
        choice = text(data['choice'], '本侧裁口')
        raw_decision = data.get('decision_id')
        require(isinstance(raw_decision, str) and raw_decision.strip(),
                409, 'decision_required', '本桌尚未取得共同决定，不能实裁')
        decision_id = text(raw_decision, '决定号')
        submitted_round = None
        if data.get('round') is not None:
            submitted_round = parse_round(data['round'])

        with self.db.transaction(write=True) as connection:
            decision_row = connection.execute(
                'SELECT * FROM joint_decisions WHERE id = ?', (decision_id,)).fetchone()
            require(decision_row is not None, 409, 'decision_required',
                    '本桌尚未取得该共同决定，不能实裁')
            decision = _decision_from_row(decision_row)
            require((decision.session, decision.window) == (session, window),
                    409, 'wrong_window', '决定不属于本拼窗，不能挪用到错窗实裁')
            if submitted_round is not None:
                require(decision.round == submitted_round, 409, 'stale_round',
                        '旧轮参数不能用于本轮实裁')
            issue = self._issue(connection, session, window)
            require(decision.issue_id == issue['id'], 409, 'wrong_issue',
                    '决定与本桌联裁发行不符')
            expected_choice = decision.pair[0 if self.side == 'left' else 1]
            require(choice == expected_choice, 409, 'wrong_choice',
                    '只能实裁决定整对中本侧的原裁口')

            existing_row = connection.execute(
                'SELECT document FROM joint_actuals WHERE session = ? AND window = ?',
                (session, window)).fetchone()
            if existing_row is not None:
                existing = json.loads(existing_row['document'])
                same_operation = all(
                    existing.get(key) == value for key, value in (
                        ('round', decision.round), ('decision_id', decision_id),
                        ('choice', choice), ('issue_id', issue['id']),
                        ('pair', decision.pair), ('side', self.side), ('desk', self.desk)))
                require(same_operation, 409, 'already_cut', '本桌该窗已有另一张正式实裁单')
                return existing

            actual = JointActual('actual-' + uuid4().hex, session, window, self.desk,
                                 self.side, issue['proof'], issue['id'], decision.round,
                                 decision.id, decision.pair, choice)
            connection.execute('''
                INSERT INTO joint_actuals (id, session, window, desk, side, document)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (actual.id, session, window, self.desk, self.side, dump(actual.data())))
        return actual.data()
