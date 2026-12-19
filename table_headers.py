"""Check a single Document Parse table against its pipe-delimited Markdown."""

import re
from dataclasses import dataclass
from functools import cache
from xml.etree import ElementTree as ET

# Limits on the expanded grid, not the number of tags in the input.
MAX_COLUMNS = 256
MAX_CELLS = 100_000


class NeedsReview(ValueError):
    """A reason code safe to include in a report without quoting cell text."""

    def __init__(self, reason: str, **position: int):
        super().__init__(reason)
        self.position = position


@dataclass(frozen=True)
class Table:
    columns: list[tuple[str, ...]]
    rows: list[list[str | None]]
    body_spans: list[dict[str, int]]
    header_rows: int


def _span(cell: ET.Element, name: str) -> int:
    values = [v for k, v in cell.attrib.items() if k.lower() == name]
    if len(values) > 1:
        raise NeedsReview("invalid_span")
    value = values[0] if values else "1"
    if not re.fullmatch(r"[1-9][0-9]{0,5}", value):
        raise NeedsReview("invalid_span")
    return int(value)


def _expand_spans(section: ET.Element) -> list[list[ET.Element]]:
    """Keep references to the original cells so a rowspan has one identity."""
    if not len(section):
        raise NeedsReview("empty_header" if section.tag == "thead" else "empty_body")
    if len(section) > MAX_CELLS:
        raise NeedsReview("oversize_grid")

    slots: list[dict[int, ET.Element]] = [{} for _ in section]
    width = 0
    for y, row in enumerate(section):
        if row.tag != "tr":
            raise NeedsReview("unexpected_markup")
        x = 0
        for cell in row:
            if cell.tag not in ("th", "td") or any(
                child.tag != "br" or len(child) for child in cell
            ):
                raise NeedsReview("unexpected_markup")
            while x in slots[y]:
                x += 1
            right = x + _span(cell, "colspan")
            bottom = y + _span(cell, "rowspan")
            if bottom > len(section):
                raise NeedsReview("span_outside_section")
            if right > MAX_COLUMNS or right * len(section) > MAX_CELLS:
                raise NeedsReview("oversize_grid")
            for r in range(y, bottom):
                for c in range(x, right):
                    if c in slots[r]:
                        raise NeedsReview("overlapping_cells")
                    slots[r][c] = cell
            x = right
            width = max(width, right)

    if not width or any(len(row) != width for row in slots):
        raise NeedsReview("ragged_grid")
    return [[row[col] for col in range(width)] for row in slots]


def _sections(html: str) -> tuple[ET.Element, ET.Element]:
    # The cache may have a leading line break. Reject malformed fragments
    # instead of letting a forgiving HTML parser insert or move cells.
    fragment = re.sub(r"<br\s*/?>", "<br/>", html, flags=re.IGNORECASE)
    try:
        root = ET.fromstring(f"<fragment>{fragment}</fragment>".replace("&nbsp;", "&#160;"))
    except (ET.ParseError, UnicodeEncodeError) as exc:
        raise NeedsReview("unsupported_html") from exc
    if len(root.findall(".//table")) > 1:
        raise NeedsReview("multiple_tables")
    for node in root.iter():
        if node.tag in ("th", "td"):
            continue
        if (node.text or "").strip() or any((child.tail or "").strip() for child in node):
            raise NeedsReview("text_outside_cells")
    tables = [node for node in root if node.tag != "br" or len(node)]
    if len(tables) != 1 or tables[0].tag != "table":
        raise NeedsReview("unexpected_markup")
    table = tables[0]
    if [child.tag for child in table] != ["thead", "tbody"]:
        raise NeedsReview("missing_sections")
    return table[0], table[1]


def _markdown_rows(markdown: str) -> list[list[str]]:
    """Read only the cache's pipe table dialect. Never infer missing cells."""
    # Split CR, LF and CRLF, but keep Unicode separators within cell text.
    lines = re.split(r"\r\n?|\n", markdown.strip())
    if len(lines) < 3 or r"\|" in markdown:
        raise NeedsReview("unsupported_markdown")
    rows = []
    for line in lines:
        line = line.strip()
        if len(line) < 2 or not (line.startswith("|") and line.endswith("|")):
            raise NeedsReview("unsupported_markdown")
        rows.append([" ".join(cell.split()) for cell in line[1:-1].split("|")])
    separator = rows.pop(1)
    if len(separator) != len(rows[0]) or not all(
        re.fullmatch(r":?-{3,}:?", cell) for cell in separator
    ):
        raise NeedsReview("invalid_separator")
    return rows


def _normalized_cell_text(cell: ET.Element) -> str:
    return " ".join(" ".join(cell.itertext()).split())


def check_table(html: str, markdown: str) -> Table:
    """Compare positions in both formats. Only the HTML defines header depth."""
    head, body = _sections(html)
    header_grid = _expand_spans(head)
    body_grid = _expand_spans(body)
    markdown_rows = _markdown_rows(markdown)
    width = len(header_grid[0])
    header_depth = len(header_grid)
    if len(body_grid[0]) != width or len(markdown_rows) != header_depth + len(body_grid):
        raise NeedsReview("shape_mismatch")

    # A large span may occupy thousands of slots. Normalize once per source cell.
    cell_text = cache(_normalized_cell_text)
    row_pairs = zip(header_grid + body_grid, markdown_rows, strict=True)
    for i, (html_row, markdown_row) in enumerate(row_pairs):
        if len(markdown_row) != width:
            raise NeedsReview("shape_mismatch")
        for j, cell in enumerate(html_row):
            if cell_text(cell) != markdown_row[j]:
                if i < header_depth:
                    raise NeedsReview("header_mismatch", row=i, column=j)
                raise NeedsReview("body_mismatch", row=i - header_depth, column=j)

    columns = []
    for column in zip(*header_grid, strict=True):
        # Equal labels in distinct cells are still different header levels.
        labels = tuple(
            cell_text(cell) for i, cell in enumerate(column)
            if i == 0 or cell is not column[i - 1]
        )
        if not all(labels):
            raise NeedsReview("blank_header")
        columns.append(labels)

    # A repeated value from one merged cell isn't a second measurement.
    # Keep its anchor and geometry. An actual empty string remains distinct.
    body_rows: list[list[str | None]] = []
    body_spans = []
    for r, row in enumerate(body_grid):
        output_row: list[str | None] = []
        for c, cell in enumerate(row):
            if (r and cell is body_grid[r - 1][c]) or (c and cell is row[c - 1]):
                output_row.append(None)
                continue
            output_row.append(markdown_rows[header_depth + r][c])
            rowspan, colspan = _span(cell, "rowspan"), _span(cell, "colspan")
            if rowspan > 1 or colspan > 1:
                body_spans.append({"row": r, "column": c, "rowspan": rowspan, "colspan": colspan})
        body_rows.append(output_row)
    return Table(columns, body_rows, body_spans, header_depth)
