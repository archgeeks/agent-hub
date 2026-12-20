"""最小 WebSocket 客户端（RFC 6455，只用标准库）：中台主动连远程中继用。只发带掩码的帧，收帧时自动回 pong。"""
import base64
import hashlib
import os
import select
import socket
import ssl
import struct
import threading
import time
from urllib.parse import urlparse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class Closed(Exception):
    pass


def _mask(data, mask):
    if not data:
        return b""
    m = (mask * (len(data) // 4 + 1))[:len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(len(data), "big")


class WS:
    def __init__(self, url, headers=None, timeout=15):
        u = urlparse(url)
        secure = u.scheme in ("wss", "https")
        port = u.port or (443 if secure else 80)
        sock = socket.create_connection((u.hostname, port), timeout=timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)          # 终端按键这类小消息马上发，不攒
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPALIVE", getattr(socket, "TCP_KEEPIDLE", 0x10)), 20)
        except OSError:
            pass                                    # 只是辅助手段，系统不支持就算了
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        self.sock, self.buf, self.wlock = sock, bytearray(), threading.Lock()
        # 一个线程收、别的线程发，用的是同一条 TLS 连接。OpenSSL 的一条连接不能同时读写：会踩乱彼此的状态，冒出假的
        # BlockingIOError（2026-12-20 复现：4 条连接 12 秒 86 次；12-07 起线上 15 次「断线」是它，传大文件时最容易中）。
        # 所以：套接字不阻塞，每次读写都拿着 io 锁，等数据时不拿锁。
        self.io, self.timeout = threading.Lock(), timeout
        sock.settimeout(0)
        self.tx_at = 0                              # 大块内容最近一次还在往外走的时间
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        host = u.hostname + (f":{u.port}" if u.port else "")
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", "User-Agent: AgentHub-Mac/1"]
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        self._tx(("\r\n".join(lines) + "\r\n\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            chunk = self._rx(4096)
            if not chunk or len(self.buf) > 65536:
                raise Closed("握手时断开")
            self.buf += chunk
        head, _, rest = bytes(self.buf).partition(b"\r\n\r\n")
        self.buf = bytearray(rest)
        status = head.split(b"\r\n")[0].decode(errors="replace")
        if status.split(" ")[1:2] != ["101"]:
            raise Closed(f"握手失败：{status}")
        hdrs = {}
        for line in head.split(b"\r\n")[1:]:
            k, _, v = line.partition(b":")
            hdrs[k.strip().lower()] = v.strip().decode(errors="replace")
        want = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if hdrs.get(b"sec-websocket-accept") != want:
            raise Closed("握手校验失败")

    def settimeout(self, t):
        self.timeout = t

    def _io(self, op, write):
        """做一次读 / 写；现在做不了就等（不拿锁），最多等 timeout 秒。"""
        end = None if self.timeout is None else time.monotonic() + self.timeout
        while True:
            with self.io:
                try:
                    return op()
                except ssl.SSLWantReadError:
                    r, w = [self.sock], []
                except ssl.SSLWantWriteError:
                    r, w = [], [self.sock]
                except (BlockingIOError, InterruptedError):
                    r, w = ([], [self.sock]) if write else ([self.sock], [])
            left = None if end is None else end - time.monotonic()
            if left is not None and left <= 0:
                raise socket.timeout("timed out")
            try:
                # 最多等 1 秒就再试一次：要等的那点数据可能刚好被另一个方向的操作顺手读进了 TLS 缓冲，套接字上就看不到了
                select.select(r, w, [], 1.0 if left is None else min(1.0, left))
            except ValueError:                          # 套接字已经关了（编号 -1）
                raise Closed("连接关了") from None

    def _rx(self, n):
        return self._io(lambda: self.sock.recv(n), False)

    def _tx(self, data):
        mv = memoryview(data)
        while mv:
            mv = mv[self._io(lambda: self.sock.send(mv), True):]

    def _exact(self, n):
        while len(self.buf) < n:
            try:
                chunk = self._rx(max(65536, n - len(self.buf)))
            except socket.timeout:
                t = self.timeout
                if t and time.time() - self.tx_at < t:      # 正在发大块内容、还在走：对方的 pong 排在后面，不算断
                    continue
                raise
            if not chunk:
                raise Closed("连接断了")
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def send(self, data, opcode=None):
        if isinstance(data, str):
            data, op = data.encode(), opcode or 1
        else:
            op = opcode or 2
        n = len(data)
        if n < 126:
            head = bytes([0x80 | op, 0x80 | n])
        elif n < 65536:
            head = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
        else:
            head = bytes([0x80 | op, 0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        out = memoryview(head + mask + _mask(bytes(data), mask))
        with self.wlock:
            try:
                if len(out) <= 65536:
                    return self._tx(out)
                for o in range(0, len(out), 65536):
                    self._tx(out[o:o + 65536])
                    self.tx_at = time.time()
            except OSError:                         # 一帧只发出去一半，后面的全会错位：这条连接不能再用，断开让读线程去重连
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except (OSError, ValueError):
                    pass
                raise

    def recv(self):
        """返回 (opcode, 内容)：1 文本、2 二进制。对方关闭抛 Closed。"""
        op0, parts = None, []
        while True:
            b1, b2 = self._exact(2)
            fin, op, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            mask = self._exact(4) if b2 & 0x80 else None
            data = self._exact(n) if n else b""
            if mask:
                data = _mask(data, mask)
            if op == 8:
                try:
                    self.send(data[:2], 8)
                except OSError:
                    pass
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                raise Closed(f"对方关闭 {code} {data[2:].decode(errors='replace')}")
            if op == 9:
                self.send(data, 10)
                continue
            if op == 10:
                continue
            if op in (1, 2):
                op0, parts = op, [data]
            else:
                parts.append(data)
            if fin:
                return op0, b"".join(parts)

    def close(self):
        try:
            self.send(struct.pack(">H", 1000), 8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def cut(self):
        """从别的线程断开：只断不关，正在 recv 的线程醒来抛异常，由它自己 close()。
        直接 close() 叫不醒它（2026-12-16：关掉远程再打开，要等心跳超时才重连）。"""
        try:
            self.send(struct.pack(">H", 1000), 8)
        except OSError:
            pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass
