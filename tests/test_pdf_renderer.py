"""Tests for Playwright PDF rendering with verified 1-page fit (ADR 0003)."""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass
from pathlib import Path

import pytest

from jobbot.pdf import (
    CoverLetterDocument,
    CoverLetterPdfRenderer,
    DensityPreset,
    PageSize,
    PdfRenderResult,
    PlaywrightPageAdapter,
    ResumeBullet,
    ResumeDocument,
    ResumeEntry,
    ResumePdfRenderer,
    SinglePageFitError,
    verify_single_page_pdf,
)


def _fake_pdf_bytes(page_count: int) -> bytes:
    """Build minimal valid-looking PDF bytes containing N /Type /Page objects."""
    pages = "\n".join(f"% page {i + 1}\n<< /Type /Page >>" for i in range(page_count))
    return f"%PDF-1.4\n<< /Type /Pages /Count {page_count} >>\n{pages}\n%%EOF\n".encode("ascii")


def _extract_body_font_size_pt(html: str) -> float:
    match = re.search(r"body\s*\{[^}]*font-size:\s*([0-9.]+)pt", html, re.DOTALL)
    return float(match.group(1)) if match else 10.5


def _count_rendered_bullets(html: str) -> int:
    return len(re.findall(r"<li\b", html))


@dataclass
class FakeRenderCall:
    html: str
    page_size: PageSize
    margin_inches: float


class FakePdfPageSession:
    """In-memory boundary adapter simulating Chromium DOM layout height and PDF export."""

    def __init__(self, *, base_height_px: float = 500.0, px_per_bullet: float = 35.0) -> None:
        self.base_height_px = base_height_px
        self.px_per_bullet = px_per_bullet
        self.last_html: str = ""
        self.export_calls: list[FakeRenderCall] = []

    async def set_content(self, html: str) -> None:
        self.last_html = html

    async def measure_content_height(self) -> float:
        font_pt = _extract_body_font_size_pt(self.last_html)
        bullets = _count_rendered_bullets(self.last_html)
        scale = font_pt / 10.5
        return (self.base_height_px + bullets * self.px_per_bullet) * scale

    async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
        self.export_calls.append(
            FakeRenderCall(html=self.last_html, page_size=page_size, margin_inches=margin_inches)
        )
        # Letter at 96dpi = 11in * 96 = 1056px height minus top/bottom margins
        page_height_px = (11.0 if page_size == PageSize.LETTER else 11.69) * 96.0
        printable_height = page_height_px - (2.0 * margin_inches * 96.0)
        measured = await self.measure_content_height()
        pages = 1 if measured <= printable_height else 2
        return _fake_pdf_bytes(pages)


def _sample_resume() -> ResumeDocument:
    return ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com", "github.com/ada"),
        summary="Principal systems engineer focused on local async pipelines.",
        experience=(
            ResumeEntry(
                title="Staff Software Engineer",
                organization="Analytical Engines Inc.",
                period="2023 - Present",
                bullets=(
                    ResumeBullet("b-1", "Built deterministic asyncio job orchestration.", priority=10),
                    ResumeBullet("b-2", "Reduced SQLite queue latency by 45%.", priority=8),
                ),
            ),
        ),
        skills=("Python", "asyncio", "SQLite"),
    )


async def test_renders_single_page_white_black_pdf_when_content_fits(tmp_path):
    output_path = tmp_path / "tailored_cv.pdf"
    session = FakePdfPageSession(base_height_px=450.0, px_per_bullet=30.0)
    renderer = ResumePdfRenderer(session=session)

    result = await renderer.render(_sample_resume(), output_path)

    assert isinstance(result, PdfRenderResult)
    assert result.output_path == output_path
    assert output_path.exists()
    assert output_path.read_bytes().startswith(b"%PDF-")
    assert result.page_count == 1
    assert result.density == DensityPreset.COMFORTABLE
    assert result.kept_bullet_ids == ("b-1", "b-2")
    assert result.trimmed_bullet_ids == ()
    assert "#ffffff" in session.last_html.lower()
    assert "#000000" in session.last_html.lower()
    assert "Ada Lovelace" in session.last_html


