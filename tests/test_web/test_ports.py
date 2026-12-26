"""工作台挑端口：浏览器不肯开的不交出去，没交出去的不留着，几次都不行就明说。只占回环上系统现给的端口。"""

from __future__ import annotations

import socketserver
import threading
import unittest
from unittest import mock

from tests.helpers import make_temp_dir, rmtree_safe
from xinyiju import ports, workbench


class TestPorts(unittest.TestCase):
    def setUp(self) -> None:
        root = make_temp_dir("ports_")
        self.addCleanup(rmtree_safe, root)
        self.desk = workbench.Desk(workbench.Shelf(root / "书架"))
        self.taken: list = []  # 每一次分到的那个插口

    def handing_out(self, *numbers: int):
        """系统头几次给的是这些号，以后照平常。真占的是别的端口，免得和同时跑着的测试抢 1720。"""
        real, left = socketserver.TCPServer.server_bind, list(numbers)

        def bind(server) -> None:
            real(server)
            self.taken.append(server.socket)
            if left:
                server.server_address = ("127.0.0.1", left.pop(0))

        return mock.patch.object(socketserver.TCPServer, "server_bind", bind)

    def test_a_forbidden_port_is_given_back_and_another_is_taken(self) -> None:
        with self.handing_out(1720, 6000):
            server = workbench.Server(self.desk)
        self.addCleanup(server.server_close)
        self.assertEqual([s.fileno() == -1 for s in self.taken], [True, True, False])  # 前两个放掉了，只留交出去的
        self.assertEqual((server.host, server.server_address), (f"127.0.0.1:{server.socket.getsockname()[1]}", server.socket.getsockname()))
        self.assertNotIn(server.server_address[1], ports.FORBIDDEN)

    def test_it_gives_up_in_words_and_leaves_nothing_listening(self) -> None:
        said: list[str] = []
        with self.handing_out(*[1720] * 100):
            code = workbench.run(self.desk.shelf.root, said.append, desktop=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(said, [ports.NO_PORT])  # 外壳等的那一行没有打出来
        self.assertEqual(len(self.taken), 20)
        self.assertEqual({s.fileno() for s in self.taken}, {-1})
        self.assertIn("再试一次", ports.NO_PORT)

    def test_many_at_once_each_get_their_own(self) -> None:
        servers: list = []
        with self.handing_out(1720, 1723, 5060, 6667):
            starting = [threading.Thread(target=lambda: servers.append(workbench.Server(self.desk))) for _ in range(8)]
            for one in starting:
                one.start()
            for one in starting:
                one.join(20)
        for one in servers:
            self.addCleanup(one.server_close)
        found = {s.server_address for s in servers}
        self.assertEqual((len(servers), len(found), {host for host, _ in found}), (8, 8, {"127.0.0.1"}))
        self.assertFalse({port for _, port in found} & ports.FORBIDDEN)
        self.assertEqual(sum(s.fileno() != -1 for s in self.taken), 8)

    def test_the_list_is_the_one_edge_gave(self) -> None:
        self.assertEqual(len(ports.FORBIDDEN), 80)
        self.assertLessEqual({1, 22, 1719, 1720, 1723, 2049, 5060, 6000, 6665, 6669, 6697, 10080}, ports.FORBIDDEN)
        self.assertFalse({80, 443, 1721, 8080, 49152} & ports.FORBIDDEN)


if __name__ == "__main__":
    unittest.main()
