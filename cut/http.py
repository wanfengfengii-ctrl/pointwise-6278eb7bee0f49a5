import argparse

from cut.intake import DeskStore
from cut.joint import JointDesk
from cut.joint_page import joint_page, joint_result_page
from cut.receipts import read_receipt
from cut.workbench import choose, cut_page, show_outcome
from paper_core import Database, Problem, fields, page, scope, serve, text


def make_desk_server(db_path, desk, side, port=0):
    store = DeskStore(Database(db_path), desk, side)
    joints = JointDesk(store.db, store.desk, store.side)

    def dispatch(method, path, data, browser):
        if (method, path) == ('GET', '/'):
            return 200, page(f'{desk}裁切工作台', '<p>请从教室台的领页结果打开本桌拼窗。</p>')
        if (method, path) == ('POST', '/grants'):
            return 200, store.receive_grant(data)
        if (method, path) == ('POST', '/joint_delivery'):
            return 200, joints.receive_delivery(data)
        if (method, path) == ('GET', '/cut_page'):
            fields(data, ('session', 'window'))
            session, window = scope(data)
            if joints.has_case(session, window):
                snapshot = joints.snapshot(session, window)
                return 200, joint_page(session, window, store.desk, store.side, snapshot)
            return 200, cut_page(store, session, window)
        if (method, path) == ('POST', '/choose'):
            result = choose(store, data)
            return 200, show_outcome(result) if browser else result.data()
        if (method, path) == ('POST', '/joint_approve'):
            result = joints.approve(data)
            if browser:
                approval = result['approval']
                return 200, joint_result_page('联裁批准结果', result,
                                              approval['session'], approval['window'])
            return 200, result
        if (method, path) == ('POST', '/joint_check'):
            result = joints.check(data)
            if browser:
                return 200, joint_result_page('联裁核对结果', result,
                                               text(data.get('session'), '课次'),
                                               text(data.get('window'), '拼窗'))
            return 200, result
        if (method, path) == ('POST', '/joint_cut'):
            result = joints.cut(data)
            if browser:
                return 200, joint_result_page('联裁实裁单', result,
                                               result['session'], result['window'])
            return 200, result
        if (method, path) == ('GET', '/joint_approval'):
            approval_id = text(data.get('id'), '批准号')
            return 200, joints.get_approval(approval_id)
        if (method, path) == ('GET', '/joint_decision'):
            decision_id = text(data.get('id'), '决定号')
            return 200, joints.get_decision(decision_id)
        if (method, path) == ('GET', '/receipt'):
            receipt_id = text(data.get('id'), '回报号')
            with store.db.transaction() as connection:
                try:
                    return 200, read_receipt(connection, receipt_id).data()
                except Problem as exc:
                    if exc.code != 'unknown_receipt':
                        raise
            return 200, joints.get_actual_document(receipt_id)
        raise Problem(404, 'unknown_route', '工作台无此入口')

    return serve(port, dispatch)


def main():
    parser = argparse.ArgumentParser(description='启动纸艺裁切工作台')
    parser.add_argument('--db', required=True)
    parser.add_argument('--desk', required=True)
    parser.add_argument('--side', choices=('left', 'right'), required=True)
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    with make_desk_server(args.db, args.desk, args.side, args.port) as server:
        print(f'http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
