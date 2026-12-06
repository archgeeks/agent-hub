#!/usr/bin/env python3
"""
Agent Hub ｜ 数智中台 — Production Icon Exporter (Approved Design: R6 Frosted Glass Swirl-Cube)
Exports all platform-specific icon assets from a single mathematical source of truth:
  1. design/icon-r6-symbol.svg       (1024x1024 transparent RGBA vector symbol with knocked-out seams)
  2. relay/app/apple-touch-icon.png  (180x180 opaque white-bg RGB square for iOS Home Screen:
                                      iOS fills transparent apple-touch-icons with black; pure white #FFFFFF
                                      shows clean light mode and lets iOS 18+/26 auto-convert to Dark Mode)
  3. relay/app/icon-192.png          (192x192 transparent RGBA for PWA / Web Push / macOS Dock)
  4. relay/app/icon-512.png          (512x512 transparent RGBA for PWA Manifest)
  5. notifier/icon-1024.png          (1024x1024 RGBA macOS Big Sur+ light squircle with 10% margin + shadow)
  6. design/favicon-r6.svg           (32x32 transparent crisp inline SVG for browser tabs)
"""
import math
import subprocess
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
RELAY_APP = SKILL / "relay" / "app"
NOTIFIER = SKILL / "notifier"
DESIGN = SKILL / "design"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

CX, CY = 512.0, 512.0
# Scaled to ~82.8% visible height on 1024 canvas (matches iOS Dark Mode peers like ChatGPT / Gemini)
R = 432.0
r = 166.0
C30 = math.cos(math.radians(30))


def pt(cx, cy, rad_len, deg):
    rad = math.radians(deg)
    return (cx + rad_len * math.cos(rad), cy + rad_len * math.sin(rad))


def rpoly(points, radius=28):
    n = len(points)
    out = []
    for i in range(n):
        p0, p1, p2 = points[(i - 1) % n], points[i], points[(i + 1) % n]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        rr = min(radius, l1 * 0.42, l2 * 0.42)
        a = (p1[0] + v1[0] / l1 * rr, p1[1] + v1[1] / l1 * rr)
        b = (p1[0] + v2[0] / l2 * rr, p1[1] + v2[1] / l2 * rr)
        out.append(f"{'M' if i == 0 else 'L'} {a[0]:.2f},{a[1]:.2f}")
        out.append(f"Q {p1[0]:.2f},{p1[1]:.2f} {b[0]:.2f},{b[1]:.2f}")
    out.append("Z")
    return " ".join(out)


def poly(pts):
    return "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z"


def rot_pts(pts_rel, deg, cx=CX, cy=CY):
    rad = math.radians(deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in pts_rel]


# Exact approved C5/R6 vertices
V_OUTER = [pt(CX, CY, R, -90 + i * 60) for i in range(6)]
OUTER_CLIP = rpoly(V_OUTER, radius=34)

I5 = (-r * C30, -0.5 * r)
Q_PREV = (-r * C30, -R + 0.5 * r)
V0 = (0.0, -R)
V1 = (R * C30, -0.5 * R)
Q1 = (R * C30, 0.5 * R - r)
I1 = (r * C30, -0.5 * r)
I0 = (0.0, -r)

ARM_FULL = [I5, Q_PREV, V0, V1, Q1, I0]
ARM_MAIN = [I5, Q_PREV, V0, V1, I1, I0]
ARM_WING = [I1, V1, Q1]


