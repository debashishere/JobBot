"""Playwright Chromium PDF rendering with verified 1-page fit (ADR 0003)."""

from __future__ import annotations

import html
import re
import zlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol


class PageSize(StrEnum):
    """Supported physical paper formats."""

    LETTER = "Letter"
    A4 = "A4"


class DensityPreset(StrEnum):
    """Typographic density presets ordered from most spacious to tightest."""

    COMFORTABLE = "comfortable"
    COMPACT = "compact"
    TIGHT = "tight"


@dataclass(frozen=True, slots=True)
class ResumeBullet:
    """Single quantified achievement bullet with stable ID and retention priority."""

    bullet_id: str
    text: str
    priority: int = 0


@dataclass(frozen=True, slots=True)
class ResumeEntry:
    """Role, project, or education entry inside a resume section."""

    title: str
    organization: str
    period: str
    bullets: tuple[ResumeBullet, ...] = ()
    location: str | None = None


@dataclass(frozen=True, slots=True)
class ResumeDocument:
    """Structured tailored resume ready for 1-page PDF rendering."""

    name: str
    contact: tuple[str, ...] = ()
    summary: str | None = None
    experience: tuple[ResumeEntry, ...] = ()
    projects: tuple[ResumeEntry, ...] = ()
    education: tuple[ResumeEntry, ...] = ()
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CoverLetterDocument:
    """Structured tailored cover letter ready for 1-page PDF rendering."""

    sender_name: str
    sender_contact: tuple[str, ...] = ()
    date: str | None = None
    recipient_name: str | None = None
    recipient_title: str | None = None
    company: str | None = None
    role_title: str | None = None
    salutation: str = "Dear Hiring Team,"
    paragraphs: tuple[str, ...] = ()
    closing: str = "Sincerely,"
    signature: str | None = None


@dataclass(frozen=True, slots=True)
class PdfRenderResult:
    """Verified 1-page PDF artifact and the layout adjustments applied."""

    output_path: Path
    page_count: int
    density: DensityPreset
    margin_inches: float
    kept_bullet_ids: tuple[str, ...]
    trimmed_bullet_ids: tuple[str, ...]
    content_height_px: float
    printable_height_px: float


class SinglePageFitError(RuntimeError):
    """Raised when a resume cannot fit onto a single page even at minimum layout."""


class PdfPageSession(Protocol):
    """System-boundary protocol for rendering HTML and exporting PDF bytes."""

    async def set_content(self, html: str) -> None: ...

    async def measure_content_height(self) -> float: ...

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes: ...


class PlaywrightPageLike(Protocol):
    """Minimal subset of Playwright's async Page interface used for PDF rendering."""

    async def set_content(self, html: str, *, wait_until: str = "load") -> None: ...

    async def emulate_media(self, *, media: str | None = None) -> None: ...

    async def evaluate(self, expression: str) -> Any: ...

    async def pdf(self, **kwargs: Any) -> bytes: ...


class PlaywrightPageAdapter:
    """Adapter implementing PdfPageSession on top of a Playwright async Page."""

    def __init__(self, page: PlaywrightPageLike) -> None:
        self._page = page
        self._page_size = PageSize.LETTER
        self._margin_inches = _DEFAULT_MARGIN_INCHES

    async def set_content(self, html: str) -> None:
        self._page_size, self._margin_inches = _extract_page_layout(html)
        await self._page.set_content(html, wait_until="load")
        await self._page.emulate_media(media="print")

    async def measure_content_height(
        self,
        *,
        page_size: PageSize | None = None,
        margin_inches: float | None = None,
    ) -> float:
        active_size = self._page_size if page_size is None else page_size
        active_margin = self._margin_inches if margin_inches is None else margin_inches
        set_viewport = getattr(self._page, "set_viewport_size", None)
        if callable(set_viewport):
            await set_viewport(printable_viewport_size(active_size, active_margin))
        height = await self._page.evaluate(
            "() => Math.ceil(document.body.getBoundingClientRect().height)"
        )
        return float(height)

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
        margin_css = f"{margin_inches}in"
        return await self._page.pdf(
            format=page_size.value,
            print_background=True,
            margin={
                "top": margin_css,
                "right": margin_css,
                "bottom": margin_css,
                "left": margin_css,
            },
        )


_DENSITY_STYLES: dict[DensityPreset, tuple[float, float, float]] = {
    # (body_font_pt, line_height, section_gap_pt)
    DensityPreset.COMFORTABLE: (10.5, 1.32, 10.0),
    DensityPreset.COMPACT: (9.5, 1.22, 7.0),
    DensityPreset.TIGHT: (8.75, 1.15, 5.0),
}

