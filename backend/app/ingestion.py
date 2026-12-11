"""Ingestion pipeline: multi-format extract -> clean -> chunk -> embed -> store."""
import csv
import io
import logging
import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from fastembed import TextEmbedding
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from app.db import Chunk, Document, SessionLocal, settings

log = logging.getLogger("ingestion")


# ---------- embeddings (local, free, no API key) ----------
@lru_cache(maxsize=1)
def get_embedder() -> TextEmbedding:
    return TextEmbedding(model_name=settings.embed_model)


def embed_texts(texts: list[str]) -> list[list[float]]:
    return [v.tolist() for v in get_embedder().embed(texts, batch_size=32)]


@lru_cache(maxsize=512)
def embed_query(query: str) -> list[float]:
    return next(iter(get_embedder().query_embed(query))).tolist()


# ---------- extraction + cleaning ----------
def clean_text(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"-\n(\w)", r"\1", text)  # join words hyphenated across lines
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_docx(data: bytes) -> list[tuple[int, str]]:
    from docx import Document as DocxDocument

    doc = DocxDocument(BytesIO(data))
    parts: list[str] = []

    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            parts.append(text)

    for table in doc.tables:
        rows_text: list[str] = []
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                rows_text.append(" | ".join(cells))
        if rows_text:
            parts.append("\n".join(rows_text))

    combined = clean_text("\n\n".join(parts))
    return [(1, combined)] if combined else []


def _extract_xlsx(data: bytes) -> list[tuple[int, str]]:
    from openpyxl import load_workbook

    wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    pages: list[tuple[int, str]] = []
    try:
        for sheet_idx, sheet_name in enumerate(wb.sheetnames, start=1):
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            headers: list[str] | None = None
            lines: list[str] = [f"Sheet: {sheet_name}"]

            for row in rows_iter:
                vals = ["" if v is None else str(v).strip() for v in row]
                if not any(vals):
                    continue
                if headers is None:
                    headers = vals
                    lines.append("Headers: " + " | ".join(headers))
                else:
                    paired = [
                        f"{h}: {v}"
                        for h, v in zip(headers, vals)
                        if h or v
                    ]
                    if paired:
                        lines.append(" | ".join(paired))

            text = clean_text("\n".join(lines))
            if len(lines) > 1 and text:
                pages.append((sheet_idx, text))
    finally:
        wb.close()
    return pages


def _extract_pptx(data: bytes) -> list[tuple[int, str]]:
    from pptx import Presentation

    prs = Presentation(BytesIO(data))
    if len(prs.slides) > settings.max_pages:
        raise ValueError(f"Presentation has more than {settings.max_pages} slides")

    pages: list[tuple[int, str]] = []
    for slide_num, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                text = shape.text_frame.text.strip()
                if text:
                    parts.append(text)
            elif shape.has_table:
                for row in shape.table.rows:
                    cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    if any(cells):
                        parts.append(" | ".join(cells))
        combined = clean_text("\n\n".join(parts))
        if combined:
            pages.append((slide_num, combined))
    return pages


def _extract_csv(data: bytes) -> list[tuple[int, str]]:
    decoded = data.decode("utf-8-sig", errors="ignore")
    reader = csv.reader(io.StringIO(decoded))
    headers: list[str] | None = None
    lines: list[str] = []

    for row in reader:
        vals = [cell.strip() for cell in row]
        if not any(vals):
            continue
        if headers is None:
            headers = vals
            lines.append("Headers: " + " | ".join(headers))
        else:
            paired = [f"{h}: {v}" for h, v in zip(headers, vals) if h or v]
            if paired:
                lines.append(" | ".join(paired))

    combined = clean_text("\n".join(lines))
    return [(1, combined)] if combined else []


def extract_pages(data: bytes, filename: str) -> list[tuple[int, str]]:
    """Return [(page_number, cleaned_text), ...]. Raises ValueError on bad files."""
    ext = Path(filename).suffix.lower()

    if ext == ".pdf":
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not supported")
        if len(reader.pages) > settings.max_pages:
            raise ValueError(f"PDF has more than {settings.max_pages} pages")
        pages = []
        for number, page in enumerate(reader.pages, start=1):
            text = clean_text(page.extract_text() or "")
            if text:
                pages.append((number, text))
        return pages

    if ext == ".docx":
        return _extract_docx(data)

    if ext == ".xlsx":
        return _extract_xlsx(data)

    if ext == ".pptx":
        return _extract_pptx(data)

    if ext == ".csv":
        return _extract_csv(data)

    text = clean_text(data.decode("utf-8", errors="ignore"))
    return [(1, text)] if text else []


# ---------- chunking ----------
def chunk_pages(pages: list[tuple[int, str]]) -> list[tuple[int, int, str]]:
    """Return [(page, chunk_index, text), ...] keeping page numbers for citations."""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )
    chunks: list[tuple[int, int, str]] = []
    index = 0
    for page, text in pages:
        for piece in splitter.split_text(text):
            piece = piece.strip()
            if len(piece) < 30:  # skip noise like page numbers
                continue
            chunks.append((page, index, piece))
            index += 1
    return chunks


# ---------- background job ----------
def process_document(doc_id: str, data: bytes, filename: str) -> None:
    """Runs in a background thread. Updates the document status when done."""
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            return
        try:
            pages = extract_pages(data, filename)
            if not pages:
                raise ValueError("No extractable text found (is this a scanned PDF or empty file?)")

            chunks = chunk_pages(pages)
            if not chunks:
                raise ValueError("Document produced no usable text chunks")

            vectors = embed_texts([text for _, _, text in chunks])
            db.add_all(
                [
                    Chunk(
                        document_id=doc.id,
                        workspace_id=doc.workspace_id,
                        owner_id=doc.owner_id,
                        page=page,
                        chunk_index=idx,
                        content=text,
                        embedding=vector,
                    )
                    for (page, idx, text), vector in zip(chunks, vectors)
                ]
            )
            doc.page_count = len(pages)
            doc.chunk_count = len(chunks)
            doc.status = "ready"
            doc.error = None
            db.commit()
            log.info("Ingested %s: %d pages, %d chunks", filename, len(pages), len(chunks))
        except Exception as exc:  # noqa: BLE001 - any failure must mark the doc failed
            db.rollback()
            log.exception("Ingestion failed for %s", filename)
            doc = db.get(Document, doc_id)
            if doc is not None:
                doc.status = "failed"
                doc.error = str(exc)[:500]
                db.commit()