async def test_steps_down_density_until_dom_height_fits_single_page(tmp_path):
    output_path = tmp_path / "dense_cv.pdf"
    # At 10.5pt: 1020 + 2*30 = 1080px (> 960px Letter printable height)
    # At 9.5pt (COMPACT): 1080 * (9.5 / 10.5) = 977.14px (> 960px)
    # At 8.75pt (TIGHT): 1080 * (8.75 / 10.5) = 900.0px (<= 960px)
    session = FakePdfPageSession(base_height_px=1020.0, px_per_bullet=30.0)
    renderer = ResumePdfRenderer(session=session)

    result = await renderer.render(_sample_resume(), output_path)

    assert result.page_count == 1
    assert result.density == DensityPreset.TIGHT
    assert result.margin_inches == 0.5
    assert result.kept_bullet_ids == ("b-1", "b-2")
    assert result.trimmed_bullet_ids == ()
    assert len(session.export_calls) == 1


async def test_reduces_margins_when_tightest_density_still_overflows(tmp_path):
    output_path = tmp_path / "narrow_margin_cv.pdf"
    # At TIGHT (8.75pt): (1130 + 2*30) * (8.75 / 10.5) = 991.67px
    # Printable height: 0.5in -> 960px, 0.375in -> 984px, 0.25in -> 1008px (fits!)
    session = FakePdfPageSession(base_height_px=1130.0, px_per_bullet=30.0)
    renderer = ResumePdfRenderer(session=session)

    result = await renderer.render(_sample_resume(), output_path)

    assert result.page_count == 1
    assert result.density == DensityPreset.TIGHT
    assert result.margin_inches == 0.25
    assert result.kept_bullet_ids == ("b-1", "b-2")
    assert result.trimmed_bullet_ids == ()
    assert session.export_calls[-1].margin_inches == 0.25


async def test_trims_lowest_priority_bullets_while_preserving_at_least_one_per_entry(tmp_path):
    output_path = tmp_path / "trimmed_cv.pdf"
    resume = ResumeDocument(
        name="Ada Lovelace",
        contact=("ada@example.com",),
        experience=(
            ResumeEntry(
                title="Staff Engineer",
                organization="Analytical Engines",
                period="2023 - Present",
                bullets=(
                    ResumeBullet("exp1-high", "Core architecture.", priority=10),
                    ResumeBullet("exp1-low", "Minor lint cleanup.", priority=1),
                    ResumeBullet("exp1-mid", "Cut CI time by 30%.", priority=6),
                ),
            ),
            ResumeEntry(
                title="Senior Engineer",
                organization="Difference Co.",
                period="2020 - 2023",
                bullets=(
                    ResumeBullet("exp2-high", "Launched ingestion.", priority=9),
                    ResumeBullet("exp2-low", "Updated docs.", priority=2),
                ),
            ),
        ),
    )
    # At TIGHT (8.75pt) and 0.25in margins, printable_height = 1008px.
    # base_height=1040, px_per_bullet=60:
    # - 5 bullets -> (1040 + 300) * 8.75/10.5 = 1116.67px (overflows)
    # - 4 bullets -> (1040 + 240) * 8.75/10.5 = 1066.67px (overflows)
    # - 3 bullets -> (1040 + 180) * 8.75/10.5 = 1016.67px (overflows)
    # - 2 bullets -> (1040 + 120) * 8.75/10.5 = 966.67px (<= 1008px, fits!)
    # Trimming lowest priority bullets drops exp1-low (1), exp2-low (2), exp1-mid (6)
    # and retains at least 1 bullet per entry: exp1-high and exp2-high.
    session = FakePdfPageSession(base_height_px=1040.0, px_per_bullet=60.0)
    renderer = ResumePdfRenderer(session=session)

    result = await renderer.render(resume, output_path)

    assert result.page_count == 1
    assert result.density == DensityPreset.TIGHT
    assert result.margin_inches == 0.25
    assert result.kept_bullet_ids == ("exp1-high", "exp2-high")
    assert result.trimmed_bullet_ids == ("exp1-low", "exp2-low", "exp1-mid")
    assert "Core architecture." in session.last_html
    assert "Minor lint cleanup." not in session.last_html


