"""Scénarios communs aux deux quarantaines : rejoués hors ligne contre ``QuarantineStore`` et en intégration contre
``PgQuarantineStore``, avec les mêmes résultats attendus. Chaque scénario a sa propre référence : une base suffit."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, get_args
from uuid import uuid4

from traderia.core.contracts.sources import LicenceRights, SourceDescriptor, SourceItem, SourceUse
from traderia.core.ids import uuid7
from traderia.core.ports import DECISION_USES, SourceReadPort
from traderia.sources.fake import FAKE_RIGHTS, fake_descriptor
from traderia.sources.read import QuarantineReader
from traderia.sources.rights import RightsPolicy
from traderia.sources.store import QuarantineConflictError, QuarantineRefusedError, QuarantineWriter

FETCHED = datetime(2026, 12, 8, 12, tzinfo=UTC)
SOURCE = "fake-news"
Outcome = Literal["stored", "refused", "conflict"]


def make(body: str, **overrides: Any) -> SourceItem:
    fields: dict[str, Any] = {
        "item_id": uuid7(),
        "source_id": SOURCE,
        "kind": "NEWS",
        "data_origin": "SIMULATED",
        "acquisition": "SIMULATED",
        "fetched_at": FETCHED,
        "available_at": FETCHED,
        "availability_basis": "OBSERVED_FETCH",
        "external_ref": "ref-" + uuid4().hex,
        "title": "t",
        "body": body,
        "rights": FAKE_RIGHTS,
    }
    fields.update(overrides)
    fields.setdefault("content_sha256", SourceItem.digest(fields["title"], fields["body"]))
    return SourceItem.model_validate(fields)


def following(previous: SourceItem, body: str, **overrides: Any) -> SourceItem:
    fields: dict[str, Any] = {
        "external_ref": previous.external_ref,
        "source_id": previous.source_id,
        "revision": previous.revision + 1,
        "supersedes": previous.item_id,
    }
    return make(body, **(fields | overrides))


@dataclass(frozen=True, slots=True)
class Scenario:
    """Lots écrits dans l'ordre, issue attendue de chacun, puis dernière révision attendue par référence."""

    batches: Sequence[Sequence[SourceItem]]
    outcomes: tuple[Outcome, ...]
    heads: dict[str, int | None] = field(default_factory=dict)


def _ref(item: SourceItem) -> str:
    assert item.external_ref is not None
    return item.external_ref


def _refused_successor(**overrides: Any) -> Scenario:
    first = make("v1")
    return Scenario([[first], [following(first, "v2", **overrides)]], ("stored", "refused"), {_ref(first): 1})


def _revision_in_two_batches() -> Scenario:
    first = make("v1")
    return Scenario([[first], [following(first, "v2")]], ("stored", "stored"), {_ref(first): 2})


def _revision_in_one_batch() -> Scenario:
    first = make("v1")
    return Scenario([[first, following(first, "v2")]], ("stored",), {_ref(first): 2})


def _one_refusal_stores_nothing() -> Scenario:
    good, last = make("good"), make("last")
    orphan = make("orphan", revision=2, supersedes=uuid7())
    return Scenario([[good, orphan, last]], ("refused",), {_ref(good): None, _ref(last): None, _ref(orphan): None})


def _one_conflict_stores_nothing() -> Scenario:
    first, good = make("v1"), make("good")
    second_chain = make("v1-bis", external_ref=first.external_ref)
    return Scenario([[first], [good, second_chain]], ("stored", "conflict"), {_ref(first): 1, _ref(good): None})


def _branch() -> Scenario:
    first = make("v1")
    batches = [[first], [following(first, "v2")], [following(first, "v2-bis")]]
    return Scenario(batches, ("stored", "stored", "conflict"), {_ref(first): 2})


def _same_identifier() -> Scenario:
    first = make("v1")
    other = make("other", item_id=first.item_id)
    return Scenario([[first], [other]], ("stored", "conflict"), {_ref(first): 1, _ref(other): None})


