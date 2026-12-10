"""Accent colors from your car's paint file (Trading Paints or iRacing paint shop).

iRacing keeps custom paints at Documents/iRacing/paint/<car_path>/car_<your iRacing id>.tga. The file is a
flattened paint map, so instead of showing it we pull its main colors and use them as the report accent.
"""
from __future__ import annotations

import colorsys
import json
from pathlib import Path


def paint_file(iracing_dir: str, car_path: str, user_id) -> Path | None:
    folder = Path(iracing_dir) / "paint" / str(car_path)
    for name in (f"car_{user_id}.tga", f"car_{user_id}.png"):
        p = folder / name
        if p.exists():
            return p
    return None


def dominant_colors(path: Path, n: int = 3) -> list[str]:
    """Main colors, ordered for use on a dark UI: vivid and visible first, distinct hues, base color last."""
    from PIL import Image
    img = Image.open(path).convert("RGB")
    img.thumbnail((128, 128))
    q = img.quantize(colors=16, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()[:48]
    total = sum(c for c, _ in q.getcolors())
    cands = []
    for count, idx in q.getcolors():
        r, g, b = pal[idx * 3: idx * 3 + 3]
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        cands.append({"hex": f"#{r:02x}{g:02x}{b:02x}", "share": count / total, "h": h, "l": l, "s": s})
    # accents: visible on dark backgrounds and at least a little saturated, scored by share and vividness
    vis = [c for c in cands if 0.35 <= c["l"] <= 0.9 and c["s"] >= 0.25 and c["share"] >= 0.005]
    vis.sort(key=lambda c: c["share"] ** 0.5 * (0.4 + c["s"]), reverse=True)
    picked: list[dict] = []
    for c in vis:
        if all(min(abs(c["h"] - p["h"]), 1 - abs(c["h"] - p["h"])) > 0.08 for p in picked):
            picked.append(c)
        if len(picked) == n - 1:
            break
    base = max(cands, key=lambda c: c["share"])
    out = [c["hex"] for c in picked]
    if base["hex"] not in out:
        out.append(base["hex"])
    return out[:n] or [base["hex"]]


def colors_for(cache_dir: str, iracing_dir: str, car_path: str, user_id) -> list[str] | None:
    """Cached per car. Returns None when you have no custom paint for that car."""
    if not car_path or not user_id:
        return None
    cache = Path(cache_dir) / f"{car_path}.json"
    src = paint_file(iracing_dir, car_path, user_id)
    if src is None:
        return None
    if cache.exists():
        data = json.loads(cache.read_text())
        if data.get("mtime") == src.stat().st_mtime:
            return data["colors"]
    try:
        cols = dominant_colors(src)
    except Exception:
        return None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"mtime": src.stat().st_mtime, "colors": cols}))
    return cols
