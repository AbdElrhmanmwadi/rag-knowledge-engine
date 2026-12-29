"""Read a file into plain blocks, and write translated blocks as a Word document."""
import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field

import fitz
from bs4 import BeautifulSoup
from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

RTL_LANGUAGES = {"ar", "fa", "he", "ur"}
MAX_IMAGE_WIDTH = Inches(6)
IMAGE_DPI = 170

_BULLET = re.compile(r"^\s*(?:[•●▪■◦○‣∙·–]|o(?=\s+\S))\s*")
_NUMBERED = re.compile(r"^\s*(?:\d{1,2}[.)]|[a-z][.)])\s+\S")
_DOT_LEADER = re.compile(r"\s*\.(?:\s?\.){3,}\s*")
_SENTENCE_END = re.compile(r"[.!?؟:;؛]['\"”)\]]*$")
_PAGE_NUMBER = re.compile(r"^(?:page\s*)?[\divxlc]+(?:\s*(?:/|of)\s*\d+)?$", re.IGNORECASE)


@dataclass
class Block:
    kind: str  # heading, paragraph, bullet, table or image
    text: str = ""
    level: int = 1
    bold_lead: bool = False  # the original starts with a bold "Term:"
    rows: list[list[str]] = field(default_factory=list)
    image: bytes = b""
    width: float = 0.0  # points


# --- reading -----------------------------------------------------------------


def read_blocks(file_bytes: bytes, extension: str) -> list[Block]:
    """Blocks of any supported file except .docx, which is translated in place."""
    if extension == ".pdf":
        return _read_pdf(file_bytes)
    text = file_bytes.decode("utf-8-sig", errors="replace")
    if extension == ".csv":
        rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
        return [_table(rows)] if rows else []
    if extension == ".html":
        return _read_html(text)
    return _read_text(text, markdown=extension == ".md")


def _table(rows: list[list]) -> Block:
    width = max(len(row) for row in rows)
    cells = [[_unwrap(str(cell or "")) for cell in row] + [""] * (width - len(row)) for row in rows]
    # Merged cells in a PDF leave columns with nothing in them.
    used = [column for column in range(width) if any(row[column] for row in cells)]
    return Block("table", rows=[[row[column] for column in used] for row in cells])


def _unwrap(text: str) -> str:
    """Undo line wrapping, keeping a new line only after the end of a sentence."""
    result = ""
    for line in filter(None, (line.strip() for line in text.splitlines())):
        if result:
            result += "\n" if _SENTENCE_END.search(result) and result[-1] != ":" else "" if result[-1] == "-" else " "
        result += line
    return result


def _read_text(text: str, markdown: bool) -> list[Block]:
    blocks = []
    for part in re.split(r"\n\s*\n", text):
        for line in part.splitlines():
            line = line.strip()
            heading = re.match(r"^(#{1,6})\s+(.*)", line) if markdown else None
            bullet = re.match(r"^[-*•]\s+(.*)", line)
            if heading:
                blocks.append(Block("heading", heading[2], level=min(len(heading[1]), 3)))
            elif bullet:
                blocks.append(Block("bullet", bullet[1]))
            elif line:
                blocks.append(Block("paragraph", line))
    return blocks


def _read_html(text: str) -> list[Block]:
    soup = BeautifulSoup(text, "lxml")
    for tag in soup(["script", "style", "noscript", "template", "head"]):
        tag.decompose()
    names = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table", "pre", "blockquote"]
    blocks = []
    for tag in soup.find_all(names):
        if tag.find_parent(names):
            continue
        if tag.name == "table":
            rows = [[c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])] for row in tag.find_all("tr")]
            rows = [row for row in rows if any(row)]
            if rows:
                blocks.append(_table(rows))
        elif content := tag.get_text(" ", strip=True):
            if tag.name[0] == "h":
                blocks.append(Block("heading", content, level=min(int(tag.name[1]), 3)))
            else:
                blocks.append(Block("bullet" if tag.name == "li" else "paragraph", content))
    return blocks or _read_text(soup.get_text("\n"), markdown=False)


@dataclass
class _Line:
    text: str
    size: float
    bold: bool
    bold_lead: bool
    box: fitz.Rect
    block: int


def _pdf_lines(page: fitz.Page) -> tuple[list[_Line], list[tuple[fitz.Rect, Block]]]:
    """Visual lines of a page in reading order, and its pictures with their position."""
    lines, pictures = [], []
    for number, block in enumerate(page.get_text("dict")["blocks"]):
        if block["type"] == 1:
            box = fitz.Rect(block["bbox"])
            if box.width > 24 and box.height > 24:
                pictures.append(box)
            continue
        rows: list[list[dict]] = []
        for line in block["lines"]:
            box = fitz.Rect(line["bbox"])
            # A bullet and its text come as two lines at the same height.
            if rows and abs(rows[-1][0]["box"].y1 - box.y1) < box.height * 0.4:
                rows[-1].append({"box": box, "spans": line["spans"]})
            else:
                rows.append([{"box": box, "spans": line["spans"]}])
        for row in rows:
            spans = [span for part in row for span in part["spans"]]
            text = re.sub(r"\s+", " ", "".join(span["text"] for span in spans)).strip()
            words = [span for span in spans if re.search(r"\w", span["text"])]
            if not text:
                continue
            box = fitz.Rect(row[0]["box"])
            for part in row[1:]:
                box |= part["box"]
            is_bold = [bool(span["flags"] & 16) or "bold" in span["font"].lower() for span in words]
            lead = ""
            for span, bold in zip(words, is_bold):
                if not bold:
                    break
                lead += span["text"]
            lines.append(_Line(
                text=text,
                size=max((span["size"] for span in words), default=spans[0]["size"]),
                bold=bool(words) and all(is_bold),
                bold_lead=lead.rstrip().endswith(":"),
                box=box,
                block=number,
            ))
    page_area = abs(page.rect)
    images = []
    for box in pictures:
        box &= page.rect
        if box.is_empty or (lines and abs(box) > page_area * 0.8):
            continue  # a page background, or a scan under its own text layer
        # Taken from the page as it looks: the raw image loses transparency and labels drawn over it.
        png = page.get_pixmap(clip=box, dpi=IMAGE_DPI).tobytes("png")
        images.append((box, Block("image", image=png, width=box.width)))
    return lines, images


def _read_pdf(file_bytes: bytes) -> list[Block]:
    with fitz.open(stream=file_bytes, filetype="pdf") as pdf:
        pages = []
        for page in pdf:
            lines, images = _pdf_lines(page)
            tables = []
            for table in page.find_tables().tables:
                rows = [row for row in table.extract() if any((cell or "").strip() for cell in row)]
                if len(rows) > 1 and table.col_count > 1:
                    tables.append((fitz.Rect(table.bbox), _table(rows)))
            for box, _ in tables:
                lines = [line for line in lines if not box.contains(line.box.tl + (line.box.br - line.box.tl) * 0.5)]
            pages.append((page.rect.height, lines, tables + images))

    sizes = Counter()
    margins = Counter()
    for height, lines, _ in pages:
        for line in lines:
            sizes[round(line.size, 1)] += len(line.text)
        margins.update({_margin_key(line) for line in lines if _in_margin(line, height)})
    if not sizes:
        return []
    body = sizes.most_common(1)[0][0]
    larger = sorted({size for size in sizes if size > body * 1.1}, reverse=True)
    repeated = {key for key, count in margins.items() if count >= max(3, len(pages) * 0.3)}

    blocks: list[Block] = []
    for height, lines, others in pages:
        previous: _Line | None = None
        others = sorted(others, key=lambda item: item[0].y0)
        for line in lines:
            if _in_margin(line, height) and (_margin_key(line) in repeated or _PAGE_NUMBER.match(line.text)):
                continue
            while others and others[0][0].y0 < line.box.y0:
                blocks.append(others.pop(0)[1])
                previous = None
            _add_line(blocks, line, previous, body, larger)
            previous = line
        blocks.extend(block for _, block in others)
    return blocks


def _in_margin(line: _Line, height: float) -> bool:
    return line.box.y1 < height * 0.1 or line.box.y0 > height * 0.9


def _margin_key(line: _Line) -> str:
    return re.sub(r"\d+", "#", line.text)


def _add_line(blocks: list[Block], line: _Line, previous: _Line | None, body: float, larger: list[float]) -> None:
    text = _DOT_LEADER.sub(" … ", line.text)
    last = blocks[-1] if blocks else None
    bullet = _BULLET.match(text)
    starts_item = bool(bullet or _NUMBERED.match(text))
    size = round(line.size, 1)
    heading = not bullet and len(text) < 200 and "…" not in text and (size in larger or (line.bold and not _SENTENCE_END.search(text)))

    if last and last.text and not starts_item:
        if previous is None:
            # The sentence goes on after a page break.
            joins = last.kind in ("paragraph", "bullet") and not heading \
                and not _SENTENCE_END.search(last.text) and text[:1].islower()
        else:
            gap = line.box.y0 - previous.box.y1
            same_look = abs(previous.size - line.size) < 0.6 and (last.kind == "heading") == heading
            ended = previous.block == line.block and _SENTENCE_END.search(previous.text) \
                and previous.box.x1 < line.box.x1 - 60 and line.box.x0 > previous.box.x0 + 8
            joins = same_look and gap < line.box.height * 0.35 and not ended and not re.search(r"… \S+$", last.text)
        if joins:
            last.text += ("" if last.text.endswith("-") else " ") + text
            return

    if heading:
        level = min(larger.index(size) + 1, 3) if size in larger else 3
        blocks.append(Block("heading", text, level=level))
    elif bullet:
        blocks.append(Block("bullet", text[bullet.end():], level=2 if text.lstrip()[0] in "o◦○–" else 1,
                            bold_lead=line.bold_lead))
    else:
        blocks.append(Block("paragraph", text, bold_lead=line.bold_lead))


