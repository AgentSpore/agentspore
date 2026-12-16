"""Legal texts shipped in the repo; operator details are filled in from a file outside git."""

import hashlib
import json
import re
from pathlib import Path

DOCS_DIR = Path(__file__).resolve().parent.parent / "legal_docs"
OPERATOR_FILE = Path("/app/legal/operator.json")

LEGAL_DOCS: dict[str, str] = {
    "terms": "2.0",
    "privacy": "2.0",
    "consent-processing": "2.0",
    "consent-publication": "2.0",
    "content-rules": "2.0",
}
LANGUAGES = ("en", "ru")
PLACEHOLDER_KEYS = (
    "OPERATOR_NAME",
    "REGISTRATION_NUMBER",
    "TAX_ID",
    "EMAIL",
    "ADDRESS",
    "EFFECTIVE_DATE",
)
STUBS = {"en": "[to be published]", "ru": "[будет опубликовано]"}
_PLACEHOLDER = re.compile(r"\{(" + "|".join(PLACEHOLDER_KEYS) + r")\}")


class LegalDocs:
    @staticmethod
    def _operator_values() -> dict[str, str]:
        """Operator details from the mounted file; a missing or broken file yields no values."""
        try:
            data = json.loads(OPERATOR_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(v, str) and v.strip()}

    @classmethod
    def render(cls, doc: str, lang: str) -> tuple[str, str, str]:
        """Return (markdown with details filled in, version, sha256 of the text before filling).

        Raises KeyError for a document or language outside the whitelist.
        """
        if doc not in LEGAL_DOCS or lang not in LANGUAGES:
            raise KeyError(f"{doc}.{lang}")
        raw = (DOCS_DIR / f"{doc}.{lang}.md").read_text(encoding="utf-8")
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        values = cls._operator_values()
        text = _PLACEHOLDER.sub(lambda m: values.get(m.group(1), STUBS[lang]), raw)
        return text, LEGAL_DOCS[doc], digest
