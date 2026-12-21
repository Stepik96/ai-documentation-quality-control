"""Compare measurable properties with an optional project-specific profile."""
import json
import os
from hashlib import sha256
from pathlib import Path

from docx.oxml.ns import qn
from docx.parts.image import ImagePart

from backend.infrastructure.docx_style_checks import style_chain


def inherited(direct, styles, key):
    value = getattr(direct, key)
    if value is not None:
        return value
    return next((getattr(s, key) for s in styles if getattr(s, key) is not None), None)


def compare_layout(doc, profile, emit):
    filename = os.getenv("DOCCHECK_REVIEW_CONFIG")
    if not filename:
        return
    settings = json.loads(Path(filename).read_text(encoding="utf-8")).get(profile, {})
    starts = [1] + [n + 1 for n, para in enumerate(doc.paragraphs, 1)
                    if para._p.xpath("./w:pPr/w:sectPr")]
    for i, section in enumerate(doc.sections, 1):
        anchor = f"p{starts[i-1]}" if i <= len(starts) and starts[i-1] <= len(doc.paragraphs) else ""
        for code, names in [(36, ("page_width", "page_height")),
                            (37, ("left_margin", "right_margin", "top_margin", "bottom_margin"))]:
            for name in names:
                length = getattr(section, name)
                expected = settings.get(name)
                if expected is not None and length is not None and abs(length.mm - expected) > 0.1:
                    emit(code, anchor, f"Секция {i} · {name} — {length.mm:.1f} мм, ожидается {expected} мм.")
    for i, table in enumerate(doc.tables, 1):
        if table.rows and "header_fill" in settings:
            for cell in table.rows[0].cells:
                fills = cell._tc.xpath("./w:tcPr/w:shd/@w:fill")
                if fills and fills[0] != settings["header_fill"]:
                    emit(27, f"t{i}", "Заливка шапки отличается от палитры.")
    logo = settings.get("logo_sha256")
    matched = False
    for i, p in enumerate(doc.paragraphs, 1):
        anchor = f"p{i}"
        for shape in p._p.xpath(".//wp:inline | .//wp:anchor"):
            blips = shape.xpath(".//*[local-name()='blip']")
            sizes = shape.xpath("./*[local-name()='extent']")
            if not blips or not sizes:
                continue
            part = doc.part.related_parts.get(blips[0].get(qn("r:embed")))
            if not isinstance(part, ImagePart):
                continue
            w, h = int(sizes[0].get("cx", 0)), int(sizes[0].get("cy", 0))
            if w <= 0 or h <= 0:
                continue
            if logo and i <= settings.get("title_paragraphs", 5) and sha256(part.blob).hexdigest() == logo:
                matched = True
                if abs((w / h) / (part.image.px_width / part.image.px_height) - 1) > .02:
                    emit(25, anchor, "Пропорции логотипа изменены более чем на 2%.")
            if "min_dpi" in settings and min(part.image.px_width / w, part.image.px_height / h) * 914400 < settings["min_dpi"]:
                emit(39, anchor, "Разрешение изображения ниже минимума профиля.")
        style = p.style
        if not style:
            continue
        spec = settings.get("styles", {}).get(style.style_id, {})
        if spec:
            for key in ("space_before", "space_after", "line_spacing"):
                val = inherited(p.paragraph_format, [s.paragraph_format for s in style_chain(style)], key)
                if key in spec and val is not None and abs(getattr(val, "pt", val) - spec[key]) > .01:
                    emit(31, anchor, "Интервалы отличаются от профиля абзаца.")
            for run in p.runs:
                fonts = [s.font for s in (*style_chain(run.style), *style_chain(style))]
                for key in ("name", "size"):
                    val = inherited(run.font, fonts, key)
                    if key in spec and val is not None and getattr(val, "pt", val) != spec[key]:
                        emit(30, anchor, "Шрифт или кегль отличается от профиля.")
                color = inherited(run.font.color, [f.color for f in fonts], "rgb")
                if "color" in spec and color and str(color) != spec["color"]:
                    emit(26 if style.style_id.startswith("Heading") else 29, anchor, "Цвет отличается от профиля.")
        for link in p.hyperlinks:
            for run in link.runs:
                rgb = inherited(run.font.color, [s.font.color for s in style_chain(run.style)], "rgb")
                if "link_color" in settings and rgb and str(rgb) != settings["link_color"]:
                    emit(28, anchor, "Цвет ссылки отличается от профиля.")
    if logo and not matched:
        emit(24, "p1" if doc.paragraphs else "", "На титуле не найден файл эталонного логотипа.")
