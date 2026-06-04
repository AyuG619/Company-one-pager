"""
renderer.py — Stage 4: Renderer.

Layout and styling matched to the GPIL example one-pager.
"""
import os
import re
import json
import tempfile
import requests
from pathlib import Path
from typing import Dict, Any, Optional
from src.utils.logger import get_logger
from src.orchestrator import CompanyProfile

try:
    from pptx import Presentation
    from pptx.util import Inches, Pt, Emu
    from pptx.enum.text import PP_ALIGN
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from lxml import etree
except ImportError:
    Presentation = None

log = get_logger("renderer")

# ── Colours ───────────────────────────────────────────────────────────────────
NAVY    = RGBColor(0x1A, 0x38, 0x62)   # header bars — close to example ACCENT_1
GREY_BG = RGBColor(0xF9, 0xF9, 0xF9)  # overview box background
WHITE   = RGBColor(0xFF, 0xFF, 0xFF)
ALT_ROW = RGBColor(0xF0, 0xF4, 0xFA)  # alternating table row tint

# ── Exact coordinates from example one-pager ─────────────────────────────────
TITLE_L, TITLE_T, TITLE_W, TITLE_H         = 0.56, 0.18, 12.39, 0.30
HDR_H                                       = 0.29   # all section header bars
LEFT_L, LEFT_W                              = 0.56, 6.65
RIGHT_L, RIGHT_W                            = 7.31, 5.64
CONTENT_T                                   = 0.87   # top of header bars
OV_BOX_T, OV_BOX_H                         = 1.24, 3.72   # overview content box
FIN_T, FIN_W                               = 1.24, 5.82   # financial table
BOT_T                                       = 5.06   # bottom section header bars


# ── Helpers ───────────────────────────────────────────────────────────────────

def _strip_citation(text: str) -> str:
    """Remove [Source: ...] citation tags for display."""
    return re.sub(r"\s*\[Source:[^\]]+\]", "", text).strip()


def _clean(text: str) -> str:
    """Strip citations and any leading bullet/dash."""
    t = _strip_citation(text)
    return re.sub(r"^[•\-–]\s*", "", t).strip()


def _download_image(url: str, temp_dir: str, prefix: str) -> str:
    """Download image; returns path or '' on failure. Rejects tiny error images."""
    try:
        r = requests.get(url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200 and len(r.content) > 300:
            ext = url.split(".")[-1][:4].lower()
            if ext not in ("png", "jpg", "jpeg", "webp", "gif"):
                ext = "png"
            path = os.path.join(temp_dir, f"{prefix}.{ext}")
            with open(path, "wb") as f:
                f.write(r.content)
            return path
    except Exception:
        pass
    return ""


def _rounded_rect(slide, left_in, top_in, width_in, height_in,
                  fill_rgb: RGBColor, corner_pct: int = 8000):
    """
    Add a rounded rectangle shape.
    corner_pct: 0–50000 (50000 = fully rounded). 8000 ≈ 8% = small radius.
    """
    shape = slide.shapes.add_shape(
        1,   # start as rectangle; we patch to roundRect via XML
        Inches(left_in), Inches(top_in),
        Inches(width_in), Inches(height_in),
    )
    # Patch preset geometry to roundRect
    spPr = shape._element.spPr
    prstGeom = spPr.find(qn("a:prstGeom"))
    if prstGeom is not None:
        prstGeom.set("prst", "roundRect")
        avLst = prstGeom.find(qn("a:avLst"))
        if avLst is None:
            avLst = etree.SubElement(prstGeom, qn("a:avLst"))
        for gd in avLst.findall(qn("a:gd")):
            avLst.remove(gd)
        gd_elem = etree.SubElement(avLst, qn("a:gd"))
        gd_elem.set("name", "adj")
        gd_elem.set("fmla", f"val {corner_pct}")

    shape.fill.solid()
    shape.fill.fore_color.rgb = fill_rgb
    shape.line.fill.background()   # no border
    return shape


def _header_bar(slide, left_in, top_in, width_in, label: str,
                font_size_pt: float = 14.0):
    """Rounded rectangle section header — white bold text."""
    shape = _rounded_rect(slide, left_in, top_in, width_in, HDR_H,
                          fill_rgb=NAVY, corner_pct=10000)
    tf = shape.text_frame
    tf.word_wrap = False
    p = tf.paragraphs[0]
    p.space_before = Pt(2)
    p.space_after  = Pt(2)
    run = p.add_run()
    run.text = label
    run.font.bold  = True
    run.font.size  = Pt(font_size_pt)
    run.font.color.rgb = WHITE
    return shape


# ── Markdown ──────────────────────────────────────────────────────────────────

def save_markdown(data: Dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "one_pager.md"

    lines = []

    lines.append("## Company Overview")
    for b in data.get("company_overview", []):
        lines.append(f"- {_strip_citation(b)}")
    if not data.get("company_overview"):
        lines.append("- Not available in public sources.")
    lines.append("")

    lines.append("## Financial Highlights")
    fin   = data.get("financials", {})
    years = fin.get("years", [])
    if years:
        lines.append("| Particulars | " + " | ".join(years) + " |")
        lines.append("|---|" + "|".join(["---"] * len(years)) + "|")
        for m in fin.get("metrics", []):
            lines.append("| " + m["name"] + " | " + " | ".join(m["values"]) + " |")
    else:
        lines.append("Not available in public sources.")
    lines.append("")

    lines.append("## Products & Services")
    shown = False
    for p in data.get("products", []):
        name = _clean(p.get("name", ""))
        if name and "not available" not in name.lower():
            lines.append(f"- {name}")
            shown = True
    if not shown:
        lines.append("- Not available in public sources.")
    lines.append("")

    lines.append("## Key Clients / Customers")
    shown = False
    for c in data.get("clients", []):
        name = _clean(c)
        if name and "not available" not in name.lower():
            lines.append(f"- {name}")
            shown = True
    if not shown:
        lines.append("- Not available in public sources.")
    lines.append("")

    lines.append("## Management & Board")
    shown = False
    for m in data.get("management", []):
        name = _clean(m)
        if name and "not available" not in name.lower():
            lines.append(f"- {name}")
            shown = True
    if not shown:
        lines.append("- Not available in public sources.")

    out_file.write_text("\n".join(lines), encoding="utf-8")
    log.info(f"[Stage 4] Saved Markdown to {out_file}")
    return out_file


# ── PPTX ──────────────────────────────────────────────────────────────────────

def save_pptx(data: Dict[str, Any], profile: CompanyProfile,
              out_dir: Path) -> Optional[Path]:
    if Presentation is None:
        log.error("[Stage 4] python-pptx not installed.")
        return None

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "one_pager.pptx"
    temp_dir = tempfile.mkdtemp()

    prs = Presentation()
    prs.slide_width  = Inches(13.333)
    prs.slide_height = Inches(7.5)

    slide = prs.slides.add_slide(prs.slide_layouts[6])   # blank

    # ── Title ─────────────────────────────────────────────────────────────────
    tb = slide.shapes.add_textbox(
        Inches(TITLE_L), Inches(TITLE_T), Inches(TITLE_W), Inches(TITLE_H)
    )
    tf = tb.text_frame
    p  = tf.paragraphs[0]
    run = p.add_run()
    run.text = f'{profile.canonical_name}  —  Company Overview'
    run.font.bold  = True
    run.font.size  = Pt(16)
    run.font.color.rgb = NAVY

    # thin rule
    rule = slide.shapes.add_shape(
        1, Inches(TITLE_L), Inches(TITLE_T + TITLE_H + 0.04),
        Inches(TITLE_W), Inches(0.03)
    )
    rule.fill.solid()
    rule.fill.fore_color.rgb = NAVY
    rule.line.fill.background()

    # ── Section headers ───────────────────────────────────────────────────────
    _header_bar(slide, LEFT_L,  CONTENT_T, LEFT_W,  "Company Overview")
    _header_bar(slide, RIGHT_L, CONTENT_T, RIGHT_W, "Financial Overview (In INR Cr)")
    _header_bar(slide, LEFT_L,  BOT_T,     LEFT_W,  "Select Products")
    _header_bar(slide, RIGHT_L, BOT_T,     RIGHT_W, "Select Clients")

    # ── Company Overview box ──────────────────────────────────────────────────
    ov_shape = _rounded_rect(
        slide, LEFT_L, OV_BOX_T, LEFT_W, OV_BOX_H,
        fill_rgb=GREY_BG, corner_pct=5000
    )
    tf = ov_shape.text_frame
    tf.word_wrap = True

    # Set internal margins to match example spacing
    tf.margin_left   = Emu(int(0.12 * 914400))
    tf.margin_right  = Emu(int(0.12 * 914400))
    tf.margin_top    = Emu(int(0.08 * 914400))
    tf.margin_bottom = Emu(int(0.08 * 914400))

    bullets = data.get("company_overview", [])
    BULLET_CHAR = "§"   # matches example exactly

    for i, bullet in enumerate(bullets):
        p = tf.add_paragraph() if i > 0 else tf.paragraphs[0]
        p.level = 0
        p.space_before = Pt(1.8)
        p.space_after  = Pt(1.8)

        # Set bullet character via XML (python-pptx doesn't expose this directly)
        pPr = p._p.get_or_add_pPr()
        # Remove any existing buNone
        for existing in pPr.findall(qn("a:buNone")):
            pPr.remove(existing)
        # Set bullet char element
        buChar = pPr.find(qn("a:buChar"))
        if buChar is None:
            buChar = etree.SubElement(pPr, qn("a:buChar"))
        buChar.set("char", BULLET_CHAR)

        run = p.add_run()
        run.text = _clean(bullet)
        run.font.size  = Pt(9.1)
        run.font.bold  = True
        run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)

    if not bullets:
        p = tf.paragraphs[0]
        run = p.add_run()
        run.text = "Not available in public sources."
        run.font.size = Pt(9.1)

    # ── Financial table ───────────────────────────────────────────────────────
    fin     = data.get("financials", {})
    years   = fin.get("years", [])
    metrics = fin.get("metrics", [])

    # Inject Revenue Growth % row if we have revenue data
    enhanced_metrics = []
    rev_row = None
    for m in metrics:
        enhanced_metrics.append(m)
        if m["name"].startswith("Revenue"):
            rev_row = m
            # Calculate YoY growth
            vals = m["values"]
            growth_vals = ["N/A"]
            for j in range(1, len(vals)):
                try:
                    prev = float(re.sub(r"[^\d.\-]", "", vals[j-1]))
                    curr = float(re.sub(r"[^\d.\-]", "", vals[j]))
                    if prev != 0:
                        pct = round((curr - prev) / abs(prev) * 100)
                        growth_vals.append(f"{'+' if pct > 0 else ''}{pct}%")
                    else:
                        growth_vals.append("N/A")
                except Exception:
                    growth_vals.append("N/A")
            # pad to same length
            while len(growth_vals) < len(vals):
                growth_vals.append("N/A")
            enhanced_metrics.append({"name": "Revenue Growth %", "values": growth_vals})

    if years and enhanced_metrics:
        rows = len(enhanced_metrics) + 1
        cols = len(years) + 1
        ROW_H = Inches(0.30)
        tbl_h = ROW_H * rows
        tbl_shape = slide.shapes.add_table(
            rows, cols,
            Inches(RIGHT_L), Inches(FIN_T),
            Inches(FIN_W), tbl_h,
        )
        tbl = tbl_shape.table

        # Column widths: label col wider
        tbl.columns[0].width = Inches(1.85)
        col_w = Inches((FIN_W - 1.85) / max(len(years), 1))
        for c in range(1, cols):
            tbl.columns[c].width = col_w

        # Header row
        tbl.cell(0, 0).text = "Particulars"
        for j, yr in enumerate(years):
            tbl.cell(0, j + 1).text = yr
        for c in range(cols):
            cell = tbl.cell(0, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY
            for para in cell.text_frame.paragraphs:
                para.font.bold  = True
                para.font.size  = Pt(9)
                para.font.color.rgb = WHITE
                para.alignment = PP_ALIGN.CENTER if c > 0 else PP_ALIGN.LEFT

        # Data rows
        for r, metric in enumerate(enhanced_metrics, start=1):
            tbl.cell(r, 0).text = metric["name"]
            for c, val in enumerate(metric["values"], start=1):
                if c <= len(years):
                    tbl.cell(r, c).text = val if val else "N/A"

            # Alternate row shading
            if r % 2 == 0:
                for c in range(cols):
                    tbl.cell(r, c).fill.solid()
                    tbl.cell(r, c).fill.fore_color.rgb = ALT_ROW

            for c in range(cols):
                for para in tbl.cell(r, c).text_frame.paragraphs:
                    para.font.size = Pt(9)
                    para.alignment = PP_ALIGN.CENTER if c > 0 else PP_ALIGN.LEFT

        # Fix row heights
        for r in range(rows):
            tbl.rows[r].height = ROW_H

    elif not years:
        tb2 = slide.shapes.add_textbox(
            Inches(RIGHT_L), Inches(FIN_T + 0.15), Inches(RIGHT_W), Inches(0.4)
        )
        tb2.text_frame.paragraphs[0].text = "Not available in public sources."
        tb2.text_frame.paragraphs[0].font.size = Pt(9.1)

    # ── Products ──────────────────────────────────────────────────────────────
    products = [
        p for p in data.get("products", [])
        if _clean(p.get("name", "")).lower() not in ("", "not available in public sources")
    ][:5]

    # Match example: images at T≈5.57, labels at T=6.59
    # Space evenly across LEFT_W starting at LEFT_L
    PROD_IMG_T  = BOT_T + HDR_H + 0.15
    PROD_LBL_T  = 6.59
    PROD_ITEM_W = LEFT_W / max(len(products), 1) if products else LEFT_W
    PROD_IMG_H  = PROD_LBL_T - PROD_IMG_T - 0.08

    for idx, prod in enumerate(products):
        name    = _clean(prod.get("name", ""))
        p_left  = LEFT_L + idx * PROD_ITEM_W
        img_w   = min(PROD_ITEM_W - 0.15, 1.4)
        img_l   = p_left + (PROD_ITEM_W - img_w) / 2

        # Try image
        img_url = prod.get("image_url")
        if not img_url and prod.get("notes"):
            try:
                img_url = json.loads(prod["notes"]).get("image_url")
            except Exception:
                pass

        if img_url and str(img_url).lower() not in ("null", "none", ""):
            path = _download_image(img_url, temp_dir, f"prod_{idx}")
            if path:
                try:
                    slide.shapes.add_picture(
                        path, Inches(img_l), Inches(PROD_IMG_T),
                        width=Inches(img_w), height=Inches(PROD_IMG_H)
                    )
                except Exception:
                    pass

        # Label — always shown
        tb_l = slide.shapes.add_textbox(
            Inches(p_left), Inches(PROD_LBL_T),
            Inches(PROD_ITEM_W), Inches(0.25)
        )
        lp = tb_l.text_frame.paragraphs[0]
        lp.text = name
        lp.font.size  = Pt(8.5)
        lp.font.bold  = True
        lp.font.color.rgb = NAVY
        lp.alignment  = PP_ALIGN.CENTER

    if not products:
        tb_na = slide.shapes.add_textbox(
            Inches(LEFT_L + 0.15), Inches(PROD_IMG_T),
            Inches(LEFT_W), Inches(0.4)
        )
        tb_na.text_frame.paragraphs[0].text = "Not available in public sources."
        tb_na.text_frame.paragraphs[0].font.size = Pt(9.1)

    # ── Clients ───────────────────────────────────────────────────────────────
    # Layout: 4 per row, 2 rows max — favicon + name below
    # Matches example's right-bottom region: L=7.31 T=5.35 W=5.64 H=1.9
    clients = [
        c for c in data.get("clients", [])
        if _clean(c).lower() not in ("", "not available in public sources")
    ][:8]

    CLI_AREA_T   = BOT_T + HDR_H + 0.08
    CLI_AREA_H   = 7.5 - CLI_AREA_T - 0.1
    LOGO_SIZE    = 0.52
    LABEL_H      = 0.22
    CELL_H       = LOGO_SIZE + LABEL_H + 0.08
    CELL_W       = RIGHT_W / 4

    for i, client in enumerate(clients):
        name   = _clean(client)
        col    = i % 4
        row    = i // 4

        c_left = RIGHT_L + col * CELL_W
        c_top  = CLI_AREA_T + row * CELL_H

        # Domain for favicon
        domain = (
            name
            .replace("Limited", "").replace("Ltd.", "").replace("Ltd", "")
            .replace("Private", "").replace("Pvt", "").replace("Inc", "")
            .replace("Corp", "").replace("Corporation", "")
            .strip().replace(" ", "").lower()
        ) + ".com"

        favicon = f"https://www.google.com/s2/favicons?domain={domain}&sz=64"
        path = _download_image(favicon, temp_dir, f"cli_{i}")

        logo_l = c_left + (CELL_W - LOGO_SIZE) / 2
        if path:
            try:
                slide.shapes.add_picture(
                    path, Inches(logo_l), Inches(c_top),
                    width=Inches(LOGO_SIZE), height=Inches(LOGO_SIZE)
                )
            except Exception:
                pass

        # Name label — always shown
        tb_c = slide.shapes.add_textbox(
            Inches(c_left), Inches(c_top + LOGO_SIZE + 0.03),
            Inches(CELL_W), Inches(LABEL_H)
        )
        lp = tb_c.text_frame.paragraphs[0]
        lp.text = name
        lp.font.size  = Pt(7.5)
        lp.font.bold  = True
        lp.font.color.rgb = NAVY
        lp.alignment  = PP_ALIGN.CENTER

    if not clients:
        tb_na2 = slide.shapes.add_textbox(
            Inches(RIGHT_L + 0.15), Inches(CLI_AREA_T),
            Inches(RIGHT_W), Inches(0.4)
        )
        tb_na2.text_frame.paragraphs[0].text = "Not available in public sources."
        tb_na2.text_frame.paragraphs[0].font.size = Pt(9.1)

    prs.save(str(out_file))
    log.info(f"[Stage 4] Saved PPTX to {out_file}")
    return out_file