_PAGE_HEIGHT_INCHES: dict[PageSize, float] = {
    PageSize.LETTER: 11.0,
    PageSize.A4: 11.69,
}
_PAGE_WIDTH_INCHES: dict[PageSize, float] = {
    PageSize.LETTER: 8.5,
    PageSize.A4: 8.27,
}

_DEFAULT_MARGIN_INCHES = 0.5
_LAYOUT_SCHEDULE: tuple[tuple[DensityPreset, float], ...] = (
    (DensityPreset.COMFORTABLE, 0.5),
    (DensityPreset.COMPACT, 0.5),
    (DensityPreset.TIGHT, 0.5),
    (DensityPreset.TIGHT, 0.375),
    (DensityPreset.TIGHT, 0.25),
)
_CSS_PX_PER_INCH = 96.0
_AT_PAGE_SIZE_RE = re.compile(r"@page\s*\{[^}]*\bsize\s*:\s*(Letter|A4)\b", re.IGNORECASE)
_AT_PAGE_MARGIN_RE = re.compile(
    r"@page\s*\{[^}]*\bmargin\s*:\s*([0-9]+(?:\.[0-9]+)?)in\b",
    re.IGNORECASE,
)
_PDF_PAGE_PATTERN = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9_.-])")
_PDF_OBJ_RE = re.compile(rb"(?<![0-9])(\d+)\s+\d+\s+obj\b(.*?)\bendobj", re.DOTALL)
_PDF_STREAM_RE = re.compile(rb"stream(?:\r\n|\n)", re.DOTALL)
_PDF_ENDSTREAM_RE = re.compile(rb"(?:\r\n|\n|\r)?endstream")
_PDF_OBJSTM_RE = re.compile(rb"/Type\s*/ObjStm(?![A-Za-z0-9_.-])")
_PDF_CATALOG_RE = re.compile(rb"/Type\s*/Catalog(?![A-Za-z0-9_.-])")
_PDF_ROOT_REF_RE = re.compile(rb"/Root\s+(\d+)\s+\d+\s+R\b")
_PDF_PAGES_REF_RE = re.compile(rb"/Pages\s+(\d+)\s+\d+\s+R\b")
_PDF_KIDS_RE = re.compile(rb"/Kids\s*\[(.*?)\]", re.DOTALL)
_PDF_REF_RE = re.compile(rb"(\d+)\s+\d+\s+R\b")
_PDF_COUNT_RE = re.compile(rb"/Count\s+(\d+)\b")
_PDF_LENGTH_RE = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R)")
_PDF_FIRST_RE = re.compile(rb"/First\s+(\d+)\b")
_PDF_FLATE_RE = re.compile(rb"/FlateDecode(?![A-Za-z0-9_.-])")
_PDF_FILTER_RE = re.compile(rb"/Filter(?![A-Za-z0-9_.-])")


def _extract_page_layout(rendered_html: str) -> tuple[PageSize, float]:
    size_match = _AT_PAGE_SIZE_RE.search(rendered_html)
    page_size = PageSize.LETTER
    if size_match is not None:
        raw_size = size_match.group(1).lower()
        page_size = PageSize.A4 if raw_size == "a4" else PageSize.LETTER
    margin_match = _AT_PAGE_MARGIN_RE.search(rendered_html)
    margin_inches = float(margin_match.group(1)) if margin_match is not None else _DEFAULT_MARGIN_INCHES
    return page_size, margin_inches


def printable_viewport_size(page_size: PageSize, margin_inches: float) -> dict[str, int]:
    """Return CSS pixel viewport dimensions matching the printable area for page_size/margin."""
    width_px = max(1, round((_PAGE_WIDTH_INCHES[page_size] - 2.0 * margin_inches) * _CSS_PX_PER_INCH))
    height_px = max(1, round(_printable_height_px(page_size, margin_inches)))
    return {"width": width_px, "height": height_px}


def _strip_pdf_comments_and_strings(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    paren_depth = 0
    while i < n:
        ch = data[i]
        if paren_depth > 0:
            if ch == 0x5C:  # backslash escape inside string literal
                i += 2
                continue
            if ch == 0x28:  # '('
                paren_depth += 1
            elif ch == 0x29:  # ')'
                paren_depth -= 1
                if paren_depth == 0:
                    out.append(0x20)
            i += 1
            continue
        if ch == 0x28:  # '('
            paren_depth = 1
            i += 1
            continue
        if ch == 0x25:  # '%' comment to end of line
            while i < n and data[i] not in (0x0A, 0x0D):
                i += 1
            out.append(0x20)
            continue
        out.append(ch)
        i += 1
    return bytes(out)


def _decompress_stream_bytes(dict_bytes: bytes, raw_stream: bytes) -> bytes | None:
    if _PDF_FILTER_RE.search(dict_bytes):
        if not _PDF_FLATE_RE.search(dict_bytes):
            return None
        try:
            return zlib.decompress(raw_stream)
        except zlib.error:
            return None
    return raw_stream


def _parse_objstm_entries(dict_bytes: bytes, stream_bytes: bytes) -> dict[int, bytes]:
    decompressed = _decompress_stream_bytes(dict_bytes, stream_bytes)
    if decompressed is None:
        return {}
    first_match = _PDF_FIRST_RE.search(dict_bytes)
    if first_match is None:
        return {}
    first = int(first_match.group(1))
    if first <= 0 or first > len(decompressed):
        return {}
    tokens = decompressed[:first].split()
    pairs: list[tuple[int, int]] = []
    for idx in range(0, len(tokens) - 1, 2):
        try:
            obj_num = int(tokens[idx])
            rel_offset = int(tokens[idx + 1])
        except ValueError:
            continue
        pairs.append((obj_num, first + rel_offset))
    entries: dict[int, bytes] = {}
    for idx, (obj_num, start) in enumerate(pairs):
        end = pairs[idx + 1][1] if idx + 1 < len(pairs) else len(decompressed)
        if 0 <= start <= end <= len(decompressed):
            entries[obj_num] = _strip_pdf_comments_and_strings(decompressed[start:end])
    return entries


def _split_stream_object(body: bytes) -> tuple[bytes, bytes | None]:
    stream_match = _PDF_STREAM_RE.search(body)
    if stream_match is None:
        return body, None
    dict_bytes = body[: stream_match.start()]
    data_start = stream_match.end()
    length_match = _PDF_LENGTH_RE.search(dict_bytes)
    if length_match is not None:
        length = int(length_match.group(1))
        data_end = data_start + length
        if data_end <= len(body):
            return dict_bytes, body[data_start:data_end]
    end_match = _PDF_ENDSTREAM_RE.search(body, data_start)
    if end_match is None:
        return dict_bytes, None
    return dict_bytes, body[data_start : end_match.start()]


def _count_pages_in_tree(objects: dict[int, bytes], root_id: int) -> int | None:
    catalog = objects.get(root_id)
    if catalog is None:
        return None
    pages_match = _PDF_PAGES_REF_RE.search(catalog)
    if pages_match is None:
        return None
    root_pages_id = int(pages_match.group(1))
    visited: set[int] = set()

    def _visit(node_id: int) -> int | None:
        if node_id in visited:
            return 0
        visited.add(node_id)
        node = objects.get(node_id)
        if node is None:
            return None
        if _PDF_PAGE_PATTERN.search(node):
            return 1
        kids_match = _PDF_KIDS_RE.search(node)
        if kids_match is not None:
            kid_ids = [int(m.group(1)) for m in _PDF_REF_RE.finditer(kids_match.group(1))]
            if kid_ids:
                total = 0
                for kid_id in kid_ids:
                    child_count = _visit(kid_id)
                    if child_count is None:
                        total = -1
                        break
                    total += child_count
                if total >= 0:
                    return total
        count_match = _PDF_COUNT_RE.search(node)
        if count_match is not None:
            return int(count_match.group(1))
        return None

    return _visit(root_pages_id)


def _count_pdf_pages(pdf_bytes: bytes) -> int:
    objects: dict[int, bytes] = {}
    for match in _PDF_OBJ_RE.finditer(pdf_bytes):
        obj_num = int(match.group(1))
        body = match.group(2)
        dict_bytes, stream_bytes = _split_stream_object(body)
        stripped_dict = _strip_pdf_comments_and_strings(dict_bytes)
        objects[obj_num] = stripped_dict
        if stream_bytes is not None and _PDF_OBJSTM_RE.search(stripped_dict):
            objects.update(_parse_objstm_entries(stripped_dict, stream_bytes))

    if objects:
        root_ids = [int(m.group(1)) for m in _PDF_ROOT_REF_RE.finditer(pdf_bytes)]
        root_id = root_ids[-1] if root_ids else None
        if root_id is None:
            for obj_num, obj_body in objects.items():
                if _PDF_CATALOG_RE.search(obj_body):
                    root_id = obj_num
        if root_id is not None:
            tree_count = _count_pages_in_tree(objects, root_id)
            if tree_count is not None:
                return tree_count
        return sum(1 for obj_body in objects.values() if _PDF_PAGE_PATTERN.search(obj_body))

    # Fallback for minimal/synthetic PDFs without indirect `N G obj ... endobj` wrappers.
    stripped = _strip_pdf_comments_and_strings(_PDF_STREAM_RE.sub(b" ", pdf_bytes))
    return len(_PDF_PAGE_PATTERN.findall(stripped))


def verify_single_page_pdf(pdf_path: Path | str) -> bool:
    """Verify an exported PDF file exists, starts with %PDF-, and contains exactly 1 page."""
    path = Path(pdf_path)
    if not path.is_file():
        return False
    pdf_bytes = path.read_bytes()
    if not pdf_bytes.startswith(b"%PDF-"):
        return False
    return _count_pdf_pages(pdf_bytes) == 1


def _printable_height_px(page_size: PageSize, margin_inches: float) -> float:
    return (_PAGE_HEIGHT_INCHES[page_size] - 2.0 * margin_inches) * _CSS_PX_PER_INCH


def _render_entries_html(heading: str, entries: tuple[ResumeEntry, ...]) -> str:
    if not entries:
        return ""
    blocks: list[str] = [f"<section><h2>{html.escape(heading)}</h2>"]
    for entry in entries:
        meta_parts = [entry.organization]
        if entry.location:
            meta_parts.append(entry.location)
        meta_parts.append(entry.period)
        meta = " | ".join(html.escape(part) for part in meta_parts if part)
        blocks.append(
            "<div class='entry'>"
            f"<div class='entry-header'><strong>{html.escape(entry.title)}</strong>"
            f"<span>{meta}</span></div>"
        )
        if entry.bullets:
            items = "".join(
                f"<li data-bullet-id='{html.escape(b.bullet_id)}'>{html.escape(b.text)}</li>"
                for b in entry.bullets
            )
            blocks.append(f"<ul>{items}</ul>")
        blocks.append("</div>")
    blocks.append("</section>")
    return "".join(blocks)


def _render_resume_html(
    resume: ResumeDocument,
    *,
    density: DensityPreset,
    page_size: PageSize,
    margin_inches: float,
) -> str:
    font_pt, line_height, section_gap_pt = _DENSITY_STYLES[density]
    contact_line = " | ".join(html.escape(c) for c in resume.contact)
    summary_html = (
        f"<section><h2>Summary</h2><p>{html.escape(resume.summary)}</p></section>"
        if resume.summary
        else ""
    )
    skills_html = (
        f"<section><h2>Skills</h2><p>{', '.join(html.escape(s) for s in resume.skills)}</p></section>"
        if resume.skills
        else ""
    )
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
        f"@page {{ size: {page_size.value}; margin: {margin_inches}in; }}"
        "html, body { background: #ffffff; color: #000000; margin: 0; padding: 0; }"
        f"body {{ font-family: Arial, Helvetica, sans-serif; font-size: {font_pt}pt; "
        f"line-height: {line_height}; background: #ffffff; color: #000000; }}"
        f"h1 {{ font-size: {font_pt + 6}pt; margin: 0 0 2pt 0; color: #000000; }}"
        f"h2 {{ font-size: {font_pt + 1}pt; margin: {section_gap_pt}pt 0 3pt 0; "
        "border-bottom: 1px solid #000000; text-transform: uppercase; color: #000000; }}"
        ".entry-header { display: flex; justify-content: space-between; }"
        "ul { margin: 2pt 0 4pt 14pt; padding: 0; }"
        "li { margin: 0 0 1.5pt 0; }"
        "</style></head><body>"
        f"<header><h1>{html.escape(resume.name)}</h1>"
        f"<div class='contact'>{contact_line}</div></header>"
        f"{summary_html}"
        f"{_render_entries_html('Experience', resume.experience)}"
        f"{_render_entries_html('Projects', resume.projects)}"
        f"{_render_entries_html('Education', resume.education)}"
        f"{skills_html}"
        "</body></html>"
    )


def _render_cover_letter_html(
    letter: CoverLetterDocument,
    *,
    density: DensityPreset,
    page_size: PageSize,
    margin_inches: float,
) -> str:
    font_pt, line_height, section_gap_pt = _DENSITY_STYLES[density]
    contact_line = " | ".join(html.escape(c) for c in letter.sender_contact)
    date_html = f"<div class='date'>{html.escape(letter.date)}</div>" if letter.date else ""
    recipient_lines = [
        line
        for line in (letter.recipient_name, letter.recipient_title, letter.company)
        if line
    ]
    recipient_html = (
        "<div class='recipient'>"
        + "<br>".join(html.escape(line) for line in recipient_lines)
        + "</div>"
        if recipient_lines
        else ""
    )
    role_html = (
        f"<div class='subject'>Re: {html.escape(letter.role_title)}</div>"
        if letter.role_title
        else ""
    )
    paragraphs_html = "".join(f"<p>{html.escape(p)}</p>" for p in letter.paragraphs)
    signature_text = letter.signature if letter.signature is not None else letter.sender_name
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>"
        f"@page {{ size: {page_size.value}; margin: {margin_inches}in; }}"
        "html, body { background: #ffffff; color: #000000; margin: 0; padding: 0; }"
        f"body {{ font-family: Arial, Helvetica, sans-serif; font-size: {font_pt}pt; "
        f"line-height: {line_height}; background: #ffffff; color: #000000; }}"
        f"h1 {{ font-size: {font_pt + 5}pt; margin: 0 0 2pt 0; color: #000000; }}"
        f".contact {{ margin: 0 0 {section_gap_pt}pt 0; }}"
        f".date, .recipient, .subject {{ margin: 0 0 {section_gap_pt}pt 0; }}"
        ".subject { font-weight: bold; }"
        f"p {{ margin: 0 0 {max(section_gap_pt - 2.0, 4.0)}pt 0; }}"
        f".closing {{ margin-top: {section_gap_pt}pt; }}"
        "</style></head><body>"
        f"<header><h1>{html.escape(letter.sender_name)}</h1>"
        f"<div class='contact'>{contact_line}</div></header>"
        f"{date_html}"
        f"{recipient_html}"
        f"{role_html}"
        f"<p class='salutation'>{html.escape(letter.salutation)}</p>"
        f"{paragraphs_html}"
        f"<div class='closing'><p>{html.escape(letter.closing)}</p>"
        f"<p><strong>{html.escape(signature_text)}</strong></p></div>"
        "</body></html>"
    )


def _collect_bullet_ids(resume: ResumeDocument) -> tuple[str, ...]:
    return tuple(
        bullet.bullet_id
        for entry in (*resume.experience, *resume.projects, *resume.education)
        for bullet in entry.bullets
    )


def _drop_lowest_priority_bullet(
    resume: ResumeDocument,
    *,
    min_bullets_per_entry: int = 1,
) -> tuple[ResumeDocument, str] | None:
    sections: tuple[tuple[str, tuple[ResumeEntry, ...]], ...] = (
        ("experience", resume.experience),
        ("projects", resume.projects),
        ("education", resume.education),
    )
    candidates: list[tuple[tuple[int, int, int, int, int], str, int, int, str]] = []
    for section_order, (section_name, entries) in enumerate(sections):
        for entry_idx, entry in enumerate(entries):
            if len(entry.bullets) <= min_bullets_per_entry:
                continue
            for bullet_idx, bullet in enumerate(entry.bullets):
                sort_key = (
                    bullet.priority,
                    -len(entry.bullets),
                    -section_order,
                    -entry_idx,
                    -bullet_idx,
                )
                candidates.append((sort_key, section_name, entry_idx, bullet_idx, bullet.bullet_id))

    if not candidates:
        return None

    _, section_name, entry_idx, bullet_idx, dropped_id = min(candidates, key=lambda item: item[0])
    target_entries = list(getattr(resume, section_name))
    entry = target_entries[entry_idx]
    updated_bullets = tuple(b for idx, b in enumerate(entry.bullets) if idx != bullet_idx)
    target_entries[entry_idx] = ResumeEntry(
        title=entry.title,
        organization=entry.organization,
        period=entry.period,
        bullets=updated_bullets,
        location=entry.location,
    )
    updated_resume = ResumeDocument(
        name=resume.name,
        contact=resume.contact,
        summary=resume.summary,
        experience=tuple(target_entries) if section_name == "experience" else resume.experience,
        projects=tuple(target_entries) if section_name == "projects" else resume.projects,
        education=tuple(target_entries) if section_name == "education" else resume.education,
        skills=resume.skills,
    )
    return updated_resume, dropped_id


