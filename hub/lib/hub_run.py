"""hub run 的快速入口：只载入 config 和 remote，不载入索引、服务那些，agent 启动不变慢。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hubcore import remote  # noqa: E402

remote.run(sys.argv[1:])
