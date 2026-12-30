import asyncio
import os
from io import BytesIO
from uuid import uuid4

import asyncpg
import httpx
import pytest
from docx import Document
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app import db, material_worker, materials
from app.api.supabase_auth import require_account_owner
from app.extract_document import MAX_TEXT_BYTES, DocumentError, extract
from app.main import app
from app.turns import build_turn


def test_file_limits_and_formats():
    for name, size in (("bad.exe", 1), ("../cv.pdf", 1), ("a.md", 0), ("a.txt", 10485761)):
        with pytest.raises(ValidationError):
            materials.Material(name=name, size=size)
    assert extract("md", b"# CV\n\n- built queues") == "# CV\n\n- built queues"
    for data in (b"\x00abc", b"\xff", b"  ", b"x" * (MAX_TEXT_BYTES + 1)):
        with pytest.raises(DocumentError):
            extract("txt", data)


async def test_extractors_run_out_of_process():
    doc = Document()
    doc.add_heading("Experience", 1)
    doc.add_table(rows=1, cols=2).cell(0, 1).text = "PostgreSQL"
    buf = BytesIO()
    doc.save(buf)
    word = await material_worker.extract("cv.DOCX", buf.getvalue())
    assert "Experience" in word["text"] and "PostgreSQL" in word["text"]
    pdf = PdfWriter()
    pdf.add_blank_page(width=200, height=200)
    buf = BytesIO()
    pdf.write(buf)
    assert "OCR" in (await material_worker.extract("scan.pdf", buf.getvalue()))["error"]
    page = pdf.pages[0]
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 10 Td (Project details) Tj ET")
    page[NameObject("/Contents")] = stream
    buf = BytesIO()
    pdf.write(buf)
    parsed = await material_worker.extract("cv.pdf", buf.getvalue())
    assert "Project details" in parsed["text"] and "[Page 1]" in parsed["text"]
    assert "error" in await material_worker.extract("broken.pdf", b"damaged")
    assert "error" in await material_worker.extract("broken.docx", b"damaged")


async def test_snapshot_does_not_mutate_an_inflight_request(monkeypatch):
    rows = [{"name": "cv.txt", "status": "processing", "body": None}]

    async def snapshot(cid, owner, *, context):
        assert context and owner == "candidate"
        return rows

    async def transcript(cid, *, user_id):
        return [{"role": "assistant", "content": "What did you build?"}]

    monkeypatch.setattr(db, "get_messages", transcript)
    monkeypatch.setattr(materials, "list_files", snapshot)
    conversation = {"id": str(uuid4())}
    first = await build_turn(conversation, "candidate", "A queue", "Interview")
    rows[0].update(status="ready", body="Kafka project")
    assert "1 interview" in first[0]["content"] and "Kafka" not in str(first)
    second = await build_turn(conversation, "candidate", "An API", "Interview")
    assert "Kafka project" in second[1]["content"]
    assert second[-1] == {"role": "user", "content": "An API"}
    rows.clear()
    assert "Kafka project" in second[1]["content"]
    assert "Kafka" not in str(await build_turn(conversation, "candidate", "Next", "Interview"))


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("MATERIALS_TEST_DSN"), reason="Requires a test PostgreSQL database",
)
async def test_queue_and_owner_isolation(monkeypatch):
    # Use a new schema on an explicitly selected test database.
    dsn = os.environ["MATERIALS_TEST_DSN"]
    schema = "materials_test_" + uuid4().hex
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute("CREATE SCHEMA " + schema)
        try:
            async with asyncpg.create_pool(dsn, min_size=1, max_size=4,
                                           server_settings={"search_path": schema}) as pool:
                monkeypatch.setattr(db, "_pool", pool)
                await pool.execute(db.SCHEMA_PATH.read_text())
                await pool.execute(db.SCHEMA_PATH.read_text())
                monkeypatch.setattr(app.state, "materials_wakeup", asyncio.Event(), raising=False)
                app.dependency_overrides[require_account_owner] = lambda: "owner"
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                            base_url="http://localhost") as client:
                    await check_pipeline(client, pool, monkeypatch)
        finally:
            app.dependency_overrides.pop(require_account_owner, None)
            await connection.execute("DROP SCHEMA " + schema + " CASCADE")

    finally:
        await connection.close()


