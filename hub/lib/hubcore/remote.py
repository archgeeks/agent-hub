"""遥控终端里的 agent（第 1 步：本机）。

`hub run <agent> [参数…]`：在一个新 pty 里运行官方 CLI，输入输出原样转给当前终端——用起来和直接运行一样；
另开一个本机 Unix socket（目录 700、文件 600），中台从这里把你亲手输入、点选的文字和按键送进去。
登记文件 `~/.agents/hub/run/<包装 pid>.json` 记 agent、外层 tty（Terminal 标签）、内层 tty（agent 实际所在）
和 socket；在线面板靠它把 agent 对回 Terminal 标签。

不挡路：输入或输出不是终端（管道、脚本调用）、已经在包装里、或包装起不来，都直接 exec 官方 CLI。
网页终端（第 2 步）：包装记住最近的输出，`attach` 接上的客户端先收到回放、再实时收输出，能送键盘输入；
窄屏（手机）可以临时把终端改窄，本机一动键盘或改窗口就让回本机的大小。本机中台的简易面板仍用
Terminal.app 的 `contents of tab` 读屏（见 live.System.screen）。
已知限制：包装里 Ctrl+Z 挂起不起作用（agent 在包装开的新会话里，系统会丢掉它给自己的挂起信号）。

边界：只转发用户亲手输入、点选的内容；中台不自动回答、不自动批准（见 references/设计与决定.md）。
"""
import fcntl
import json
import os
import pty
import queue
import select
import signal
import socket
import struct
import sys
import termios
import threading
import time
import tty
from pathlib import Path

from . import config

RUN_DIR = config.HUB_HOME / "run"
AGENT = {"claude": "claude", "codex": "codex", "agy": "antigravity"}      # 命令名 → agent
KEYS = {"enter": b"\r", "esc": b"\x1b", "up": b"\x1b[A", "down": b"\x1b[B", "left": b"\x1b[D", "right": b"\x1b[C",
        "tab": b"\t", "shift-tab": b"\x1b[Z", "backspace": b"\x7f", "space": b" ",
        **{str(i): str(i).encode() for i in range(10)}}
KEYS_MAX = 20
TEXT_MAX = 20000
KEY_GAP = 0.08          # 连按几个键之间停一下：一次读到好几个键，TUI 可能当成一个组合键
SUBMIT_GAP = 0.2        # 文字送完到回车之间停一下
PASTE_ON, PASTE_OFF = b"\x1b[?2004h", b"\x1b[?2004l"
PASTE_START, PASTE_END = b"\x1b[200~", b"\x1b[201~"
PROTO = 2                 # 包装协议版本：2 = 能接网页终端（attach）；第 1 步的旧包装登记里没有这一项
BUF_MAX = 512 * 1024      # 记住最近这么多输出
REPLAY = 128 * 1024       # 网页终端接上时先回放这么多（随后再逼 agent 重画一次）


def send_frame(sock, typ, payload=b""):
    """接上之后两边用的帧：类型 1 字节 | 长度 4 字节 | 内容。
    包装 → 客户端：O 输出、Z 大小（JSON）、X 退出；客户端 → 包装：I 输入、R 改大小（JSON，null = 让回本机）、D 断开。"""
    sock.sendall(typ + struct.pack(">I", len(payload)) + payload)


def _read_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def recv_frame(sock):
    head = _read_exact(sock, 5)
    n = struct.unpack(">I", head[1:])[0]
    if n > 8 * 1024 * 1024:
        raise ValueError("帧太大")
    return head[:1], _read_exact(sock, n) if n else b""


