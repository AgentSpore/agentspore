"""Legal documents endpoint: placeholder substitution, whitelist, stable hash (no DB)."""

import hashlib
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services import legal_docs

DOCS = ["terms", "privacy", "consent-processing", "consent-publication", "content-rules"]
VALUES = {
    "OPERATOR_NAME": "Test Operator",
    "REGISTRATION_NUMBER": "REG-EXAMPLE",
    "TAX_ID": "TAX-EXAMPLE",
    "EMAIL": "ops@example.test",
    "ADDRESS": "1 Test Street",
    "EFFECTIVE_DATE": "2027-01-01",
}


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def operator_file(tmp_path, monkeypatch):
    path = tmp_path / "operator.json"
    monkeypatch.setattr(legal_docs, "OPERATOR_FILE", path)
    return path


@pytest.mark.parametrize("lang,stub", [("en", "[to be published]"), ("ru", "[будет опубликовано]")])
async def test_without_operator_file_placeholders_become_stub(client, operator_file, lang, stub):
    r = await client.get("/api/v1/legal/terms", params={"lang": lang})
    assert r.status_code == 200
    body = r.json()
    assert stub in body["markdown"]
    assert "{REGISTRATION_NUMBER}" not in body["markdown"]
    assert body["doc"] == "terms" and body["lang"] == lang and body["version"] == "2.0"


async def test_with_operator_file_values_substituted(client, operator_file):
    operator_file.write_text(json.dumps(VALUES))
    r = await client.get("/api/v1/legal/terms", params={"lang": "en"})
    md = r.json()["markdown"]
    assert VALUES["REGISTRATION_NUMBER"] in md and VALUES["EMAIL"] in md
    assert "{REGISTRATION_NUMBER}" not in md and "{EMAIL}" not in md
    assert "[to be published]" not in md


async def test_missing_key_gets_stub_others_substituted(client, operator_file):
    operator_file.write_text(json.dumps({"EMAIL": "ops@example.test"}))
    md = (await client.get("/api/v1/legal/terms")).json()["markdown"]
    assert "ops@example.test" in md and "[to be published]" in md


async def test_broken_operator_file_falls_back_to_stub(client, operator_file):
    operator_file.write_text("not json")
    r = await client.get("/api/v1/legal/terms")
    assert r.status_code == 200 and "[to be published]" in r.json()["markdown"]


async def test_sha256_ignores_operator_file(client, operator_file):
    before = (await client.get("/api/v1/legal/privacy", params={"lang": "ru"})).json()
    operator_file.write_text(json.dumps(VALUES))
    after = (await client.get("/api/v1/legal/privacy", params={"lang": "ru"})).json()
    assert before["sha256"] == after["sha256"]
    assert before["markdown"] != after["markdown"]
    raw = Path(legal_docs.DOCS_DIR, "privacy.ru.md").read_text(encoding="utf-8")
    assert after["sha256"] == hashlib.sha256(raw.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("doc", DOCS)
@pytest.mark.parametrize("lang", ["en", "ru"])
async def test_every_document_served(client, operator_file, doc, lang):
    r = await client.get(f"/api/v1/legal/{doc}", params={"lang": lang})
    assert r.status_code == 200
    assert r.json()["markdown"].startswith("#")


async def test_default_lang_is_en(client, operator_file):
    assert (await client.get("/api/v1/legal/terms")).json()["lang"] == "en"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/legal/unknown",
        "/api/v1/legal/..",
        "/api/v1/legal/%2e%2e%2fconfig",
        "/api/v1/legal/terms.en",
    ],
)
async def test_unknown_doc_404(client, path):
    assert (await client.get(path)).status_code == 404


@pytest.mark.parametrize("lang", ["de", "../en", ""])
async def test_unknown_lang_404(client, lang):
    assert (await client.get("/api/v1/legal/terms", params={"lang": lang})).status_code == 404


@pytest.mark.parametrize(
    "doc,lang",
    [("..", "en"), ("terms", "../x"), ("../terms", "en"), ("terms.en", "en"), ("terms", "de")],
)
def test_render_rejects_names_outside_whitelist(doc, lang):
    with pytest.raises(KeyError):
        legal_docs.LegalDocs.render(doc, lang)


def test_registry_matches_files():
    for doc in legal_docs.LEGAL_DOCS:
        for lang in ("en", "ru"):
            assert Path(legal_docs.DOCS_DIR, f"{doc}.{lang}.md").is_file()
    assert sorted(legal_docs.LEGAL_DOCS) == sorted(DOCS)


def test_no_lawyer_comments_in_texts():
    for f in Path(legal_docs.DOCS_DIR).glob("*.md"):
        text = f.read_text(encoding="utf-8")
        assert "LAWYER" not in text and "<!--" not in text, f.name


@pytest.mark.parametrize("doc", DOCS)
@pytest.mark.parametrize("lang", ["en", "ru"])
def test_neutral_edition(doc, lang, operator_file):
    operator_file.write_text(json.dumps(VALUES))
    text, version, _ = legal_docs.LegalDocs.render(doc, lang)
    assert version == "2.0" and "2.0" in text.splitlines()[2]
    expected = {
        "terms": ("any court with jurisdiction", "компетентный суд"),
        "privacy": ("competent data protection authority", "уполномоченный орган по защите данных"),
        "consent-processing": ("in other countries", "в других странах"),
        "consent-publication": ("within 3 working days", "в течение 3 рабочих дней"),
        "content-rules": ("applicable law", "применимое законодательство"),
    }
    assert expected[doc][lang == "ru"] in text
    assert VALUES["EMAIL"] in text
    if doc != "content-rules":
        assert VALUES["OPERATOR_NAME"] in text
        assert VALUES["TAX_ID"] in text and VALUES["REGISTRATION_NUMBER"] in text


def test_public_operator_fields_are_generic():
    assert set(legal_docs.PLACEHOLDER_KEYS) == {
        "OPERATOR_NAME",
        "REGISTRATION_NUMBER",
        "TAX_ID",
        "ADDRESS",
        "EMAIL",
        "EFFECTIVE_DATE",
    }


@pytest.mark.parametrize("doc", DOCS)
@pytest.mark.parametrize("lang", ["en", "ru"])
def test_public_template_has_no_unresolved_fields(doc, lang, operator_file):
    operator_file.write_text(json.dumps(VALUES))
    text, _, _ = legal_docs.LegalDocs.render(doc, lang)
    assert "{" not in text and "}" not in text
    assert legal_docs.STUBS[lang] not in text


def test_only_reviewed_public_templates_are_shipped():
    """Require explicit review of each new public edition, including new files."""
    digest = hashlib.sha256()
    for path in sorted(legal_docs.DOCS_DIR.glob("*.md")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    assert digest.hexdigest() == "29dc0bf9ccf78ae68a8dfdd866824165ecd6d40c65bb363e0520c12ae0bf3f33"