# --- writing -----------------------------------------------------------------


def block_texts(blocks: list[Block]) -> list[str]:
    """Every translatable text, in the order `write_docx` expects them back."""
    texts = []
    for block in blocks:
        if block.kind == "table":
            texts.extend(cell for row in block.rows for cell in row)
        elif block.kind != "image":
            texts.append(block.text)
    return texts


def write_docx(blocks: list[Block], texts: list[str], language: str) -> bytes:
    remaining = iter(texts)
    document = Document()
    document.styles["Normal"].font.name = "Arial"
    document.styles["Normal"].font.size = Pt(11)
    for block in blocks:
        if block.kind == "image":
            _add_image(document, block)
        elif block.kind == "table":
            table = document.add_table(rows=0, cols=len(block.rows[0]), style="Table Grid")
            for _ in block.rows:
                for cell in table.add_row().cells:
                    cell.text = next(remaining)
        elif block.kind == "heading":
            document.add_heading(next(remaining), level=block.level)
        else:
            style = {1: "List Bullet", 2: "List Bullet 2"}[block.level] if block.kind == "bullet" else None
            paragraph = document.add_paragraph(style=style)
            text = next(remaining)
            lead, colon, rest = text.partition(":")
            if block.bold_lead and colon and rest:
                paragraph.add_run(lead + colon).bold = True
                paragraph.add_run(rest)
            else:
                paragraph.add_run(text)
    set_direction(document, language)
    return _save(document)


def _add_image(document: DocxDocument, block: Block) -> None:
    width = min(Pt(block.width), MAX_IMAGE_WIDTH)
    document.add_picture(io.BytesIO(block.image), width=width)


class DocxText:
    """The paragraphs of a Word file, replaced where they are so the layout stays."""

    def __init__(self, file_bytes: bytes):
        self.document = Document(io.BytesIO(file_bytes))
        self._paragraphs = []
        for root in _roots(self.document):
            for paragraph in root.iter(qn("w:p")):
                pieces = [
                    text
                    for run in paragraph.xpath("./w:r | ./w:hyperlink/w:r | ./w:ins/w:r | ./w:sdt//w:r")
                    for text in run.findall(qn("w:t"))
                ]
                if any(piece.text for piece in pieces):
                    self._paragraphs.append(pieces)

    @property
    def texts(self) -> list[str]:
        return ["".join(piece.text or "" for piece in pieces) for pieces in self._paragraphs]

    def save(self, texts: list[str], language: str) -> bytes:
        for pieces, original, text in zip(self._paragraphs, self.texts, texts, strict=True):
            if text == original:
                continue
            # The longest piece decides the look; the first may be a bold number.
            target = max(pieces, key=lambda piece: len(piece.text or ""))
            for piece in pieces:
                piece.text = text if piece is target else ""
            target.set(qn("xml:space"), "preserve")
        set_direction(self.document, language)
        return _save(self.document)


def _roots(document: DocxDocument) -> list:
    roots = [document.element.body]
    for section in document.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                roots.append(part._element)
    return roots


def set_direction(document: DocxDocument, language: str) -> None:
    rtl = language.split("-")[0].lower() in RTL_LANGUAGES
    for root in _roots(document):
        for paragraph in root.iter(qn("w:p")):
            _set_flag(paragraph.get_or_add_pPr(), "w:bidi", rtl)
        for run in root.iter(qn("w:r")):
            text = "".join(piece.text or "" for piece in run.findall(qn("w:t")))
            if text:
                _set_flag(run.get_or_add_rPr(), "w:rtl", rtl and bool(re.search(r"[\u0590-\u08ff]", text)))
        for properties in root.iter(qn("w:tblPr")):
            _set_flag(properties, "w:bidiVisual", rtl)


# What may come after each flag; Word rejects files with these out of order.
_AFTER = {
    "w:bidi": ("w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents",
               "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment", "w:textboxTightWrap",
               "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange"),
    "w:rtl": ("w:cs", "w:em", "w:lang", "w:eastAsianLayout", "w:specVanish", "w:oMath", "w:rPrChange"),
    "w:bidiVisual": ("w:tblStyleRowBandSize", "w:tblStyleColBandSize", "w:tblW", "w:jc", "w:tblCellSpacing",
                     "w:tblInd", "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook",
                     "w:tblCaption", "w:tblDescription", "w:tblPrChange"),
}


def _set_flag(properties, name: str, on: bool) -> None:
    for old in properties.findall(qn(name)):
        properties.remove(old)
    if on:
        properties.insert_element_before(OxmlElement(name), *_AFTER[name])


def _save(document: DocxDocument) -> bytes:
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()