def build_r6_artwork_group(uid="r6"):
    """Returns (defs_str, body_group_str) for the R6 Swirl-Cube with true transparent knocked-out seams."""
    def make_rad(gid, c_in, c_mid, c_out):
        return f"""<radialGradient id="{gid}" gradientUnits="userSpaceOnUse" cx="512" cy="512" r="440">
      <stop offset="20%" stop-color="{c_in}"/>
      <stop offset="65%" stop-color="{c_mid}"/>
      <stop offset="100%" stop-color="{c_out}"/>
    </radialGradient>"""

    # Crisp Prism palette: high-clarity hues with hue-shifted shadows (no muddy browns/blacks on white)
    g_list = [
        make_rad(f"{uid}-m0", "#FFB067", "#FF7A38", "#F25624"),
        make_rad(f"{uid}-w0", "#F25C2A", "#DF3E20", "#C42E1B"),
        make_rad(f"{uid}-m1", "#5CE8B0", "#22C987", "#12AC70"),
        make_rad(f"{uid}-w1", "#16A873", "#0E8E66", "#0A7459"),
        make_rad(f"{uid}-m2", "#6BB2FF", "#3380F5", "#1F62DE"),
        make_rad(f"{uid}-w2", "#93C8FF", "#5FA4FF", "#3B86F7"),
    ]

    arms, ridges, mask_seams = [], [], []
    for idx, deg in enumerate((0, 120, 240)):
        arms.append(f'<path d="{poly(rot_pts(ARM_MAIN, deg))}" fill="url(#{uid}-m{idx})"/>')
        arms.append(f'<path d="{poly(rot_pts(ARM_WING, deg))}" fill="url(#{uid}-w{idx})"/>')
        p1, p2 = rot_pts([I1, V1], deg)
        ridges.append(
            f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" y2="{p2[1]:.1f}" '
            f'stroke="rgba(255,255,255,0.58)" stroke-width="3.8"/>'
        )
        mask_seams.append(
            f'<path d="{poly(rot_pts(ARM_FULL, deg))}" fill="none" '
            f'stroke="#000000" stroke-width="19" stroke-linejoin="miter"/>'
        )
    center_hole = poly([pt(CX, CY, r + 2.0, -90 + i * 60) for i in range(6)])

    defs = f"""
    {"".join(g_list)}
    <clipPath id="{uid}-clip"><path d="{OUTER_CLIP}"/></clipPath>
    <mask id="{uid}-mask" maskUnits="userSpaceOnUse" x="0" y="0" width="1024" height="1024">
      <rect width="1024" height="1024" fill="#FFFFFF"/>
      {"".join(mask_seams)}
      <path d="{center_hole}" fill="#000000"/>
    </mask>"""

    body = f"""
  <g clip-path="url(#{uid}-clip)" mask="url(#{uid}-mask)">
    {"".join(arms)}
    {"".join(ridges)}
  </g>"""
    return defs, body


def build_symbol_transparent_svg():
    """1024x1024 pure transparent background RGBA symbol (for PWA icons and design master)."""
    defs, body = build_r6_artwork_group("sym")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>{defs}</defs>
  {body}
