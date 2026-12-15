"""Build a styled DOCX from the product flow Markdown document."""
from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor

ROOT = Path(r"C:\Users\LENOVO\Documents\Codex\SE-Development-Process-Agent-full-integration")
SRC = ROOT / "docs" / "产品流程与框架落地设计.md"
OUT = ROOT / "docs" / "产品流程与框架落地设计.docx"

NAVY = RGBColor(0x0B, 0x16, 0x2B)
BLUE = RGBColor(0x25, 0x63, 0xEB)
TEAL = RGBColor(0x0F, 0x76, 0x6E)
GRAY = RGBColor(0x5B, 0x67, 0x7A)
LIGHT = "F3F6FB"
CODE = "F6F8FA"


def shade(element, fill: str):
    tc_pr = element.get_or_add_tcPr() if hasattr(element, "get_or_add_tcPr") else element
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def set_cell_text(cell, value: str, bold=False, size=9, color=NAVY, fill=None):
    cell.text = ""
    para = cell.paragraphs[0]
    para.paragraph_format.space_after = Pt(1)
    para.paragraph_format.space_before = Pt(1)
    add_inline(para, value, size=size, color=color, bold=bold)
    if fill:
        shade(cell._tc, fill)


def add_inline(para, text: str, size=10.5, color=RGBColor(0x0F, 0x17, 0x2A), bold=False):
    """Render **bold**, `code`, and plain text into one paragraph."""
    pattern = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")
    position = 0
    for match in pattern.finditer(text):
        if match.start() > position:
            run = para.add_run(text[position:match.start()])
            run.font.size = Pt(size)
            run.font.color.rgb = color
            run.bold = bold
        token = match.group(0)
        if token.startswith("**"):
            run = para.add_run(token[2:-2])
            run.bold = True
            run.font.size = Pt(size)
            run.font.color.rgb = color
        else:
            run = para.add_run(token[1:-1])
            run.font.name = "Consolas"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
            run.font.size = Pt(max(8.5, size - 0.8))
            run.font.color.rgb = RGBColor(0x0F, 0x76, 0x6E)
        position = match.end()
    if position < len(text):
        run = para.add_run(text[position:])
        run.font.size = Pt(size)
        run.font.color.rgb = color
        run.bold = bold


def add_code(doc, code: str):
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.cell(0, 0)
    shade(cell._tc, CODE)
    cell.text = ""
    para = cell.paragraphs[0]
    para.paragraph_format.space_before = Pt(4)
    para.paragraph_format.space_after = Pt(4)
    para.paragraph_format.line_spacing = 1.0
    run = para.add_run(code.rstrip())
    run.font.name = "Consolas"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    run.font.size = Pt(8.2)
    run.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def add_table(doc, rows: list[list[str]]):
    cols = max(len(row) for row in rows)
    table = doc.add_table(rows=len(rows), cols=cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    table.autofit = True
    # Repeat the header row when a table crosses a page, and keep rows intact.
    header = table.rows[0]._tr.get_or_add_trPr()
    repeat = OxmlElement("w:tblHeader")
    header.append(repeat)
    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        no_split = OxmlElement("w:cantSplit")
        tr_pr.append(no_split)
    for r, row in enumerate(rows):
        for c in range(cols):
            value = row[c] if c < len(row) else ""
            cell = table.cell(r, c)
            set_cell_text(cell, value, bold=(r == 0), size=8.8,
                          color=RGBColor(0xFF, 0xFF, 0xFF) if r == 0 else RGBColor(0x0F, 0x17, 0x2A),
                          fill="0B162B" if r == 0 else (LIGHT if r % 2 == 0 else "FFFFFF"))
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def add_page_number(paragraph):
    run = paragraph.add_run()
    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "end")
    run._r.append(fld_char1)
    run._r.append(instr)
    run._r.append(fld_char2)


def setup_styles(doc):
    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal.font.size = Pt(10.5)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    normal.paragraph_format.line_spacing = 1.3
    normal.paragraph_format.space_after = Pt(5)
    for name, size, color in [("Heading 1", 17, NAVY), ("Heading 2", 13, BLUE), ("Heading 3", 11, TEAL)]:
        style = doc.styles[name]
        style.font.name = "Microsoft YaHei"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = color
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        style.paragraph_format.space_before = Pt(18 if name == "Heading 1" else 12)
        style.paragraph_format.space_after = Pt(7)
        style.paragraph_format.keep_with_next = True


def cover(doc):
    section = doc.sections[0]
    section.top_margin = Cm(2.4)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2.5)

    for _ in range(2):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    run = p.add_run("SE-AGENT · SOFTWARE DEVELOPMENT WORKBENCH")
    run.font.name = "Consolas"
    run.font.size = Pt(9)
    run.font.color.rgb = TEAL
    run.bold = True

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(4)
    run = p.add_run("SE-Agent 产品流程、实现细节\n与框架落地方案")
    run.font.name = "Microsoft YaHei"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    run.font.size = Pt(30)
    run.font.bold = True
    run.font.color.rgb = NAVY

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    run = p.add_run("从需求到交付的完整流程 · 领域模型 · LangGraph 模板 · 迁移计划")
    run.font.size = Pt(12)
    run.font.color.rgb = GRAY

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(20)
    run = p.add_run("版本 1.0   ·   2026-12-10   ·   内部技术文档")
    run.font.size = Pt(9.5)
    run.font.color.rgb = GRAY

    doc.add_page_break()


