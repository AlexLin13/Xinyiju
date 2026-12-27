"""工作台在本机开哪个端口：系统现给，浏览器不肯开的不要。

浏览器禁着一批老协议的端口，网址落在上面就只给一张 ERR_UNSAFE_PORT 的错误页。系统分端口不管这个，
有的电脑又把可分的范围放得很低，真分到过 1720。所以在说出网址以前先挑掉。
"""

from __future__ import annotations

import socket
from http.server import ThreadingHTTPServer

# Chromium 的 kRestrictedPorts（net/base/port_util.cc），一共 80 个。
# 2026-12-26 拿本机的 Edge 159.0.4402.78 把 1 到 65535 逐个问过，报 ERR_UNSAFE_PORT 的正好是这些。
FORBIDDEN = frozenset((
    1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
    101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179,
    389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995,
    1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6697, 10080))
TRIES = 20
NO_PORT = "这台电脑暂时没有浏览器可用的端口，工作台没有打开。书和费用记录都没有改动。请再试一次；仍然不行的，重启电脑以后再开。"


class NoPort(RuntimeError):
    """几次都没有拿到能用的端口。话是说给读者听的。"""


class LoopbackServer(ThreadingHTTPServer):
    """只听 127.0.0.1。挑好端口才开始听，没挑中的一个也不留。"""

    allow_reuse_address = False
    request_queue_size = 128  # 默认只排 5 个：选页一屏几十张小图同时来取，塞满就拒连接，页面上缺图缺数

    def server_bind(self) -> None:
        passed: list[socket.socket] = []  # 先占着不放，免得下一次又给同一个
        try:
            for _ in range(TRIES):
                super().server_bind()
                if self.server_address[1] not in FORBIDDEN:
                    return
                passed.append(self.socket)
                self.socket, self.server_address = socket.socket(self.address_family, self.socket_type), ("127.0.0.1", 0)
            raise NoPort(NO_PORT)
        except OSError as exc:
            raise NoPort(NO_PORT) from exc
        finally:
            for one in passed:
                one.close()