async def test_raises_single_page_fit_error_and_writes_no_file_when_impossible(tmp_path):
    output_path = tmp_path / "impossible_cv.pdf"
    session = FakePdfPageSession(base_height_px=1400.0, px_per_bullet=60.0)
    renderer = ResumePdfRenderer(session=session)

    with pytest.raises(SinglePageFitError):
        await renderer.render(_sample_resume(), output_path)

    assert not output_path.exists()


async def test_continues_tightening_when_exported_pdf_has_more_than_one_page(tmp_path):
    output_path = tmp_path / "pdf_spill_cv.pdf"

    class SpillOnComfortableSession(FakePdfPageSession):
        async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
            self.export_calls.append(
                FakeRenderCall(html=self.last_html, page_size=page_size, margin_inches=margin_inches)
            )
            # Simulate Chromium print pagination spilling onto 2 pages at 10.5pt
            # even though DOM height barely looked under printable height.
            if _extract_body_font_size_pt(self.last_html) >= 10.5:
                return _fake_pdf_bytes(2)
            return _fake_pdf_bytes(1)

    session = SpillOnComfortableSession(base_height_px=450.0, px_per_bullet=30.0)
    renderer = ResumePdfRenderer(session=session)

    result = await renderer.render(_sample_resume(), output_path)

    assert result.page_count == 1
    assert result.density == DensityPreset.COMPACT
    assert len(session.export_calls) == 2


async def test_playwright_page_adapter_drives_playwright_page_contract(tmp_path):
    class FakePlaywrightPage:
        def __init__(self) -> None:
            self.content_calls: list[tuple[str, str]] = []
            self.media_calls: list[str] = []
            self.pdf_calls: list[dict[str, object]] = []
            self.evaluated_scripts: list[str] = []

        async def set_content(self, html: str, *, wait_until: str = "load") -> None:
            self.content_calls.append((html, wait_until))

        async def emulate_media(self, *, media: str | None = None) -> None:
            if media is not None:
                self.media_calls.append(media)

        async def evaluate(self, expression: str) -> float:
            self.evaluated_scripts.append(expression)
            return 720.0

        async def pdf(self, **kwargs: object) -> bytes:
            self.pdf_calls.append(kwargs)
            return _fake_pdf_bytes(1)

    pw_page = FakePlaywrightPage()
    adapter = PlaywrightPageAdapter(pw_page)
    renderer = ResumePdfRenderer(session=adapter)
    output_path = tmp_path / "playwright_adapter.pdf"

    result = await renderer.render(_sample_resume(), output_path, page_size=PageSize.A4)

    assert result.page_count == 1
    assert result.output_path.exists()
    assert pw_page.content_calls[0][1] == "load"
    assert pw_page.media_calls == ["print"]
    assert len(pw_page.evaluated_scripts) == 1
    assert pw_page.pdf_calls == [
        {
            "format": "A4",
            "print_background": True,
            "margin": {
                "top": "0.5in",
                "right": "0.5in",
                "bottom": "0.5in",
                "left": "0.5in",
            },
        }
    ]


def _sample_cover_letter() -> CoverLetterDocument:
    return CoverLetterDocument(
        sender_name="Ada Lovelace",
        sender_contact=("ada@example.com", "San Francisco, CA"),
        date="December 14, 2026",
        recipient_name="Hiring Team",
        company="Analytical Engines Inc.",
        role_title="Staff Software Engineer",
        salutation="Dear Hiring Team,",
        paragraphs=(
            "I am excited to apply for the Staff Software Engineer role at Analytical Engines Inc.",
            "I built local asyncio & SQLite orchestration pipelines with zero data loss.",
        ),
        closing="Sincerely,",
    )