def toc(doc, sections):
    p = doc.add_paragraph()
    run = p.add_run("目录")
    run.font.name = "Microsoft YaHei"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    run.font.size = Pt(18)
    run.bold = True
    run.font.color.rgb = NAVY
    p.paragraph_format.space_after = Pt(10)
    for index, title in enumerate(sections, 1):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)
        run = p.add_run(f"{index:02d}   {title}")
        run.font.size = Pt(10.5)
        run.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
    doc.add_page_break()


def parse_markdown(doc, text: str):
    lines = text.splitlines()
    sections = [line[3:].strip() for line in lines if line.startswith("## ")]
    # Skip the top-level title; cover already has it.
    index = 0
    if lines and lines[0].startswith("# "):
        index = 1

    para_buffer: list[str] = []
    number_state = {"active": False, "value": 0}
    in_code = False
    code_lines: list[str] = []
    table_lines: list[str] = []

    def flush_para():
        nonlocal para_buffer
        if not para_buffer:
            return
        value = " ".join(item.strip() for item in para_buffer).strip()
        para_buffer = []
        if not value:
            return
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Cm(0.0)
        add_inline(p, value, size=10.5)

    def flush_table():
        nonlocal table_lines
        if not table_lines:
            return
        rows = []
        for line in table_lines:
            if re.match(r"^\s*\|?[\s:|-]+\|?\s*$", line):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            rows.append(cells)
        table_lines = []
        if rows:
            add_table(doc, rows)

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        if stripped.startswith("```"):
            flush_para()
            flush_table()
            if in_code:
                add_code(doc, "\n".join(code_lines))
                code_lines = []
                in_code = False
            else:
                in_code = True
            index += 1
            continue
        if in_code:
            code_lines.append(line)
            index += 1
            continue

        if stripped.startswith("|"):
            flush_para()
            table_lines.append(stripped)
            index += 1
            continue
        else:
            flush_table()

        if not stripped:
            flush_para()
            index += 1
            continue

        if stripped.startswith("> "):
            flush_para()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            p.paragraph_format.space_after = Pt(5)
            run = p.add_run(stripped[2:])
            run.italic = True
            run.font.size = Pt(9.8)
            run.font.color.rgb = GRAY
            index += 1
            continue

        if stripped == "---":
            flush_para()
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(4)
            pPr = p._p.get_or_add_pPr()
            pBdr = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "6")
            bottom.set(qn("w:space"), "1")
            bottom.set(qn("w:color"), "DCE4EF")
            pBdr.append(bottom)
            pPr.append(pBdr)
            index += 1
            continue

        heading = re.match(r"^(#{2,4})\s+(.*)$", stripped)
        if heading:
            flush_para()
            number_state["active"] = False
            level = len(heading.group(1)) - 1
            value = heading.group(2).strip()
            p = doc.add_paragraph(style=f"Heading {level}")
            add_inline(p, value, size={1: 17, 2: 13, 3: 11}.get(level, 10.5),
                       color={1: NAVY, 2: BLUE, 3: TEAL}.get(level, NAVY), bold=True)
            index += 1
            continue

        if re.match(r"^\d+\.\s+", stripped):
            flush_para()
            if not number_state.get("active"):
                number_state["value"] = 0
                number_state["active"] = True
            number_state["value"] += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.75)
            p.paragraph_format.first_line_indent = Cm(-0.45)
            p.paragraph_format.space_after = Pt(4)
            add_inline(p, f"{number_state['value']}. " + re.sub(r"^\d+\.\s+", "", stripped), size=10.5)
            index += 1
            continue
        if stripped.startswith("- "):
            flush_para()
            number_state["active"] = False
            p = doc.add_paragraph(style="List Bullet")
            add_inline(p, stripped[2:], size=10.5)
            index += 1
            continue

        number_state["active"] = False
        para_buffer.append(stripped)
        index += 1

    flush_para()
    flush_table()
    if code_lines:
        add_code(doc, "\n".join(code_lines))


def add_header_footer(doc):
    section = doc.sections[0]
    header = section.header
    p = header.paragraphs[0]
    p.text = ""
    run = p.add_run("SE-Agent 产品流程与框架落地设计")
    run.font.size = Pt(8)
    run.font.color.rgb = GRAY
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = p.add_run("内部技术文档 · ")
    run.font.size = Pt(8)
    run.font.color.rgb = GRAY
    add_page_number(p)


def main():
    md = SRC.read_text(encoding="utf-8")
    sections = [line[3:].strip() for line in md.splitlines() if line.startswith("## ")]
    doc = Document()
    setup_styles(doc)
    cover(doc)
    toc(doc, sections)
    parse_markdown(doc, md)
    add_header_footer(doc)
    props = doc.core_properties
    props.title = "SE-Agent 产品流程、实现细节与框架落地方案"
    props.subject = "产品流程、领域模型、LangGraph 模板与迁移计划"
    props.author = "SE-Agent 项目组"
    doc.save(OUT)
    print(f"saved {OUT}")
    print(f"paragraphs={len(doc.paragraphs)} tables={len(doc.tables)} sections={len(sections)}")


if __name__ == "__main__":
    main()
