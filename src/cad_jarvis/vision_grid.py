"""Accelerated 4-view Vision Loop renderer and Pillow 1024x1024 collage builder."""

from __future__ import annotations

import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image, ImageDraw, ImageFont

from cad_jarvis.mesh_audit import BoundingBox, MeshAuditResult, audit_binary_stl
from cad_jarvis.scad_runner import DEFAULT_TIMEOUT_SECONDS, compile_stl, render_png

VIEWS: tuple[str, ...] = ("iso", "front", "top", "right")
TILE_SIZE: tuple[int, int] = (512, 512)
GRID_SIZE: tuple[int, int] = (1024, 1024)
_TILE_OFFSETS: dict[str, tuple[int, int]] = {
    "iso": (0, 0),
    "front": (512, 0),
    "top": (0, 512),
    "right": (512, 512),
}
_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\consolab.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


@dataclass(frozen=True)
class VisionGridResult:
    """Structured result of the compile + audit + 4-view render + stitch pipeline."""

    ok: bool
    grid_png: Path
    stl_path: Path
    mode: str
    compile_ms: float
    render_ms: float
    stitch_ms: float
    total_ms: float
    bounding_box: BoundingBox | None
    audit: MeshAuditResult | None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_proxy_scad(stl_path: Path, mode: str, bbox: BoundingBox | None) -> str:
    """Build a minimal .scad proxy using POSIX-normalized import() to skip BOSL2 reparsing."""
    posix_stl = stl_path.resolve().as_posix()
    if mode == "assembly":
        return f'import("{posix_stl}");\n'
    if mode != "cutaway":
        raise ValueError(f"Unsupported multiview mode {mode!r}; expected 'assembly' or 'cutaway'.")
    if bbox is None:
        raise ValueError("Cutaway mode requires a valid bounding box.")

    _, center_y, _ = bbox.center
    min_x, min_y, min_z = bbox.min
    sx, sy, sz = bbox.size
    pad = max(sx, sy, sz, 10.0) * 0.25 + 1.0
    cut_y = (center_y - min_y) + pad
    return (
        "difference() {\n"
        f'    import("{posix_stl}");\n'
        f"    translate([{min_x - pad:.4f}, {min_y - pad:.4f}, {min_z - pad:.4f}])\n"
        f"        cube([{sx + 2.0 * pad:.4f}, {cut_y:.4f}, {sz + 2.0 * pad:.4f}]);\n"
        "}\n"
    )