async def test_cover_letter_renders_single_page_white_black_pdf_when_it_fits(tmp_path):
    output_path = tmp_path / "cover_letter.pdf"
    session = FakePdfPageSession(base_height_px=480.0, px_per_bullet=0.0)
    renderer = CoverLetterPdfRenderer(session=session)

    result = await renderer.render(_sample_cover_letter(), output_path)

    assert isinstance(result, PdfRenderResult)
    assert result.output_path == output_path
    assert output_path.exists()
    assert output_path.read_bytes().startswith(b"%PDF-")
    assert result.page_count == 1
    assert result.density == DensityPreset.COMFORTABLE
    assert result.margin_inches == 0.5
    assert result.kept_bullet_ids == ()
    assert result.trimmed_bullet_ids == ()
    assert "#ffffff" in session.last_html.lower()
    assert "#000000" in session.last_html.lower()
    assert "Ada Lovelace" in session.last_html
    assert "Analytical Engines Inc." in session.last_html
    assert "asyncio &amp; SQLite" in session.last_html


async def test_cover_letter_steps_down_density_margins_and_retries_on_pdf_spill(tmp_path):
    # At TIGHT (8.75pt): 1190 * (8.75 / 10.5) = 991.67px
    # Printable height: 0.5in -> 960px, 0.375in -> 984px, 0.25in -> 1008px (fits!)
    margin_session = FakePdfPageSession(base_height_px=1190.0, px_per_bullet=0.0)
    margin_renderer = CoverLetterPdfRenderer(session=margin_session)
    margin_result = await margin_renderer.render(
        _sample_cover_letter(),
        tmp_path / "cover_letter_narrow.pdf",
    )

    assert margin_result.page_count == 1
    assert margin_result.density == DensityPreset.TIGHT
    assert margin_result.margin_inches == 0.25
    assert margin_session.export_calls[-1].margin_inches == 0.25

    class SpillOnComfortableCoverSession(FakePdfPageSession):
        async def export_pdf(self, *, page_size: PageSize, margin_inches: float) -> bytes:
            self.export_calls.append(
                FakeRenderCall(html=self.last_html, page_size=page_size, margin_inches=margin_inches)
            )
            if _extract_body_font_size_pt(self.last_html) >= 10.5:
                return _fake_pdf_bytes(2)
            return _fake_pdf_bytes(1)

    spill_session = SpillOnComfortableCoverSession(base_height_px=480.0, px_per_bullet=0.0)
    spill_renderer = CoverLetterPdfRenderer(session=spill_session)
    spill_result = await spill_renderer.render(
        _sample_cover_letter(),
        tmp_path / "cover_letter_spill.pdf",
    )

    assert spill_result.page_count == 1
    assert spill_result.density == DensityPreset.COMPACT
    assert len(spill_session.export_calls) == 2


async def test_cover_letter_raises_single_page_fit_error_and_writes_no_file_when_impossible(tmp_path):
    output_path = tmp_path / "impossible_cover_letter.pdf"
    session = FakePdfPageSession(base_height_px=1500.0, px_per_bullet=0.0)
    renderer = CoverLetterPdfRenderer(session=session)

    with pytest.raises(SinglePageFitError):
        await renderer.render(_sample_cover_letter(), output_path)

    assert not output_path.exists()
    assert session.export_calls == []


