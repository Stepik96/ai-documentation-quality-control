import re

from docx.table import Table
from docx.text.hyperlink import Hyperlink
from docx.text.paragraph import Paragraph

from backend.domain.check import DocumentBlock, TableCell, TextRun

CAPTION = re.compile(r"^\s*(?:таблица|рисунок)\s+\d+", re.IGNORECASE)


def paragraph_id(number: int) -> str:
    return f"p{number}"


def table_id(number: int) -> str:
    return f"t{number}"


def cell_id(table_number: int, row_number: int, column: int) -> str:
    return f"t{table_number}-r{row_number}-c{column}"


def _runs(paragraph):
    runs = []
    for item in paragraph.iter_inner_content():
        inner = item.runs if isinstance(item, Hyperlink) else (item,)
        for run in inner:
            if run.text:
                runs.append(TextRun(run.text, bool(run.bold)))
    if not runs and paragraph.text:
        runs.append(TextRun(paragraph.text, False))
    return tuple(runs)


def _role(paragraph):
    style = paragraph.style
    name = style.name if style is not None else ""
    style_id = (style.style_id or "") if style is not None else ""
    if style_id.startswith("Heading") or name.startswith(("Heading", "Заголовок")):
        digits = "".join(char for char in f"{style_id}{name}" if char.isdigit())
        return "heading", int(digits or "1")
    if CAPTION.match(paragraph.text):
        return "caption", 0
    return "body", 0


def _cells(table, table_number):
    rows = []
    anchors = {}
    visited = set()
    for row_number, row in enumerate(table.rows, 1):
        cells = []
        for column, cell in enumerate(row.cells, row.grid_cols_before + 1):
            if cell._tc in visited:
                continue
            visited.add(cell._tc)
            identifier = cell_id(table_number, row_number, column)
            cells.append(TableCell(identifier, cell.text))
            for paragraph in cell.paragraphs:
                anchors[id(paragraph._p)] = identifier
        rows.append(tuple(cells))
    return tuple(rows), anchors


def project_document(document):
    blocks = []
    anchors = {}
    paragraph_number = 0
    table_number = 0
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            paragraph_number += 1
            identifier = paragraph_id(paragraph_number)
            role, level = _role(block)
            runs = _runs(block)
            blocks.append(DocumentBlock(identifier, "paragraph", role, block.text, level, runs))
            anchors[id(block._p)] = identifier
        elif isinstance(block, Table):
            table_number += 1
            identifier = table_id(table_number)
            rows, cell_anchors = _cells(block, table_number)
            text = "\n".join(cell.text for row in rows for cell in row)
            blocks.append(DocumentBlock(identifier, "table", "table", text, rows=rows))
            anchors.update(cell_anchors)
    return tuple(blocks), anchors