</svg>"""


def build_ios_light_svg():
    """
    1024x1024 opaque pure white (#FFFFFF) full-bleed square for iOS apple-touch-icon.
    iOS composites transparent apple-touch-icons onto black; pure white gives a clean Light Mode tile
    and lets iOS 18+/26 automatically convert the white ground to system Dark Mode.
    """
    defs, body = build_r6_artwork_group("ios")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>{defs}</defs>
  <rect width="1024" height="1024" fill="#FFFFFF"/>
  {body}
</svg>"""


def build_macos_squircle_svg():
    """
    Apple macOS Big Sur+ Icon Grid spec:
    1024x1024 transparent canvas, 824x824 continuous light squircle tile centered at (100,100)
    with rx=185, crisp subtle edge, and soft calibrated downward drop shadow.
    """
    defs, body = build_r6_artwork_group("mac")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>
    {defs}
    <linearGradient id="mac-bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="100%" stop-color="#F2F2F5"/>
    </linearGradient>
    <clipPath id="mac-sq">
      <rect x="100" y="100" width="824" height="824" rx="185"/>
    </clipPath>
    <filter id="mac-drop" x="-15%" y="-15%" width="130%" height="135%">
      <feDropShadow dx="0" dy="20" stdDeviation="22" flood-color="#000000" flood-opacity="0.24"/>
    </filter>
  </defs>
  <g filter="url(#mac-drop)">
    <rect x="100" y="100" width="824" height="824" rx="185" fill="#FFFFFF"/>
  </g>
  <g clip-path="url(#mac-sq)">
    <rect x="100" y="100" width="824" height="824" fill="url(#mac-bg)"/>
    <g transform="translate(512 512) scale(0.805) translate(-512 -512)">
      {body}
    </g>
    <rect x="101.5" y="101.5" width="821" height="821" rx="183.5" fill="none" stroke="rgba(0,0,0,0.06)" stroke-width="3"/>
  </g>
</svg>"""


def build_compact_favicon_svg():
    """
    Ultra-compact, razor-sharp 32x32 transparent inline SVG favicon faithful to R6's swirl-cube.
    Transparent background with knocked-out seams adapts cleanly to both light and dark browser tabs.
    """
    cx, cy = 16.0, 16.0
    R_f, r_f = 14.2, 5.4
    i5 = (-r_f * C30, -0.5 * r_f)
    qp = (-r_f * C30, -R_f + 0.5 * r_f)
    v0 = (0.0, -R_f)
    v1 = (R_f * C30, -0.5 * R_f)
    q1 = (R_f * C30, 0.5 * R_f - r_f)
    i1 = (r_f * C30, -0.5 * r_f)
    i0 = (0.0, -r_f)

    am = [i5, qp, v0, v1, i1, i0]
    aw = [i1, v1, q1]
    af = [i5, qp, v0, v1, q1, i0]

    def p(pts):
        return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts) + "Z"

    cols = [
        ("#FF7A38", "#DF3E20"),  # Crisp coral-orange top / shaded right wing
        ("#22C987", "#0E8E66"),  # Crisp emerald-mint right / shaded left wing
        ("#3380F5", "#6CB0FF"),  # Crisp azure-blue left / bright top wing
    ]
    paths = []
    seams = []
    for idx, deg in enumerate((0, 120, 240)):
        paths.append(f"<path d='{p(rot_pts(am, deg, cx, cy))}' fill='{cols[idx][0]}'/>")
        paths.append(f"<path d='{p(rot_pts(aw, deg, cx, cy))}' fill='{cols[idx][1]}'/>")
        seams.append(f"<path d='{p(rot_pts(af, deg, cx, cy))}' fill='none' stroke='#000' stroke-width='1.0'/>")

    return (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
        "<defs><mask id='m'><rect width='32' height='32' fill='#fff'/>"
        + "".join(seams)
        + "</mask></defs>"
        "<g mask='url(#m)'>"
        + "".join(paths)
        + "</g></svg>"
    )


def render_svg_to_png(svg_path, out_png, size=1024, transparent=False):
    html_path = Path(f"/tmp/exp_{svg_path.stem}.html")
    raw_png = Path(f"/tmp/exp_{svg_path.stem}_raw.png")
    bg_css = "transparent" if transparent else "#FFFFFF"
    html_path.write_text(
        f"<!doctype html><html><body style='margin:0;background:{bg_css};overflow:hidden'>"
        f"<img src='file://{svg_path}' width='{size}' height='{size}' style='display:block'/>"
        f"</body></html>",
        encoding="utf-8",
    )
    cmd = [
        CHROME,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--hide-scrollbars",
        "--user-data-dir=/tmp/chrome-export-profile",
        "--force-device-scale-factor=1",
        f"--window-size={size},{size + 220}",
        f"--screenshot={raw_png}",
    ]
    if transparent:
        cmd.append("--default-background-color=00000000")
    cmd.append(f"file://{html_path}")
    subprocess.run(cmd, check=True, capture_output=True)

    vf = f"crop={size}:{size}:0:0" + (",format=rgba" if transparent else ",format=rgb24")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_png), "-vf", vf, str(out_png)],
        check=True, capture_output=True,
    )
    raw_png.unlink(missing_ok=True)
    html_path.unlink(missing_ok=True)


def downscale_png(src_1024, dst_png, size, transparent=False):
    fmt = "rgba" if transparent else "rgb24"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(src_1024),
            "-vf", f"scale={size}:{size}:flags=lanczos,format={fmt}", str(dst_png),
        ],
        check=True, capture_output=True,
    )


def main():
    DESIGN.mkdir(parents=True, exist_ok=True)
    sym_svg = DESIGN / "icon-r6-symbol.svg"
    ios_svg = DESIGN / "icon-r6-ios.svg"
    mac_svg = DESIGN / "icon-r6-macos.svg"
    fav_svg = DESIGN / "favicon-r6.svg"

    sym_svg.write_text(build_symbol_transparent_svg(), encoding="utf-8")
    ios_svg.write_text(build_ios_light_svg(), encoding="utf-8")
    mac_svg.write_text(build_macos_squircle_svg(), encoding="utf-8")
    fav_svg.write_text(build_compact_favicon_svg(), encoding="utf-8")

    # 1. Render master 1024x1024 transparent RGBA symbol -> icon-512.png & icon-192.png
    master_sym = Path("/tmp/r6_sym_1024.png")
    render_svg_to_png(sym_svg, master_sym, size=1024, transparent=True)
    downscale_png(master_sym, RELAY_APP / "icon-512.png", 512, transparent=True)
    downscale_png(master_sym, RELAY_APP / "icon-192.png", 192, transparent=True)
    master_sym.unlink(missing_ok=True)

    # 2. Render master 1024x1024 opaque pure-white iOS icon -> apple-touch-icon.png
    master_ios = Path("/tmp/r6_ios_1024.png")
    render_svg_to_png(ios_svg, master_ios, size=1024, transparent=False)
    downscale_png(master_ios, RELAY_APP / "apple-touch-icon.png", 180, transparent=False)
    master_ios.unlink(missing_ok=True)

    # 3. Render 1024x1024 RGBA transparent macOS Big Sur+ light squircle icon
    render_svg_to_png(mac_svg, NOTIFIER / "icon-1024.png", size=1024, transparent=True)

    print("Exported production R6 assets (transparent symbol + light-base iOS/macOS):")
    for p in (
        sym_svg,
        RELAY_APP / "apple-touch-icon.png",
        RELAY_APP / "icon-192.png",
        RELAY_APP / "icon-512.png",
        NOTIFIER / "icon-1024.png",
        fav_svg,
    ):
        print(f"  {p} ({p.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