def _same_content_without_reference() -> Scenario:
    body, good = "same " + uuid4().hex, make("good")
    batches = [[make(body, external_ref=None)], [good, make(body, external_ref=None)]]
    return Scenario(batches, ("stored", "conflict"), {_ref(good): None})


def _same_content_twice_in_one_batch() -> Scenario:
    body, good = "same " + uuid4().hex, make("good")
    return Scenario(
        [[good, make(body, external_ref=None), make(body, external_ref=None)]], ("conflict",), {_ref(good): None}
    )


def _known_content_without_reference() -> Scenario:
    """Le contenu existe déjà sous une référence : sa reprise sans référence n'apporte rien."""
    first = make("same " + uuid4().hex)
    return Scenario([[first], [make(first.body, external_ref=None)]], ("stored", "conflict"), {_ref(first): 1})


def _known_content_as_a_revision_without_reference() -> Scenario:
    """Contenu déjà connu, mais porté par une révision sans référence : refus de succession, pas doublon."""
    known, first = make("same " + uuid4().hex, external_ref=None), make("v1")
    orphaned = following(first, known.body, external_ref=None)
    return Scenario([[known, first], [orphaned]], ("stored", "refused"), {_ref(first): 1})


def _same_content_under_two_references() -> Scenario:
    """Deux références sont deux publications : chacune garde sa chaîne, même à contenu égal."""
    first = make("same " + uuid4().hex)
    second = make(first.body)
    return Scenario([[first], [second]], ("stored", "stored"), {_ref(first): 1, _ref(second): 1})


def _same_content_from_another_source() -> Scenario:
    body = "same " + uuid4().hex
    batches = [[make(body, external_ref=None)], [make(body, external_ref=None, source_id="other-news")]]
    return Scenario(batches, ("stored", "stored"))


def _no_storage_right() -> Scenario:
    item = make("v1", rights=FAKE_RIGHTS.model_copy(update={"storage": False}))
    return Scenario([[item]], ("refused",), {_ref(item): None})


def _nul(**overrides: Any) -> Scenario:
    item = make(**({"body": "b"} | overrides))
    return Scenario([[make("good"), item]], ("refused",))


SCENARIOS: dict[str, Callable[[], Scenario]] = {
    "revision_in_two_batches": _revision_in_two_batches,
    "revision_in_one_batch": _revision_in_one_batch,
    "one_refusal_stores_nothing": _one_refusal_stores_nothing,
    "one_conflict_stores_nothing": _one_conflict_stores_nothing,
    "branch": _branch,
    "same_identifier": _same_identifier,
    "same_content_without_reference": _same_content_without_reference,
    "same_content_twice_in_one_batch": _same_content_twice_in_one_batch,
    "known_content_without_reference": _known_content_without_reference,
    "known_content_as_a_revision_without_reference": _known_content_as_a_revision_without_reference,
    "same_content_under_two_references": _same_content_under_two_references,
    "same_content_from_another_source": _same_content_from_another_source,
    "no_storage_right": _no_storage_right,
    "revision_of_another_source": lambda: _refused_successor(source_id="other-news"),
    "revision_of_another_kind": lambda: _refused_successor(kind="MACRO"),
    "revision_of_another_reference": lambda: _refused_successor(external_ref="ref-" + uuid4().hex),
    "revision_without_reference": lambda: _refused_successor(external_ref=None),
    "revision_of_another_origin": lambda: _refused_successor(data_origin="EXTERNAL_HISTORICAL", acquisition="LIVE"),
    "skipped_revision": lambda: _refused_successor(revision=3),
    "nul_in_body": lambda: _nul(body="a\x00b"),
    "nul_in_title": lambda: _nul(title="a\x00b"),
    "nul_in_reference": lambda: _nul(external_ref="a\x00" + uuid4().hex),
    "nul_in_url": lambda: _nul(url="https://e.invalid/\x00"),
    "nul_in_language": lambda: _nul(language="e\x00n"),
    "nul_in_evidence": lambda: _nul(rights=FAKE_RIGHTS.model_copy(update={"evidence": "a\x00b"})),
}