def stitch_views(
    view_paths: Mapping[str, str | Path],
    output_png: str | Path,
    bounding_box: BoundingBox | None = None,
    mode: str = "assembly",
) -> Path:
    """Stitch four 512x512 view PNGs into a labeled 1024x1024 2x2 Vision Loop grid."""
    missing = [v for v in VIEWS if v not in view_paths or not Path(view_paths[v]).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing rendered view image(s): {', '.join(missing)}")

    canvas = Image.new("RGB", GRID_SIZE, (245, 245, 240))
    for view in VIEWS:
        ox, oy = _TILE_OFFSETS[view]
        with Image.open(view_paths[view]) as raw_img:
            tile = raw_img.convert("RGB")
            if tile.size != TILE_SIZE:
                tile = tile.resize(TILE_SIZE, Image.Resampling.LANCZOS)
            canvas.paste(tile, (ox, oy))

    draw = ImageDraw.Draw(canvas)
    line_color = (42, 50, 62)
    badge_bg = (24, 30, 40)
    text_fg = (250, 252, 255)
    label_font = _load_font(18)
    bar_font = _load_font(17)

    # Quadrant dividers
    draw.line([(512, 0), (512, 1024)], fill=line_color, width=2)
    draw.line([(0, 512), (1024, 512)], fill=line_color, width=2)

    # Crisp corner badges per quadrant
    for view in VIEWS:
        ox, oy = _TILE_OFFSETS[view]
        label = view.upper()
        bbox_txt = draw.textbbox((0, 0), label, font=label_font)
        tw = bbox_txt[2] - bbox_txt[0]
        th = bbox_txt[3] - bbox_txt[1]
        pad_x, pad_y = 10, 6
        x0, y0 = ox + 10, oy + 10
        x1, y1 = x0 + tw + 2 * pad_x, y0 + th + 2 * pad_y
        draw.rectangle([x0, y0, x1, y1], fill=badge_bg)
        draw.text((x0 + pad_x - bbox_txt[0], y0 + pad_y - bbox_txt[1]), label, fill=text_fg, font=label_font)

    # Bottom dimensions bar inside 1024x1024 frame
    bar_h = 34
    bar_y0 = GRID_SIZE[1] - bar_h
    draw.rectangle([0, bar_y0, GRID_SIZE[0], GRID_SIZE[1]], fill=badge_bg)
    if bounding_box is not None:
        sx, sy, sz = bounding_box.size
        footer = f"{sx:.1f} × {sy:.1f} × {sz:.1f} mm | {mode}"
    else:
        footer = f"unknown dimensions | {mode}"
    ft_box = draw.textbbox((0, 0), footer, font=bar_font)
    fw = ft_box[2] - ft_box[0]
    fh = ft_box[3] - ft_box[1]
    fx = (GRID_SIZE[0] - fw) // 2 - ft_box[0]
    fy = bar_y0 + (bar_h - fh) // 2 - ft_box[1]
    draw.text((fx, fy), footer, fill=text_fg, font=bar_font)

    out_path = Path(output_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


def render_multiview(
    scad_path: str | Path,
    output_png: str | Path,
    work_dir: str | Path,
    mode: str = "assembly",
    defines: Sequence[str] | Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_workers: int = 2,
) -> VisionGridResult:
    """Compile once to STL, audit mesh, render 4 views via STL proxy, and stitch 1024x1024 grid."""
    t_total = time.perf_counter()
    if mode not in ("assembly", "cutaway"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'assembly' or 'cutaway'.")
    if max_workers < 1:
        raise ValueError("max_workers must be >= 1.")

    src = Path(scad_path)
    out_png = Path(output_png)
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)

    stl_path = work / f"{src.stem}.stl"
    summary_path = work / f"{src.stem}_summary.json"
    comp = compile_stl(src, stl_path, summary_path=summary_path, defines=defines, timeout=timeout)
    warnings = list(comp.warnings)
    errors = list(comp.errors)

    if not comp.ok:
        total_ms = round((time.perf_counter() - t_total) * 1000.0, 2)
        return VisionGridResult(
            ok=False,
            grid_png=out_png,
            stl_path=stl_path,
            mode=mode,
            compile_ms=comp.duration_ms,
            render_ms=0.0,
            stitch_ms=0.0,
            total_ms=total_ms,
            bounding_box=None,
            audit=None,
            warnings=warnings,
            errors=errors or ["STL compilation failed."],
        )

    audit = audit_binary_stl(stl_path, summary=comp.summary)
    if not audit.ok or audit.bounding_box is None:
        errors.extend(audit.errors or ["Binary STL audit failed."])
        total_ms = round((time.perf_counter() - t_total) * 1000.0, 2)
        return VisionGridResult(
            ok=False,
            grid_png=out_png,
            stl_path=stl_path,
            mode=mode,
            compile_ms=comp.duration_ms,
            render_ms=0.0,
            stitch_ms=0.0,
            total_ms=total_ms,
            bounding_box=audit.bounding_box,
            audit=audit,
            warnings=warnings,
            errors=errors,
        )

    proxy_code = build_proxy_scad(stl_path, mode=mode, bbox=audit.bounding_box)

    with tempfile.TemporaryDirectory(dir=work, prefix=f"mv_{mode}_") as tmp_str:
        tmp_dir = Path(tmp_str)
        proxy_scad = tmp_dir / f"proxy_{mode}.scad"
        proxy_scad.write_text(proxy_code, encoding="utf-8")

        t_render = time.perf_counter()
        view_pngs = {view: tmp_dir / f"{view}.png" for view in VIEWS}

        def _render_one(view_name: str):
            return view_name, render_png(
                proxy_scad,
                view_pngs[view_name],
                view=view_name,
                size=TILE_SIZE,
                timeout=timeout,
            )

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            render_results = dict(pool.map(_render_one, VIEWS))
        render_ms = round((time.perf_counter() - t_render) * 1000.0, 2)

        for view_name in VIEWS:
            res = render_results[view_name]
            warnings.extend(res.warnings)
            if not res.ok:
                errors.extend(res.errors or [f"Render failed for view '{view_name}'."])

        if errors:
            total_ms = round((time.perf_counter() - t_total) * 1000.0, 2)
            return VisionGridResult(
                ok=False,
                grid_png=out_png,
                stl_path=stl_path,
                mode=mode,
                compile_ms=comp.duration_ms,
                render_ms=render_ms,
                stitch_ms=0.0,
                total_ms=total_ms,
                bounding_box=audit.bounding_box,
                audit=audit,
                warnings=warnings,
                errors=errors,
            )

        t_stitch = time.perf_counter()
        stitch_views(view_pngs, out_png, bounding_box=audit.bounding_box, mode=mode)
        stitch_ms = round((time.perf_counter() - t_stitch) * 1000.0, 2)

    total_ms = round((time.perf_counter() - t_total) * 1000.0, 2)
    return VisionGridResult(
        ok=True,
        grid_png=out_png,
        stl_path=stl_path,
        mode=mode,
        compile_ms=comp.duration_ms,
        render_ms=render_ms,
        stitch_ms=stitch_ms,
        total_ms=total_ms,
        bounding_box=audit.bounding_box,
        audit=audit,
        warnings=warnings,
        errors=[],
    )