def test_verify_single_page_pdf_handles_compressed_object_streams_and_ignores_false_raw_matches(
    tmp_path: Path,
) -> None:
    def _build_objstm_pdf(page_count: int, *, include_decoy_bytes: bool = False) -> bytes:
        inner_entries: list[tuple[int, bytes]] = [
            (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
            (
                2,
                b"<< /Type /Pages /Kids ["
                + b" ".join(f"{10 + idx} 0 R".encode("ascii") for idx in range(page_count))
                + f"] /Count {page_count} >>".encode("ascii"),
            ),
        ]
        for idx in range(page_count):
            inner_entries.append((10 + idx, b"<< /Type /Page /Parent 2 0 R >>"))

        offsets: list[str] = []
        body_chunks: list[bytes] = []
        cursor = 0
        for obj_num, obj_bytes in inner_entries:
            offsets.append(f"{obj_num} {cursor}")
            body_chunks.append(obj_bytes + b"\n")
            cursor += len(obj_bytes) + 1
        header = (" ".join(offsets) + "\n").encode("ascii")
        raw_objstm = header + b"".join(body_chunks)
        compressed = zlib.compress(raw_objstm)

        decoy_obj = b""
        if include_decoy_bytes:
            decoy_stream = b"BT (/Type /Page) Tj ET\n% /Type /Page\n"
            decoy_obj = (
                b"4 0 obj\n<< /Title (/Type /Page) /Length "
                + str(len(decoy_stream)).encode("ascii")
                + b" >>\nstream\n"
                + decoy_stream
                + b"\nendstream\nendobj\n"
                b"% /Type /Page in top-level comment\n"
            )

        return (
            b"%PDF-1.5\n"
            + decoy_obj
            + b"3 0 obj\n"
            + f"<< /Type /ObjStm /N {len(inner_entries)} /First {len(header)} "
            f"/Filter /FlateDecode /Length {len(compressed)} >>\n".encode("ascii")
            + b"stream\n"
            + compressed
            + b"\nendstream\nendobj\n"
            b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
        )

    one_page_objstm = tmp_path / "objstm_one.pdf"
    one_page_objstm.write_bytes(_build_objstm_pdf(1, include_decoy_bytes=True))
    two_page_objstm = tmp_path / "objstm_two.pdf"
    two_page_objstm.write_bytes(_build_objstm_pdf(2, include_decoy_bytes=False))

    # Plain uncompressed 1-page PDF with false /Type /Page tokens in content stream & comment
    false_match_pdf = tmp_path / "false_match.pdf"
    false_match_pdf.write_bytes(
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Length 30 >>\nstream\nBT (/Type /Page) Tj ET\nendstream\nendobj\n"
        b"% /Type /Page comment\n"
        b"5 0 obj\n<< /Title (/Type /Page) /Type /PageMode >>\nendobj\n"
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    )

    assert verify_single_page_pdf(one_page_objstm) is True
    assert verify_single_page_pdf(two_page_objstm) is False
    assert verify_single_page_pdf(false_match_pdf) is True


async def test_playwright_page_adapter_aligns_viewport_to_printable_width_on_measure(
    tmp_path: Path,
) -> None:
    class ViewportTrackingPage:
        def __init__(self) -> None:
            self.viewports: list[dict[str, int]] = []
            self.last_html = ""

        async def set_viewport_size(self, viewport_size: dict[str, int]) -> None:
            self.viewports.append(dict(viewport_size))

        async def set_content(self, html: str, *, wait_until: str = "load") -> None:
            self.last_html = html

        async def emulate_media(self, *, media: str | None = None) -> None:
            return None

        async def evaluate(self, expression: str) -> float:
            # Simulate narrower printable width wrapping onto taller content at >=0.375in margin
            # vs wider width at 0.25in margin.
            current_width = self.viewports[-1]["width"]
            return 1020.0 if current_width <= 744 else 900.0

        async def pdf(self, **kwargs: object) -> bytes:
            return _fake_pdf_bytes(1)

    pw_page = ViewportTrackingPage()
    adapter = PlaywrightPageAdapter(pw_page)
    renderer = ResumePdfRenderer(session=adapter)
    output_path = tmp_path / "viewport_aligned.pdf"

    result = await renderer.render(_sample_resume(), output_path, page_size=PageSize.LETTER)

    assert result.page_count == 1
    assert result.margin_inches == 0.25
    # First measurements at 0.5in margin use printable width (8.5 - 1.0) * 96 = 720px;
    # final measurement at 0.25in margin uses (8.5 - 0.5) * 96 = 768px.
    assert pw_page.viewports[0]["width"] == 720
    assert pw_page.viewports[-1]["width"] == 768






