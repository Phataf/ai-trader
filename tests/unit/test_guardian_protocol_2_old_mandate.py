"""Un mandat signé avant le protocole 2 (ADR 0051) : le registre qui le porte se relit, un envoi neuf est refusé.

Le champ ``qualified_ea_version`` entre dans la forme canonique du mandat et ``Mandate`` passe en version 2 : une
enveloppe signée avant le changement ne repasse plus la vérification à l'enregistrement, mais un registre déjà écrit se
relit (il lit la charge par ``model_validate``, sans contrôle canonique) et rend le même mandat, sans version qualifiée.
Les sorties sous l'ancien mandat ne dépendent d'aucun contrôle d'entrée du gardien.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from traderia.control.boundaries import mandate_for_account
from traderia.control.registry import mandate_registry
from traderia.core.contracts import Mandate, SignedEnvelope
from traderia.core.contracts.guardian import GuardianRules
from traderia.core.signing import (
    ED25519_ALGORITHM,
    SignatureError,
    _envelope_input,
    canonical_json,
    seal,
    verify_archived_envelope,
)
from traderia.storage.chained_log import ChainedLog

pytestmark = pytest.mark.unit

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
SIGNED_AT = NOW - timedelta(hours=1)


def old_envelope(document: Mandate) -> SignedEnvelope:
    """Enveloppe telle que l'ancien code la signait : version 1 du mandat, règles du gardien sans la version.

    ``_envelope_input`` est privée : il faut refaire à la main l'enveloppe que ``seal`` ne sait plus produire."""
    payload: dict[str, Any] = json.loads(canonical_json(document))
    guardian = dict(payload["guardian"])
    guardian.pop("qualified_ea_version", None)
    payload["guardian"] = guardian
    return signed_in_version_one(payload)


def signed_in_version_one(payload: dict[str, Any]) -> SignedEnvelope:
    fields: dict[str, object] = {
        "envelope_version": 1,
        "doc_type": "Mandate",
        "doc_version": 1,
        "algorithm": ED25519_ALGORITHM,
        "key_id": "owner-2026",
        "signed_at": SIGNED_AT,
        "payload": payload,
    }
    signature = base64.b64encode(OWNER.sign(_envelope_input(fields))).decode("ascii")
    return SignedEnvelope.model_validate({**fields, "signature": signature})


def write_old_registry(path: Path, envelope: SignedEnvelope) -> None:
    """Enregistrement tel que ``DocumentRegistry.register`` l'écrivait avant le changement."""

    def build(_records: object) -> dict[str, Any]:
        return {
            "kind": "document_registered",
            "doc_type": "Mandate",
            "doc_id": "m1-demo",
            "version": 1,
            "envelope_sha256": hashlib.sha256(envelope.signature.encode("ascii")).hexdigest(),
            "content_sha256": hashlib.sha256(b"m1-demo").hexdigest(),
            "received_at": NOW.isoformat(),
            "effective_at": NOW.isoformat(),
            "immediate": True,
            "envelope": envelope.model_dump(mode="json"),
        }

    ChainedLog(path).append(build)


def test_a_registry_written_before_the_change_is_read_again_without_a_qualified_version(tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    write_old_registry(path, old_envelope(mandate()))
    registry = mandate_registry(path)
    (entry,) = registry.entries()
    assert entry.document.mandate_id == "m1-demo"
    assert entry.document.guardian.qualified_ea_version is None
    in_force = registry.in_force(NOW)
    assert in_force == [entry.document]
    assert mandate_for_account(in_force, "xm-demo-a") == entry.document  # le mandat en vigueur d'un compte


def test_an_envelope_signed_before_the_change_is_no_longer_registered(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    with pytest.raises(SignatureError):
        registry.register(old_envelope(mandate()), KEYS, now=NOW)
    assert registry.entries() == []


def test_only_the_version_refuses_an_old_envelope_already_in_the_current_form(tmp_path: Path) -> None:
    """La charge a déjà la forme d'aujourd'hui : sans la version du contrat, rien d'autre ne la refuserait."""
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    envelope = signed_in_version_one(json.loads(canonical_json(mandate())))
    with pytest.raises(SignatureError, match="version de document"):
        registry.register(envelope, KEYS, now=NOW)
    assert registry.entries() == []


def test_a_mandate_signed_now_is_registered_in_version_two_with_the_version_null(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    envelope = seal(mandate(), OWNER, "owner-2026", SIGNED_AT)
    entry = registry.register(envelope, KEYS, now=NOW)
    assert envelope.doc_version == 2
    assert entry.document.guardian.qualified_ea_version is None
    assert envelope.model_dump(mode="json")["payload"]["guardian"]["qualified_ea_version"] is None


def test_a_mandate_with_a_qualified_version_is_signed_and_read_back_unchanged(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    document = mandate(guardian=GuardianRules(qualified_ea_version="0.3.0"))
    entry = registry.register(seal(document, OWNER, "owner-2026", SIGNED_AT), KEYS, now=NOW)
    assert entry.document.guardian.qualified_ea_version == "0.3.0"
    assert registry.active("m1-demo", NOW) == document


def test_an_envelope_signed_before_the_change_stays_verifiable_as_an_archive() -> None:
    """La table livrée (``KNOWN_SIGNED_VERSIONS``, sans table passée en paramètre) connaît la version 1 du mandat."""
    envelope = old_envelope(mandate())
    before = envelope.model_dump(mode="json")
    archived = verify_archived_envelope(envelope, KEYS)
    assert archived.doc_version == 1
    assert archived.payload_canonical == canonical_json(envelope.payload)
    assert envelope.model_dump(mode="json") == before  # ni réécrite, ni re-signée
