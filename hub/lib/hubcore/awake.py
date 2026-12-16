"""远程开着时，接电源合盖不睡（2026-12-16 用户定）；用电池照系统设定睡。

用系统自带的 `caffeinate -s`：它只在接电源时生效，拔了电源系统自己就不理它。`caffeinate -i`（终端别名里用的）只防闲置睡眠，
防不住合盖。`-w <中台进程号>`：中台退出它跟着退出，不会留下一个一直挡着睡眠的进程。不改系统设置、不要管理员权限。
只有 macOS 有；别的系统什么都不做。
"""
import os
import shutil
import subprocess
import sys
import threading

CHECK = 20          # 多久核对一次（秒）：开关变了、进程没了


class Awake:
    def __init__(self, want, spawn=None):
        self.want = want                          # () → 现在该不该挡着
        self.exe = shutil.which("caffeinate") if sys.platform == "darwin" else None
        self.spawn = spawn or (lambda: subprocess.Popen([self.exe, "-s", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        self.proc, self.lock, self.wake = None, threading.Lock(), threading.Event()

    @property
    def on(self):
        return bool(self.proc and self.proc.poll() is None)

    def check(self):
        with self.lock:
            want = bool(self.want()) and bool(self.exe)
            if want and not self.on:
                self.proc = self.spawn()
            elif not want and self.proc:
                if self.on:
                    self.proc.terminate()
                    self.proc.wait(5)
                self.proc = None
        return self.on

    def loop(self):
        while True:
            try:
                self.check()
            except Exception:
                pass                              # 起不来就等下一轮，不影响中台
            self.wake.wait(CHECK)
            self.wake.clear()

    def start(self):
        if self.exe:
            threading.Thread(target=self.loop, daemon=True).start()
