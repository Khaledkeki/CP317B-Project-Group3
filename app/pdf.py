"""Minimal text-table PDF writer for report exports (no third-party library needed).

Produces a valid PDF 1.4 file using the built-in Helvetica and Courier fonts.
Text is limited to Latin-1; other characters are replaced with "?".
"""

PAGE_WIDTH, PAGE_HEIGHT = 612, 792  # US Letter, in points
MARGIN = 54
LINE = 14


def _escape(text: str) -> str:
    text = text.encode("latin-1", "replace").decode("latin-1")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def table_lines(headers: list[str], rows: list[list], align_right: set[int]) -> list[str]:
    """Format a monospace table: header, rule, rows."""
    cells = [[str(value) for value in row] for row in rows]
    widths = [max([len(headers[i])] + [len(row[i]) for row in cells]) for i in range(len(headers))]

    def fmt(row):
        return "  ".join(value.rjust(widths[i]) if i in align_right else value.ljust(widths[i])
                         for i, value in enumerate(row))
    return [fmt(headers), "-" * len(fmt(headers))] + [fmt(row) for row in cells]


def build_pdf(title: str, subtitle_lines: list[str], table: list[str], footer: str) -> bytes:
    """One title, a few subtitle lines, then a monospace table that flows across pages."""
    usable = (PAGE_HEIGHT - 2 * MARGIN) // LINE
    first_page_rows = usable - 3 - len(subtitle_lines)
    chunks = [table[:first_page_rows]]
    rest = table[first_page_rows:]
    while rest:
        chunks.append(table[:2] + rest[:usable - 4])  # repeat the header row on later pages
        rest = rest[usable - 4:]
    pages = []
    for number, chunk in enumerate(chunks, start=1):
        y = PAGE_HEIGHT - MARGIN
        ops = []
        if number == 1:
            ops.append(f"BT /F1 18 Tf {MARGIN} {y} Td ({_escape(title)}) Tj ET")
            y -= LINE * 2
            for line in subtitle_lines:
                ops.append(f"BT /F1 10 Tf {MARGIN} {y} Td ({_escape(line)}) Tj ET")
                y -= LINE
            y -= LINE // 2
        for line in chunk:
            ops.append(f"BT /F2 9 Tf {MARGIN} {y} Td ({_escape(line)}) Tj ET")
            y -= LINE
        ops.append(f"BT /F1 8 Tf {MARGIN} {MARGIN // 2} Td ({_escape(f'{footer}  |  Page {number} of {len(chunks)}')}) Tj ET")
        pages.append("\n".join(ops).encode("latin-1"))

    objects: list[bytes] = []
    page_count = len(pages)
    font_regular, font_mono = 3, 4
    page_ids = [5 + 2 * index for index in range(page_count)]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{' '.join(f'{pid} 0 R' for pid in page_ids)}] /Count {page_count} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
    for index, content in enumerate(pages):
        page_id = page_ids[index]
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
            f"/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_mono} 0 R >> >> "
            f"/Contents {page_id + 1} 0 R >>".encode())
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")

    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    output += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(output)
