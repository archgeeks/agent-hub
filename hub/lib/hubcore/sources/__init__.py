"""各家 agent 的会话读取器。每个模块提供 scan(db, resolver, full, stats)。

只读：不改别家的文件；不碰登录凭据（auth.json、oauth_creds.json、钥匙串）。
"""
import datetime


def iso_ms(ms):
    if not ms:
        return None
    try:
        return datetime.datetime.fromtimestamp(int(ms) / 1000, datetime.timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError, OSError):
        return None


def iso_text(s):
    """'2026-11-22 15:58:42.812444+00:00' / ISO Z → ISO；0001 年等无效值 → None。"""
    if not s or str(s).startswith("0001"):
        return None
    s = str(s).replace("Z", "+00:00")
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.astimezone(datetime.timezone.utc).isoformat(timespec="seconds")


def one_line(s, n=160):
    s = (s or "").strip()
    return (s.splitlines()[0] if s else "")[:n]


def short_title(s, n=60):
    s = " ".join((s or "").split())
    return s[:n] + ("…" if len(s) > n else "")