def play(store: QuarantineWriter, scenario: Scenario) -> None:
    outcomes: list[Outcome] = []
    for batch in scenario.batches:
        try:
            store.put_batch(batch, FETCHED + timedelta(seconds=1))
            outcomes.append("stored")
        except QuarantineConflictError:
            outcomes.append("conflict")
        except QuarantineRefusedError:
            outcomes.append("refused")
    assert tuple(outcomes) == scenario.outcomes
    for ref, revision in scenario.heads.items():
        head = store.latest_for(SOURCE, ref)
        assert (None if head is None else head.revision) == revision


# --- droits de lecture : un contenu par usage refusé ------------------------------------------------------------------

READ_USES: tuple[SourceUse, ...] = tuple(
    use
    for use in get_args(SourceUse)
    if use not in ("AUTOMATED_COLLECTION", "STORAGE")  # sans eux, rien n'est stocké
)
ALL_RIGHTS = FAKE_RIGHTS.model_copy(update={"model_training": True})


def without(use: SourceUse) -> LicenceRights:
    return ALL_RIGHTS.model_copy(update={use.lower(): False})


def items_by_denied_use(source_id: str) -> dict[SourceUse | None, SourceItem]:
    """Un contenu avec tous les droits (clé ``None``) et un contenu par droit absent à la collecte."""
    items: dict[SourceUse | None, SourceItem] = {None: make("all", source_id=source_id, rights=ALL_RIGHTS)}
    items |= {use: make(f"no {use}", source_id=source_id, rights=without(use)) for use in READ_USES}
    return items


def check_every_use(
    reader: Callable[[RightsPolicy], SourceReadPort | QuarantineReader],
    items: dict[SourceUse | None, SourceItem],
    source_id: str,
    instant: datetime,
) -> None:
    def descriptor(rights: LicenceRights, status: str = "ACTIVE") -> SourceDescriptor:
        return fake_descriptor(source_id, ["NEWS"], rights=rights, status=status)

    def read(current: SourceDescriptor, use: SourceUse) -> Any:
        port: Any = reader(RightsPolicy({source_id: current}))
        return port.visible_items(instant, uses=frozenset({use}), source_id=source_id)

    everything = {item.item_id for item in items.values()}
    for use in READ_USES:
        denied = items[use].item_id
        result = read(descriptor(ALL_RIGHTS), use)
        assert set(result.withheld) == {denied}, use  # droit absent à la collecte
        assert {i.item_id for i in result.items} == everything - {denied}, use
        assert all(i.untrusted and i.quarantined for i in result.items)
        narrowed = read(descriptor(without(use)), use)  # droit retiré depuis
        assert narrowed.items == () and set(narrowed.withheld) == everything, use
        suspended = read(descriptor(ALL_RIGHTS, "SUSPENDED"), use)
        assert (suspended.items == ()) == (use in DECISION_USES), use


def complete_item(source_id: str) -> SourceItem:
    """Tous les champs facultatifs remplis : l'aller-retour par la base rend exactement le même contenu."""
    return make(
        "é\n€ 😀 'quoted' \\ {brace}",
        source_id=source_id,
        kind="MACRO",
        data_origin="EXTERNAL_HISTORICAL",
        acquisition="HISTORICAL_DOWNLOAD",
        availability_basis="OFFICIAL_VINTAGE",
        available_at=FETCHED - timedelta(days=3),
        published_at=FETCHED - timedelta(days=4),
        vintage=date(2026, 12, 4),
        url="https://e.invalid/a?b=c",
        symbols=("EURUSD", "US30#", "NULL"),
        language="fr",
    )
