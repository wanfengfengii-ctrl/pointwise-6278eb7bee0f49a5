"""联裁窗的验收：两张正式实裁单必须归属于同一共同决定。"""
from joint.book import load_joint_actual
from join.archive import seal_joint_assembly
from paper_core import require


def assemble_joint(connection, proofs, window, joint, left_id, right_id):
    actuals = {}
    for side, actual_id in (('left', left_id), ('right', right_id)):
        actual = load_joint_actual(connection, actual_id)
        require(actual is not None, 404, 'missing_actual', '未收到指定联裁实裁单')
        require((actual.session, actual.window) == (window.session, window.window),
                409, 'wrong_actual_scope', '联裁实裁单不属于本拼窗')
        require(actual.side == side and actual.desk == window.desks[side],
                409, 'wrong_actual_scope', '联裁实裁单的桌次或侧别与验收位置不符')
        require(actual.proof == window.proof and actual.issue_id == joint.id,
                409, 'wrong_actual_scope', '联裁实裁单的冻结稿或发行号不符')
        actuals[side] = actual
    left, right = actuals['left'], actuals['right']
    require(left.decision_id == right.decision_id,
            409, 'decision_mismatch', '两张实裁单不归属同一共同决定，不能落刀验收')
    require(left.round == right.round and left.pair == right.pair,
            409, 'decision_mismatch', '两张实裁单的轮次或整对不一致')
    pair = left.pair
    require(pair == right.pair and pair in joint.pairs,
            409, 'wrong_joint_pair', '实裁整对不在联裁发行候选内')
    require(left.choice == pair[0] and right.choice == pair[1],
            409, 'wrong_actual_scope', '两张实裁单的本侧裁口与整对不符')
    proof = proofs.read_frozen(connection, window.proof)
    require(proof.table.allows(pair[0], pair[1]),
            409, 'incompatible_pair', '整对在该冻结稿上不相容')
    return seal_joint_assembly(connection, window, left.decision_id, pair, left, right)