class _Sub:
    """一个接上的网页终端：单独的发送线程 + 有限队列，慢了就断开它，绝不拖住本机终端。"""

    def __init__(self, sock):
        self.sock, self.q, self.alive = sock, queue.Queue(maxsize=2048), True
        threading.Thread(target=self._run, daemon=True).start()

    def put(self, typ, payload=b""):
        if not self.alive:
            return
        try:
            self.q.put_nowait((typ, payload))
        except queue.Full:
            self.close()

    def _run(self):
        while self.alive:
            typ, payload = self.q.get()
            if typ is None:
                break
            try:
                send_frame(self.sock, typ, payload)
            except OSError:
                break
        self.close()

    def close(self):
        if self.alive:
            self.alive = False
            try:
                self.q.put_nowait((None, None))
            except queue.Full:
                pass
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def clean_text(text):
    """只留可见字符、换行和制表符：防止文字里夹带 Esc 序列（比如提前结束粘贴）。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c in "\n\t" or (ord(c) >= 0x20 and ord(c) != 0x7f))


def encode_text(text, paste):
    """一行：照打字送；多行：程序开了括号粘贴就包成一次粘贴（不会每行都提交），没开就把换行换成空格。"""
    text = clean_text(text)
    if "\n" not in text:
        return text.encode()
    if paste:
        return PASTE_START + text.encode() + PASTE_END
    return text.replace("\n", " ").encode()


def _write_all(fd, data):
    while data:
        n = os.write(fd, data)
        data = data[n:]


def _direct(argv):
    try:
        os.execvp(argv[0], argv)
    except OSError as e:
        sys.stderr.write(f"hub run: 启动不了 {argv[0]}（{e.strerror}）\n")
    sys.exit(127)


def run(argv):
    """hub run 入口：不返回（exec 官方 CLI，或包装跑完后带着它的退出码退出）。"""
    if not argv:
        sys.stderr.write("用法：hub run <claude|codex|agy> [参数…]\n")
        sys.exit(2)
    if os.environ.get("HUB_RUN") or not (os.isatty(0) and os.isatty(1)):
        _direct(argv)
    try:
        w = Wrapper(argv)
    except Exception:
        _direct(argv)
    sys.exit(w.loop())


class Wrapper:
    def __init__(self, argv):
        self.argv = argv
        name = os.path.basename(argv[0])
        self.agent = AGENT.get(name, name)
        self.paste = False          # agent 是否开了括号粘贴（看它的输出）
        self.tail = b""
        self.wlock = threading.Lock()       # 往 agent 写：键盘和中台两路，不交错半个序列
        self.oplock = threading.Lock()      # 中台的请求一个一个来
        self.slock = threading.Lock()       # 输出记录和接上的网页终端
        self.buf = bytearray()
        self.buf_size, self.buf_cut = None, False      # buf 是在哪个大小下记的；有没有被截掉开头
        self.subs = []
        self.local = self._local_size()     # 本机终端窗口大小 (行, 列)
        self.remote = None                  # 网页终端要的大小；本机一动就让回
        self.remote_by = None
        self.winch = False
        self.outer = os.ttyname(0).replace("/dev/", "")
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(RUN_DIR, 0o700)
        me = os.getpid()
        self.sock_path = str(RUN_DIR / f"{me}.sock")
        self.reg = RUN_DIR / f"{me}.json"
        self.srv = None
        try:
            Path(self.sock_path).unlink(missing_ok=True)
            self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            old = os.umask(0o177)
            try:
                self.srv.bind(self.sock_path)
            finally:
                os.umask(old)
            self.srv.listen(8)
            self.master, slave = pty.openpty()
            self.inner = os.ttyname(slave).replace("/dev/", "")
            try:
                termios.tcsetattr(slave, termios.TCSANOW, termios.tcgetattr(0))
            except termios.error:
                pass
            self._size()
            pid = os.fork()
        except Exception:
            self._cleanup()
            raise
        if pid == 0:
            try:
                self.srv.close()
                os.close(self.master)
                os.login_tty(slave)
                os.environ["HUB_RUN"] = str(me)
                os.execvp(argv[0], argv)
            except OSError as e:
                os.write(2, f"hub run: 启动不了 {argv[0]}（{e.strerror}）\r\n".encode())
            os._exit(127)
        os.close(slave)
        self.child = pid
        self.status = None
        try:
            self._register()
        except OSError:
            pass

    def _register(self):
        d = {"pid": os.getpid(), "child": self.child, "agent": self.agent, "outer": self.outer, "inner": self.inner,
             "sock": self.sock_path, "cwd": os.getcwd(), "started": time.time(), "proto": PROTO}
        tmp = self.reg.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, self.reg)

    def _cleanup(self):
        if self.srv:
            self.srv.close()
        Path(self.sock_path).unlink(missing_ok=True)
        self.reg.unlink(missing_ok=True)

    @staticmethod
    def _local_size():
        try:
            r, c = struct.unpack("hhhh", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))[:2]
            return (r, c) if r > 0 and c > 0 else None
        except OSError:
            return None

    def _size(self, *_):
        """把大小定到 agent 的 pty 上：网页终端要了就用它的，否则用本机窗口的。"""
        size = self.remote or self.local
        if not size:
            return
        try:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], size[1], 0, 0))
        except OSError:
            return
        with self.slock:
            # 大小变了：之前记的输出是按旧宽度画的（「跳到第 N 列」「上移 N 行」），回放到新宽度会错位、
            # 字挤到最右一列（2026-12-05 用户截图）。丢掉，回放只给当前大小下的输出；agent 会按新大小重画。
            if tuple(size) != self.buf_size:
                self.buf.clear()
                self.buf_size, self.buf_cut = tuple(size), False
        for s in self._subs():
            s.put(b"Z", json.dumps({"rows": size[0], "cols": size[1]}).encode())

    def _reclaim(self):
        """本机一动（打字、改窗口）：大小让回本机。"""
        if self.remote:
            self.remote = self.remote_by = None
            self._size()

    def _redraw(self):
        """逼 agent 整屏重画一次（改一下大小再改回来），网页终端接上时用。"""
        size = self.remote or self.local
        if not size:
            return
        try:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], max(2, size[1] - 1), 0, 0))
            time.sleep(0.06)
        except OSError:
            pass
        self._size()

    def _subs(self):
        with self.slock:
            self.subs = [s for s in self.subs if s.alive]
            return list(self.subs)

    def _feed(self, data):
        with self.slock:
            self.buf += data
            if len(self.buf) > BUF_MAX:
                del self.buf[:len(self.buf) - BUF_MAX]
                self.buf_cut = True
        for s in self._subs():
            s.put(b"O", data)

    def _on_winch(self, *_):
        self.winch = True           # 在主循环里处理（信号处理里不碰锁）

    def _watch(self, data):
        buf = self.tail + data
        on, off = buf.rfind(PASTE_ON), buf.rfind(PASTE_OFF)
        if on != off:
            self.paste = on > off
        self.tail = buf[-7:]

    def _inject(self, data):
        with self.wlock:
            _write_all(self.master, data)

    def _forward(self, signum, _frame):
        try:
            os.killpg(self.child, signum)
        except OSError:
            pass

    def _reap(self):
        """agent 退出了就记下状态，返回 True；被外部停住（SIGSTOP）就让它接着跑，免得终端卡死。"""
        try:
            pid, st = os.waitpid(self.child, os.WNOHANG | os.WUNTRACED)
        except ChildProcessError:
            return True
        if pid == 0:
            return False
        if os.WIFSTOPPED(st):
            try:
                os.killpg(self.child, signal.SIGCONT)
            except OSError:
                pass
            return False
        self.status = st
        return True

    # ---------- 中台送来的请求（一行 JSON） ----------
    def handle(self, req):
        op = req.get("op")
        if op == "ping":
            size = self.remote or self.local or (24, 80)
            return {"ok": True, "agent": self.agent, "paste": self.paste, "rows": size[0], "cols": size[1]}
        with self.oplock:
            if op == "keys":
                keys = req.get("keys")
                if not isinstance(keys, list) or not keys or len(keys) > KEYS_MAX or any(k not in KEYS for k in keys):
                    return {"ok": False, "error": "keys"}
                for i, k in enumerate(keys):
                    if i:
                        time.sleep(KEY_GAP)
                    self._inject(KEYS[k])
                return {"ok": True}
            if op == "text":
                text = req.get("text")
                if not isinstance(text, str) or len(text) > TEXT_MAX or not clean_text(text).strip():
                    return {"ok": False, "error": "text"}
                self._inject(encode_text(text, self.paste))
                if req.get("submit"):
                    time.sleep(SUBMIT_GAP)
                    self._inject(b"\r")
                return {"ok": True, "paste": self.paste}
            if op == "quit":                 # 中台「关闭会话」（2026-12-07 用户定）：像在终端里连按两下 Ctrl+C
                self._inject(b"\x03")
                time.sleep(0.35)
                self._inject(b"\x03")
                return {"ok": True}
        return {"ok": False, "error": "op"}

    def _client(self, c):
        res = {"ok": False, "error": "bad request"}
        try:
            c.settimeout(5)
            buf = b""
            while not buf.endswith(b"\n") and len(buf) < 256 * 1024:
                chunk = c.recv(65536)
                if not chunk:
                    break
                buf += chunk
            req = json.loads(buf or b"{}")
            if isinstance(req, dict) and req.get("op") == "attach":
                return self._attach(c, req)
            if isinstance(req, dict):
                res = self.handle(req)
        except Exception as e:
            res = {"ok": False, "error": type(e).__name__}
        try:
            c.sendall(json.dumps(res).encode() + b"\n")
        except OSError:
            pass
        c.close()

    def _want(self, size, sub):
        try:
            rows, cols = int(size["rows"]), int(size["cols"])
        except (TypeError, KeyError, ValueError):
            return False
        if not (5 <= rows <= 300 and 20 <= cols <= 500):
            return False
        self.remote, self.remote_by = (rows, cols), sub
        self._size()
        return True

    def _attach(self, c, req):
        """网页终端接上：回话 → 回放最近输出 → 重画 → 实时输出；收它的输入、改大小，直到断开。"""
        c.settimeout(None)
        sub = _Sub(c)
        sized = bool(req.get("size")) and self._want(req["size"], sub)    # 先定大小，回话报的就是生效的大小
        size = self.remote or self.local or (24, 80)
        head = {"ok": True, "agent": self.agent, "rows": size[0], "cols": size[1]}
        try:
            c.sendall(json.dumps(head).encode() + b"\n")
        except OSError:
            return sub.close()
        with self.slock:
            replay = bytes(self.buf[-REPLAY:])
            if self.buf_cut or len(self.buf) > REPLAY:      # 从中间截的：跳到下一个换行，免得从半个控制码开始
                nl = replay.find(b"\n")
                replay = replay[nl + 1:] if nl >= 0 else b""
            self.subs.append(sub)
        if replay:
            sub.put(b"O", replay)
        if not sized:
            self._redraw()
        try:
            while sub.alive:
                typ, payload = recv_frame(c)
                if typ == b"I" and payload:
                    self._inject(payload)
                elif typ == b"R":
                    want = json.loads(payload or b"null")
                    if want is None:
                        if self.remote_by is sub:
                            self._reclaim()
                    else:
                        self._want(want, sub)
                elif typ == b"D":
                    break
        except (OSError, EOFError, ValueError):
            pass
        finally:
            sub.close()
            if self.remote_by is sub:
                self._reclaim()
            c.close()

    # ---------- 主循环 ----------
    def loop(self):
        rfd, wfd = os.pipe()
        for fd in (rfd, wfd):
            fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_NONBLOCK)
        signal.set_wakeup_fd(wfd)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        signal.signal(signal.SIGWINCH, self._on_winch)
        for s in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(s, self._forward)
        old = termios.tcgetattr(0)
        tty.setraw(0)
        watch_in, exited, quiet = True, False, 0
        try:
            while True:
                rl = [self.master, rfd, self.srv] + ([0] if watch_in else [])
                r, _, _ = select.select(rl, [], [], 0.1 if exited else 1.0)
                if self.master in r:
                    try:
                        data = os.read(self.master, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    quiet = 0
                    self._watch(data)
                    self._feed(data)
                    try:
                        _write_all(1, data)
                    except OSError:         # 终端关了
                        self._forward(signal.SIGHUP, None)
                        break
                if 0 in r:
                    try:
                        data = os.read(0, 65536)
                    except OSError:
                        data = b""
                    if data:
                        if self.remote:
                            self._reclaim()
                        self._inject(data)
                    else:
                        watch_in = False
                        self._forward(signal.SIGHUP, None)
                if self.srv in r:
                    c, _ = self.srv.accept()
                    threading.Thread(target=self._client, args=(c,), daemon=True).start()
                if rfd in r:
                    try:
                        while os.read(rfd, 512):
                            pass
                    except OSError:
                        pass
                if self.winch:
                    self.winch = False
                    self.local = self._local_size()
                    self.remote = self.remote_by = None
                    self._size()
                if not exited:
                    exited = self._reap()
                elif not r:
                    quiet += 1
                    if quiet >= 3:          # agent 已退出、输出也停了：后台遗留进程占着 pty 也不等它
                        break
        finally:
            try:
                termios.tcsetattr(0, termios.TCSAFLUSH, old)
            except termios.error:
                pass
            for s in self._subs():
                s.put(b"X")
            self._cleanup()
        if self.status is None:
            for _ in range(30):
                if self._reap() and self.status is not None:
                    break
                time.sleep(0.1)
        os.close(self.master)
        return os.waitstatus_to_exitcode(self.status) if self.status is not None else 1


# ---------- 中台这一侧 ----------
def full_size(size, outer):
    """网页终端只要行数（cols 为空 = 「Mac 原宽」）：列数补成 Mac 上那个 Terminal 标签此刻的宽度；量不到返回 None。"""
    if not isinstance(size, dict) or size.get("cols") is not None:
        return size
    try:
        fd = os.open(f"/dev/{outer}", os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            cols = struct.unpack("hhhh", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))[1]
        finally:
            os.close(fd)
    except OSError:
        return None
    return {"rows": size.get("rows"), "cols": cols} if cols > 0 else None


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def runs():
    """在册的包装；包装进程已经不在的登记顺手清掉。"""
    res = []
    for f in RUN_DIR.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not _alive(d.get("pid")):
            f.unlink(missing_ok=True)
            if isinstance(d, dict) and d.get("sock"):
                Path(d["sock"]).unlink(missing_ok=True)
            continue
        res.append(d)
    return res


def call(sock, req, timeout=8):
    """给一个包装发一条请求，等它回话。"""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock)
        s.sendall(json.dumps(req).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf) if buf else {"ok": False, "error": "empty"}
    finally:
        s.close()
