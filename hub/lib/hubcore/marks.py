"""圈画审图：把用户的圈画和编号画到图上，存成 .hub/feedback/<成果编号>-shots/<批次>-<图名>.jpg，给 agent 看。
画图要 PIL：中台只用标准库，所以另起一个装了 PIL 的 python 来画；一个都没有就不出图，坐标照样在批注里。"""
import json
import os
import subprocess
import sys
from pathlib import Path

PYS = [sys.executable, "/usr/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3"]


def shot_path(root, iid, n):
    return Path(root) / ".hub" / "feedback" / f"{iid}-shots" / f"{n['batch']}-{Path(n['img']).stem}.jpg"


def shots(root, iid):
    """补齐这个成果所有批次的圈画图。返回 {(批次, 图): 路径}。"""
    from . import items
    groups = {}
    for n in items.thread(items.read_feedback(root, iid)):
        if n.get("img") and n.get("batch"):
            groups.setdefault((n["batch"], n["img"]), []).append(n)
    out, todo = {}, []
    for k, ns in groups.items():
        dst, src = shot_path(root, iid, ns[0]), Path(root) / k[1]
        if dst.is_file():
            out[k] = str(dst)
        elif src.is_file():
            st = src.stat()
            todo.append((k, {"src": str(src), "dst": str(dst), "notes": [{"no": n.get("no"), "marks": n.get("marks") or []} for n in ns],
                             "stale": bool(ns[0].get("v")) and ns[0]["v"] != f"{int(st.st_mtime)}-{st.st_size}"}))
    if todo:
        job = json.dumps([j for _, j in todo])
        for py in dict.fromkeys(PYS):
            if not os.path.exists(py):
                continue
            try:
                r = subprocess.run([py, os.path.abspath(__file__)], input=job, capture_output=True, text=True, timeout=120)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if r.returncode == 0:
                break
        out.update({k: j["dst"] for k, j in todo if os.path.isfile(j["dst"])})
    return out


def draw(j):
    import math
    from PIL import Image, ImageDraw, ImageFont
    im = Image.open(j["src"]).convert("RGB")
    im.thumbnail((2000, 2000))
    W, H = im.size
    d, w = ImageDraw.Draw(im), max(3, round(W / 420))
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", w * 6)
    except OSError:
        font = ImageFont.load_default()

    def line(pts):
        for c, k in (((255, 255, 255), w + 4), ((255, 45, 35), w)):
            d.line(pts, fill=c, width=k, joint="curve")
    for n in j["notes"]:
        ats = []
        for m in n["marks"]:
            p = [(x * W, y * H) for x, y in m["p"]]
            ats.append(p[0])
            if m["t"] == "rect" and len(p) > 1:
                (a, b), (c, e) = p[0], p[-1]
                line([(a, b), (c, b), (c, e), (a, e), (a, b)])
            elif m["t"] == "arrow" and len(p) > 1:
                line([p[0], p[-1]])
                t = math.atan2(p[-1][1] - p[0][1], p[-1][0] - p[0][0])
                line([(p[-1][0] - 8 * w * math.cos(t + s), p[-1][1] - 8 * w * math.sin(t + s)) for s in (.45,)] + [p[-1]]
                     + [(p[-1][0] - 8 * w * math.cos(t - .45), p[-1][1] - 8 * w * math.sin(t - .45))])
            elif m["t"] == "pen" and len(p) > 1:
                line(p)
        r = w * 5
        for x, y in ats:                                    # 一条意见圈了几处，每处都标同一个编号；对整张图说的不标
            x, y = min(max(x, r + 2), W - r - 2), min(max(y, r + 2), H - r - 2)
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 45, 35), outline=(255, 255, 255), width=max(2, w // 2))
            d.text((x, y), str(n["no"]), fill=(255, 255, 255), font=font, anchor="mm")
    if j.get("stale"):
        d.rectangle((0, 0, W, w * 9), fill=(120, 60, 0))
        d.text((w * 3, w * 4.5), "image changed after this review", fill=(255, 255, 255), font=font, anchor="lm")
    os.makedirs(os.path.dirname(j["dst"]), exist_ok=True)
    im.save(j["dst"] + ".tmp", "JPEG", quality=88)
    os.replace(j["dst"] + ".tmp", j["dst"])


if __name__ == "__main__":
    sys.path.pop(0)      # 不从 hubcore 目录里找模块，免得和标准库、PIL 的重名
    import PIL  # noqa: F401  没有 PIL 就以非零退出，换下一个 python
    for job in json.load(sys.stdin):
        try:
            draw(job)
        except Exception as e:      # 一张坏图不影响别的
            print(type(e).__name__, file=sys.stderr)
