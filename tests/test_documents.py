from types import SimpleNamespace

import pymupdf
from sqlalchemy.orm import Session

from ai_task_manager import document_jobs, ingestion, pdf_utils, rag
from ai_task_manager.routers import ai
from tests.conftest import test_engine as db_engine
from tests.helpers import register_and_login


def make_pdf(*page_texts: str) -> bytes:
    with pymupdf.open() as pdf:
        for text in page_texts:
            page = pdf.new_page()
            if text:
                page.insert_text((72, 72), text)
        return pdf.tobytes()


def test_pdf_extraction_preserves_page_numbers_after_blank_and_ocr_pages(monkeypatch):
    ocr_results = iter(["", "Scanned page three."])
    monkeypatch.setattr(pdf_utils.pytesseract, "image_to_string", lambda *args, **kwargs: next(ocr_results))

    pdf = make_pdf("First page.", "", "", "Fourth page.")
    assert pdf_utils.extract_pdf_pages(pdf) == [
        (1, "First page."),
        (3, "Scanned page three."),
        (4, "Fourth page."),
    ]


def test_document_list_delete_and_retrieval_are_scoped(client, auth_headers, monkeypatch, tmp_path):
    vector = [1.0] + [0.0] * 1535
    monkeypatch.setattr(
        ingestion.client.embeddings,
        "create",
        lambda *, model, input: SimpleNamespace(data=[
            SimpleNamespace(index=i, embedding=vector) for i, _ in enumerate(input)
        ]),
    )
    monkeypatch.setattr(rag, "get_embedding", lambda question: vector)
    monkeypatch.setattr(rag.client.responses, "create", lambda **kwargs: SimpleNamespace(output_text="Test answer."))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(document_jobs, "engine", db_engine)
    monkeypatch.setattr(pdf_utils.pytesseract, "image_to_string", lambda *args, **kwargs: "")
    queued_args = []

    def fake_enqueue(function, *args, **options):
        assert function == "ai_task_manager.document_jobs.process_pdf_job"
        queued_args.extend(args)
        return SimpleNamespace(id="test-job")

    monkeypatch.setattr(ai.document_queue, "enqueue", fake_enqueue)

    second_headers = register_and_login(client, "another_owner", "another@example.com", "test123456")
    first_user = client.get("/me", headers=auth_headers).json()["id"]
    second_user = client.get("/me", headers=second_headers).json()["id"]
    base_url = "/ai/documents"
    assert client.get(base_url).status_code == 401
    assert client.delete(f"{base_url}/1").status_code == 401

    pdf = client.post(
        f"{base_url}/upload-async",
        headers=auth_headers,
        files={"file": ("notes.pdf", make_pdf("", "Private PDF text."), "application/pdf")},
        data={"source_id": "same-source"},
    )
    assert pdf.status_code == 202, pdf.text
    assert client.get(base_url, headers=auth_headers).json() == []
    job_result = document_jobs.process_pdf_job(*queued_args)
    raw = client.post(
        base_url,
        headers=second_headers,
        json={"source_id": "same-source", "text": "Another account's private text."},
    )
    assert raw.status_code == 200, raw.text

    first_doc, = client.get(base_url, headers=auth_headers).json()
    second_doc, = client.get(base_url, headers=second_headers).json()
    assert first_doc["filename"] == "notes.pdf"
    assert first_doc["chunk_count"] == job_result["chunk_count"] == 1
    assert first_doc["indexed_at"] is not None
    assert second_doc["filename"] is None
    assert first_doc["source_id"] == second_doc["source_id"] == "same-source"
    assert first_doc["id"] != second_doc["id"]

    for headers, filename, page_number, excerpt in [
        (auth_headers, "notes.pdf", 2, "Private PDF text."),
        (second_headers, None, None, "Another account's private text."),
    ]:
        answer = client.post("/ai/ask-docs", headers=headers, json={"question": "notes"})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        chunk_id, = body["retrieved_chunk_ids"]
        assert body["sources"] == [{
            "chunk_id": chunk_id,
            "source_id": "same-source",
            "filename": filename,
            "page_number": page_number,
            "text": excerpt,
        }]

    first_url = f"{base_url}/{first_doc['id']}"
    forbidden = client.delete(first_url, headers=second_headers)
    missing = client.delete(f"{base_url}/999999", headers=second_headers)
    assert forbidden.status_code == missing.status_code == 404
    assert forbidden.json() == missing.json()

    with Session(db_engine) as db:
        assert [row["text"] for row in rag.db_semantic_retrieve("notes", db, first_user)] == [
            "Private PDF text."
        ]

    response = client.delete(first_url, headers=auth_headers)
    assert response.status_code == 204
    assert not response.content
    assert client.delete(first_url, headers=auth_headers).status_code == 404
    assert client.get(base_url, headers=auth_headers).json() == []
    assert client.get(base_url, headers=second_headers).json() == [second_doc]
    with Session(db_engine) as db:
        assert rag.db_semantic_retrieve("notes", db, first_user) == []
        assert [row["text"] for row in rag.db_semantic_retrieve("notes", db, second_user)] == [
            "Another account's private text."
        ]
