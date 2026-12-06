"""人在不在电脑前（决定手机提醒推不推）：键盘鼠标空闲秒数（ioreg HIDIdleTime）+ 是否锁屏。

手机提醒只走网页推送（relay.Relay.push）；Bark 已于 2026-12-04 按用户要求移除。
"""
import re
import subprocess

AWAY_IDLE = 120          # 键盘鼠标多少秒没动算离开（「推到手机」关着时，据此补推）


def presence():
    """(键盘鼠标已空闲秒数, 是否锁屏)。读不到时当作人在、没锁。"""
    idle, locked = 0.0, False
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-d", "4", "-r", "-k", "HIDIdleTime"],
                             capture_output=True, text=True, timeout=5).stdout
        m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
        if m:
            idle = int(m.group(1)) / 1e9
        out = subprocess.run(["ioreg", "-n", "Root", "-d", "1"], capture_output=True, text=True, timeout=5).stdout
        locked = '"IOConsoleLocked" = Yes' in out
    except Exception:
        pass
    return idle, locked


def away():
    """键盘鼠标 2 分钟没动，或屏幕锁着 → 人不在电脑前。"""
    idle, locked = presence()
    return locked or idle >= AWAY_IDLE