async def _try_render_single_page_html(
    session: PdfPageSession,
    rendered_html: str,
    target_path: Path,
    *,
    density: DensityPreset,
    page_size: PageSize,
    margin_inches: float,
    kept_bullet_ids: tuple[str, ...] = (),
    trimmed_bullet_ids: tuple[str, ...] = (),
) -> PdfRenderResult | None:
    printable_height = _printable_height_px(page_size, margin_inches)
    await session.set_content(rendered_html)
    if isinstance(session, PlaywrightPageAdapter):
        content_height = await session.measure_content_height(
            page_size=page_size,
            margin_inches=margin_inches,
        )
    else:
        content_height = await session.measure_content_height()
    if content_height > printable_height:
        return None

    pdf_bytes = await session.export_pdf(
        page_size=page_size,
        margin_inches=margin_inches,
    )
    page_count = _count_pdf_pages(pdf_bytes)
    if page_count != 1:
        return None

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(pdf_bytes)
    return PdfRenderResult(
        output_path=target_path,
        page_count=page_count,
        density=density,
        margin_inches=margin_inches,
        kept_bullet_ids=kept_bullet_ids,
        trimmed_bullet_ids=trimmed_bullet_ids,
        content_height_px=content_height,
        printable_height_px=printable_height,
    )


class ResumePdfRenderer:
    """Renders structured resumes to verified 1-page white/black PDFs."""

    def __init__(self, session: PdfPageSession) -> None:
        self._session = session

    async def _try_render_fit(
        self,
        resume: ResumeDocument,
        target_path: Path,
        *,
        density: DensityPreset,
        page_size: PageSize,
        margin_inches: float,
        trimmed_bullet_ids: tuple[str, ...],
    ) -> PdfRenderResult | None:
        rendered_html = _render_resume_html(
            resume,
            density=density,
            page_size=page_size,
            margin_inches=margin_inches,
        )
        return await _try_render_single_page_html(
            self._session,
            rendered_html,
            target_path,
            density=density,
            page_size=page_size,
            margin_inches=margin_inches,
            kept_bullet_ids=_collect_bullet_ids(resume),
            trimmed_bullet_ids=trimmed_bullet_ids,
        )

    async def render(
        self,
        resume: ResumeDocument,
        output_path: Path | str,
        *,
        page_size: PageSize = PageSize.LETTER,
    ) -> PdfRenderResult:
        """Render a resume to PDF, adjusting layout until 1-page fit is verified."""
        target_path = Path(output_path)

        for density, margin_inches in _LAYOUT_SCHEDULE:
            result = await self._try_render_fit(
                resume,
                target_path,
                density=density,
                page_size=page_size,
                margin_inches=margin_inches,
                trimmed_bullet_ids=(),
            )
            if result is not None:
                return result

        tightest_density, tightest_margin = _LAYOUT_SCHEDULE[-1]
        current_resume = resume
        trimmed_ids: list[str] = []
        while (dropped := _drop_lowest_priority_bullet(current_resume)) is not None:
            current_resume, dropped_id = dropped
            trimmed_ids.append(dropped_id)
            result = await self._try_render_fit(
                current_resume,
                target_path,
                density=tightest_density,
                page_size=page_size,
                margin_inches=tightest_margin,
                trimmed_bullet_ids=tuple(trimmed_ids),
            )
            if result is not None:
                return result

        raise SinglePageFitError("Resume overflows a single page even at minimum layout.")


class CoverLetterPdfRenderer:
    """Renders structured cover letters to verified 1-page white/black PDFs."""

    def __init__(self, session: PdfPageSession) -> None:
        self._session = session

    async def render(
        self,
        letter: CoverLetterDocument,
        output_path: Path | str,
        *,
        page_size: PageSize = PageSize.LETTER,
    ) -> PdfRenderResult:
        """Render a cover letter to PDF, adjusting layout until 1-page fit is verified."""
        target_path = Path(output_path)

        for density, margin_inches in _LAYOUT_SCHEDULE:
            rendered_html = _render_cover_letter_html(
                letter,
                density=density,
                page_size=page_size,
                margin_inches=margin_inches,
            )
            result = await _try_render_single_page_html(
                self._session,
                rendered_html,
                target_path,
                density=density,
                page_size=page_size,
                margin_inches=margin_inches,
            )
            if result is not None:
                return result

        raise SinglePageFitError("Cover letter overflows a single page even at minimum layout.")