async def check_pipeline(client, pool, monkeypatch):
    body = b"Built a payment queue"
    meta = {"name": "project.md", "size": len(body)}
    path = "/api/conversations"
    assert (await client.post(path, json={"materials": [meta] * 6})).status_code == 422
    created = await client.post(path, json={"interview_type": "Project interview",
                                            "materials": [meta, {"name": "bad.pdf", "size": 3}]})
    assert created.status_code == 200, created.text
    interview = created.json()
    cid = interview["id"]
    url = f"{path}/{cid}/materials"
    first, second = interview["materials"]
    target = url + "/" + first["id"]
    app.dependency_overrides[require_account_owner] = lambda: "stranger"
    assert (await client.get(url)).status_code == 404
    assert (await client.put(target, content=body)).status_code == 404
    assert (await client.patch(url, json={"remove": [first["id"]]})).status_code == 404
    app.dependency_overrides[require_account_owner] = lambda: "owner"
    assert (await client.put(target, content=body + b"!")).status_code == 413
    assert (await client.put(target, content=body)).status_code == 200
    assert (await client.put(target, content=body)).status_code == 409
    assert (await client.put(url + "/" + second["id"], content=b"bad")).status_code == 200
    assert app.state.materials_wakeup.is_set()

    started, finish = asyncio.Event(), asyncio.Event()
    original = material_worker.extract

    async def delayed(name, raw):
        started.set()
        await finish.wait()
        return await original(name, raw)

    monkeypatch.setattr(material_worker, "extract", delayed)
    task = asyncio.create_task(material_worker.process_next())
    try:
        await asyncio.wait_for(started.wait(), 3)
        before = await asyncio.wait_for(build_turn(interview, "owner", "Hello", ""), 2)
        assert "2 interview" in before[0]["content"]
    finally:
        finish.set()
        assert await task
    assert "payment queue" not in str(before)
    assert "payment queue" in str(await build_turn(interview, "owner", "My work", ""))
    assert await material_worker.process_next()
    assert not await material_worker.process_next()
    rows = (await client.get(url)).json()
    assert {row["status"] for row in rows} == {"ready", "failed"}
    assert "payment queue" not in str(rows)
    sources = await pool.fetchval(
        "SELECT count(*) FROM interview_materials WHERE source IS NOT NULL",
    )
    assert sources == 0
    reopened = (await client.get(f"{path}/{cid}")).json()
    assert len(reopened["materials"]) == 2 and len(reopened["messages"]) == 1
    result = await client.patch(url, json={"remove": [first["id"], second["id"]], "add": [meta]})
    assert len(result.json()["added"]) == 1
    assert "payment queue" not in str(await build_turn(interview, "owner", "Next", ""))

    # A worker can be interrupted after upload. Restarting picks up the same bytes.
    item = result.json()["added"][0]
    assert (await client.put(url + "/" + item["id"], content=body)).status_code == 200
    started.clear()
    finish.clear()
    job = asyncio.create_task(material_worker.process_next())
    await asyncio.wait_for(started.wait(), 3)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    finish.set()
    assert await material_worker.process_next()
    assert (await client.get(url)).json()[0]["status"] == "ready"

    # A second file over the combined budget fails independently.
    large = b"x" * MAX_TEXT_BYTES
    changed = await client.patch(url, json={"add": [{"name": "long.txt", "size": len(large)}]})
    large_id = changed.json()["added"][0]["id"]
    assert (await client.put(url + "/" + large_id, content=large)).status_code == 200
    assert await material_worker.process_next()
    rows = (await client.get(url)).json()
    assert any(row["status"] == "failed" and "limit" in row["error"] for row in rows)
    assert any(row["status"] == "ready" for row in rows)
