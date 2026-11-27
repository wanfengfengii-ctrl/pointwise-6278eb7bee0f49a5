"""教室台侧的联裁发行与联裁实裁收件存储。"""
import json
from dataclasses import asdict, dataclass
from uuid import uuid4

from cut.joint import JointActual
from lesson.desks import desk_side
from paper_core import dump, require, text


JOINT_BOOK_SCHEMA = '''
    CREATE TABLE IF NOT EXISTS joint_issues (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, window TEXT NOT NULL,
        proof TEXT NOT NULL, pairs TEXT NOT NULL, document TEXT NOT NULL,
        UNIQUE (session, window),
        FOREIGN KEY (session, window) REFERENCES windows(session, window)
    );
    CREATE TABLE IF NOT EXISTS joint_actuals (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, window TEXT NOT NULL,
        desk TEXT NOT NULL, side TEXT NOT NULL, decision_id TEXT NOT NULL,
        document TEXT NOT NULL, UNIQUE (session, window, side),
        FOREIGN KEY (session, window) REFERENCES windows(session, window)
    );
'''


@dataclass(frozen=True)
class JointIssue:
    id: str
    session: str
    window: str
    proof: str
    pairs: list

    def data(self):
        return asdict(self)


class JointBook:
    def __init__(self, db):
        self.db = db
        db.install(JOINT_BOOK_SCHEMA)


def parse_joint_pairs(proof, raw_pairs):
    require(isinstance(raw_pairs, list) and len(raw_pairs) == 2,
            400, 'invalid_pairs', '联裁须预发恰好两对候选')
    left_labels = proof.pattern.labels('left')
    right_labels = proof.pattern.labels('right')
    pairs = []
    used_left = set()
    used_right = set()
    for raw_pair in raw_pairs:
        require(isinstance(raw_pair, list) and len(raw_pair) == 2,
                400, 'invalid_pair', '每对须依次提供左、右裁口')
        left = text(raw_pair[0], '左裁口')
        right = text(raw_pair[1], '右裁口')
        require(left in left_labels and right in right_labels,
                400, 'unknown_choice', '联裁配对引用了未知或错侧裁口')
        require(proof.table.allows(left, right),
                409, 'pair_not_triable', '每对都必须是冻结稿试拼表内的合法整对')
        require(left not in used_left and right not in used_right,
                409, 'shared_cut', '两对候选不能共用任一侧的同一裁口')
        used_left.add(left)
        used_right.add(right)
        pairs.append([left, right])
    return pairs


def create_joint_issue(connection, window, proof, raw_pairs):
    session, name = window.session, window.window
    existing = get_joint_issue(connection, session, name)
    pairs = parse_joint_pairs(proof, raw_pairs)
    if existing is not None:
        require(existing.pairs == pairs and existing.proof == proof.id,
                409, 'joint_issue_conflict', '该窗已用不同的联裁两对预发')
        return existing
    issue = JointIssue('joint-issue-' + uuid4().hex,
                       session, name, proof.id, pairs)
    connection.execute('INSERT INTO joint_issues VALUES (?, ?, ?, ?, ?, ?)',
                       (issue.id, session, name, proof.id, dump(pairs), dump(issue.data())))
    return issue


def get_joint_issue(connection, session, window):
    row = connection.execute(
        'SELECT document FROM joint_issues WHERE session = ? AND window = ?',
        (session, window)).fetchone()
    return JointIssue(**json.loads(row['document'])) if row is not None else None


def find_joint_issue(connection, issue_id):
    row = connection.execute(
        'SELECT document FROM joint_issues WHERE id = ?', (issue_id,)).fetchone()
    return JointIssue(**json.loads(row['document'])) if row is not None else None


def accept_joint_actual(connection, joint, desk, document):
    """核对桌端正式联裁实裁单并收入教室台；同号同文复领，冲突拒绝。"""
    side = desk_side(connection, joint.session, desk)
    actual = JointActual.from_data(document)
    require((actual.session, actual.window, actual.desk, actual.side, actual.proof)
            == (joint.session, joint.window, desk, side, joint.proof),
            409, 'wrong_joint_receipt_scope', '联裁实裁单不属于指定拼窗、桌次和冻结稿')
    require(actual.issue_id == joint.id,
            409, 'wrong_joint_issue', '联裁实裁单不属于该次联裁发行')
    require(actual.pair in joint.pairs,
            409, 'wrong_joint_pair', '联裁实裁单的整对不在发行候选内')
    expected_choice = actual.pair[0 if side == 'left' else 1]
    require(actual.choice == expected_choice,
            409, 'wrong_joint_side_choice', '实裁裁口与整对的本侧裁口不符')

    encoded = dump(actual.data())
    same_id = connection.execute(
        'SELECT document FROM joint_actuals WHERE id = ?', (actual.id,)).fetchone()
    if same_id is not None:
        require(same_id['document'] == encoded, 409, 'receipt_conflict', '实裁单号已有异内容')
        return actual
    same_side = connection.execute('''
        SELECT id, document FROM joint_actuals
        WHERE session = ? AND window = ? AND side = ?
    ''', (joint.session, joint.window, side)).fetchone()
    require(same_side is None, 409, 'actual_conflict', '本窗该侧已收另一张联裁实裁单')
    connection.execute('INSERT INTO joint_actuals VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (actual.id, joint.session, joint.window, desk, side,
                        actual.decision_id, encoded))
    return actual


def load_joint_actual(connection, actual_id):
    row = connection.execute(
        'SELECT document FROM joint_actuals WHERE id = ?', (actual_id,)).fetchone()
    return JointActual.from_data(json.loads(row['document'])) if row is not None else None
