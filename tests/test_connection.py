import unittest
from unittest.mock import patch

from yunxiao_core.connection import connect, write_lock


class FakeApi:
    def __init__(self, api_call, get_item, identity, link, done_name="已完成", relations=None):
        self.api_call, self.get_item = api_call, get_item
        self.identity, self.link = identity, link
        self.done_name, self.relations = done_name, relations


class TestConnection(unittest.TestCase):
    @patch("yunxiao_core.connection.Ledger", side_effect=FakeApi)
    @patch("yunxiao_core.connection.Base", side_effect=FakeApi)
    @patch("yunxiao_core.connection.lock", return_value="LOCK")
    @patch("yunxiao_core.connection.relation_ids", return_value=["r1"])
    @patch("yunxiao_core.connection.url", return_value="https://u/1")
    @patch("yunxiao_core.connection.current_user", return_value="u1")
    @patch("yunxiao_core.connection.call", return_value="ok")
    @patch("yunxiao_core.connection.get", side_effect=[{"v": 1}, {"v": 2}])
    @patch("yunxiao_core.connection.resolve", return_value={"id": "ID-1"})
    @patch("yunxiao_core.connection.parse", return_value=("REF", "ORG-1", "P1", None))
    def test_connect_and_write_lock(self, p, r, g, c, cu, u, rel, lk, base, ledger):
        cid, api = connect("REF", "ORG-1", "P1")
        self.assertEqual((cid, api.organization_id, api.done_name), ("ID-1", "ORG-1", "已完成"))
        ledger.assert_called_once()
        base.assert_not_called()
        self.assertEqual((api.get_item("K"), api.get_item("K")), ({"v": 1}, {"v": 2}))
        self.assertEqual(g.call_count, 2)
        api.api_call("update-workitem", "a")
        api.api_call("list-workitems", "b")
        c.assert_any_call("update-workitem", "a", organization_id="ORG-1", allow_empty=True)
        c.assert_any_call("list-workitems", "b", organization_id="ORG-1", allow_empty=False)
        self.assertEqual((api.identity(), api.link({"id": "ID-1"}), api.relations("K", "sub")), ("u1", "https://u/1", ["r1"]))
        cu.assert_called_once_with("ORG-1")
        rel.assert_called_once_with("K", "ORG-1", "sub")
        self.assertEqual(write_lock(api, cid), "LOCK")
        lk.assert_called_once_with("item-ID-1", "ORG-1")
        _, api2 = connect("REF", done_name="已关闭")
        self.assertEqual(api2.done_name, "已关闭")
        base.assert_called_once()


if __name__ == "__main__":
    unittest.main()
