"""Protocole 2 du gardien (ADR 0051) : lecture du texte MQL5, sans compilation ni terminal.

Les exemples de ``tests/fixtures/guardian_protocol_2/`` sont transcrits de la source, jamais produits par un terminal :
ils fixent les noms et l'ordre des champs pour les deux côtés. Ces tests ne prouvent ni que le code compile, ni qu'il se
comporte comme prévu (testeur de stratégies, AC1-25).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from scripts.guardian_artifact import declared_mark, source_mark

from tests.guardian_lock_support import (
    CONFIRMING_BEATS,
    OWN_ORIGIN_PREFIX,
    REWRITE_AFTER_SECONDS,
    STALE_SECONDS_MAX,
    published_beat_age,
    run_script,
)
from tests.unit.test_mql5_guardian_source import EXPERT, LOCK_RULE, MQL5, PROTOCOL, REPO, SELF_TEST, code, function
from traderia.core.contracts.guardian import GuardianRules

pytestmark = pytest.mark.unit

FIXTURES = REPO / "tests" / "fixtures" / "guardian_protocol_2"
TRADE_FLAGS = {
    "terminal_connected": "TerminalInfoInteger(TERMINAL_CONNECTED)",
    "terminal_trade_allowed": "TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)",
    "mql_trade_allowed": "MQLInfoInteger(MQL_TRADE_ALLOWED)",
    "account_trade_allowed": "AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)",
    "account_trade_expert": "AccountInfoInteger(ACCOUNT_TRADE_EXPERT)",
}


def fixture(name: str) -> dict[str, Any]:
    loaded = json.loads((FIXTURES / f"{name}.json").read_text(encoding="ascii"))
    assert isinstance(loaded, dict)
    return loaded


def body(path: Path, name: str) -> str:
    """Corps d'une fonction libre d'un fichier MQL5."""
    found = re.search(rf"(?ms)^[\w ]+ {name}\([^{{]*\)\s*\{{(.*?)^  \}}", code(path))
    assert found, name
    return found.group(1)


def keys_written(text: str) -> list[str]:
    return re.findall(r'\\"(\w+)\\":', text)


def scalars(value: Any, path: str = "") -> dict[str, Any]:
    """Les scalaires d'un document, sous leur chemin, comme les range le lecteur JSON du gardien."""
    if isinstance(value, dict):
        items = [(str(key), inner) for key, inner in value.items()]
    elif isinstance(value, list):
        items = [(str(index), inner) for index, inner in enumerate(value)]
    else:
        return {path: value}
    found: dict[str, Any] = {}
    for key, inner in items:
        found |= scalars(inner, f"{path}.{key}" if path else key)
    return found


# --- numéros de protocole, par fichier -------------------------------------------------------------------------------


def test_each_file_has_its_own_protocol_number() -> None:
    numbers = dict(re.findall(r"#define (PROTOCOL_\w+) (\d+)", code(PROTOCOL)))
    assert numbers == {"PROTOCOL_STATUS": "2", "PROTOCOL_BEAT": "2", "PROTOCOL_CONFIG": "2", "PROTOCOL_LOCK": "1"}
    assert "PROTOCOL_VERSION" not in code(PROTOCOL) + code(EXPERT)
    for reader, number in (("ParseConfig", "CONFIG"), ("ParseBeat", "BEAT"), ("ParseLock", "LOCK")):
        assert f"SameAccount(json,PROTOCOL_{number})" in function(reader)
    assert "text+=IntegerToString(PROTOCOL_STATUS);" in function("WriteStatus")
    assert "text+=IntegerToString(PROTOCOL_LOCK);" in function("WriteLock")
    same = function("SameAccount")
    assert 'json.Integer("protocol",protocol) && protocol==expected' in same
    assert (fixture("status_valid")["protocol"], fixture("lock_guardian")["protocol"]) == (2, 1)
    assert fixture("heartbeat_with_lock_seen")["protocol"] == fixture("config_valid")["protocol"] == 2


# --- état : capacité de fermer et numéro magique ---------------------------------------------------------------------


def test_the_status_writes_the_fields_of_the_example_in_their_order() -> None:
    example = fixture("status_valid")
    expected: list[str] = []
    for key, value in example.items():
        expected.append(key)
        if isinstance(value, dict):
            expected.extend(value)
        if isinstance(value, list):
            expected.extend(value[0])
    assert keys_written(function("WriteStatus") + function("TradeFlagsJson")) != []
    status = function("WriteStatus")
    assert '\\"trade_flags\\":"+TradeFlagsJson()' in status
    written = keys_written(status)
    position = written.index("trade_flags") + 1
    written[position:position] = keys_written(function("TradeFlagsJson"))
    assert written == expected
    assert '\\"guardian_magic\\":"+IntegerToString(GuardianMagic)' in status
    assert '\\"can_close\\":"+(g_can_close ? "true" : "false")' in status


def test_the_largest_allowed_threshold_is_the_one_of_the_contract() -> None:
    bounds = GuardianRules.model_json_schema()["properties"]["heartbeat_stale_seconds"]
    assert f"#define STALE_SECONDS_MAX {bounds['maximum']}" in code(PROTOCOL)
    assert bounds["maximum"] == STALE_SECONDS_MAX
    assert "rules.stale_seconds>STALE_SECONDS_MAX" in function("ParseConfig")


@pytest.mark.parametrize("stale", [15, 60, STALE_SECONDS_MAX])
@pytest.mark.parametrize("waited", [0, 1, 60, STALE_SECONDS_MAX, STALE_SECONDS_MAX + 1, 5000])
def test_a_heartbeat_never_seen_is_published_as_stale_under_every_configuration(stale: int, waited: int) -> None:
    """Au démarrage, l'attente repart de zéro : publiée telle quelle, elle laisserait passer des entrées avant le
    premier battement. La valeur publiée dépasse donc tout seuil permis, et ne cache jamais une attente plus longue."""
    published = published_beat_age(seen=False, age=waited)
    assert published > stale
    assert published >= waited


@pytest.mark.parametrize("age", [0, 1, 60, 61, STALE_SECONDS_MAX, 5000])
def test_once_a_heartbeat_is_seen_its_real_age_is_published(age: int) -> None:
    assert published_beat_age(seen=True, age=age) == age


def test_only_the_status_publishes_the_raised_age() -> None:
    """La même attente décide du verrou sur battement périmé : elle reste comptée depuis le démarrage. Un gardien
    relancé avant le connecteur ne pose donc aucun verrou à son premier passage."""
    assert "long age=PublishedBeatAge(g_beat.valid,BeatAge(now));" in function("WriteStatus")
    assert code(EXPERT).count("PublishedBeatAge(") == 1
    assert "if(!g_beat.valid)returnwaited;" in "".join(function("BeatAge").split())
    assert "bool stale=BeatAge(now)>g_rules.stale_seconds;" in function("CheckOwnReasons")


def test_the_self_test_published_ages_agree_with_the_python_rule() -> None:
    cases = re.findall(r'Check\(PublishedBeatAge\((true|false),(\d+)\)==(\d+),"([^"]+)"\);', code(SELF_TEST))
    assert len(cases) == code(SELF_TEST).count("PublishedBeatAge(") >= 6
    for seen, age, expected, name in cases:
        assert published_beat_age(seen=seen == "true", age=int(age)) == int(expected), name
    assert {seen for seen, *_ in cases} == {"true", "false"}
    assert "TestBeatAge();" in body(SELF_TEST, "OnStart")


def test_can_close_is_the_and_of_the_five_flags_read_at_each_pass() -> None:
    reads = function("ReadTradeFlags")
    for name, call in TRADE_FLAGS.items():
        assert f"flags.{name}={call}!=0;" in reads, name
    assert reads.count("flags.") == len(TRADE_FLAGS)
    able = "".join(function("CanClose").split())
    assert able == "return" + "&&".join(f"flags.{name}" for name in TRADE_FLAGS) + ";"
    assert keys_written(function("TradeFlagsJson")) == list(TRADE_FLAGS)
    watch = function("WatchTrading")
    assert "ReadTradeFlags(g_trade_flags);" in watch and "CanClose(g_trade_flags)" in watch
    timer = function("OnTimer")
    assert timer.count("WatchTrading();") == 1
    assert timer.index("WatchTrading();") < timer.index("Protect(") < timer.index("WriteStatus(")
    # un seul endroit lit ces autorisations : l'état publié et la décision de fermer ne divergent jamais
    rest = code(EXPERT).replace(reads, "")
    for call in list(TRADE_FLAGS.values())[1:]:
        assert call not in rest, call


def test_every_change_of_the_ability_to_close_is_published() -> None:
    watch = function("WatchTrading")
    assert re.search(r"if\(g_trade_known && able==g_can_close\)\s*return;", watch)
    assert 'Report("TRADE_ENABLED","",true);' in watch
    assert 'Report("TRADE_DISABLED",TradeFlagsOff(),true);' in watch
    off = function("TradeFlagsOff")
    assert re.findall(r'"(\w+)', off) == [name for name in TRADE_FLAGS]
    report = function("Report")
    assert re.search(r"for\(int i=count-1; i>=0 && !always; i--\)", report)  # jamais avalé par la déduplication
    assert len(re.findall(r"\bReport\([^;]*,true\);", code(EXPERT))) == 2  # personne d'autre ne la contourne


def test_a_needed_close_that_cannot_leave_is_told_and_sends_nothing() -> None:
    protect = function("Protect")
    refused = re.search(r'if\(!g_can_close\)\s*\{\s*Report\("TRADE_DISABLED",TradeFlagsOff\(\)\);\s*return;', protect)
    assert refused
    assert refused.start() > protect.index("if(!needed)")
    assert refused.end() < protect.index("CloseSelectedPosition(")


# --- battement : le verrou désigné ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["heartbeat_without_lock_seen", "heartbeat_with_lock_seen", "heartbeat_with_fraction"])
def test_the_heartbeat_reader_knows_the_fields_of_the_examples(name: str) -> None:
    parse = function("ParseBeat")
    read = set(re.findall(r'json\.(?:Text|Integer|IsNull)\("([\w.]+)"', parse)) | {"protocol", "login"}
    found = scalars(fixture(name))
    assert set(found) <= read
    count = re.search(r"json\.Count\(\)!=\(beat\.has_seen \? (\d+) : (\d+)\)", parse)
    assert count
    assert len(found) == int(count.group(1 if fixture(name)["lock_seen"] else 2))


def test_a_named_lock_is_text_kept_as_written_and_never_empty() -> None:
    parse = function("ParseBeat")
    assert 'beat.has_seen=!json.IsNull("lock_seen");' in parse
    named = re.search(r"if\(beat\.has_seen\)\s*\{(.*?)\n     \}", parse, flags=re.S)
    assert named
    assert 'json.Text("lock_seen.origin",beat.seen_origin)' in named.group(1)
    assert 'json.Text("lock_seen.since_utc",beat.seen_since)' in named.group(1)
    assert "ParseUtc(beat.seen_since,instant)" in named.group(1)  # validé, puis gardé en texte
    assert 'beat.seen_origin==""' in named.group(1)
    for clearing in (function("ReadBeat"), function("Start")):
        assert re.search(r"ClearSeen\((?:current|g_beat)\);", clearing)


def test_the_rule_acknowledges_only_the_lock_the_heartbeat_names() -> None:
    source = code(LOCK_RULE)
    names = "".join(body(LOCK_RULE, "NamesLock").split())
    assert names == (
        "returnbeat.has_seen&&held.level!=LEVEL_NONE&&beat.seen_origin==held.origin&&beat.seen_since==held.since;"
    )
    assert re.search(
        r"if\(beat\.valid && beat\.written>m_held_since && beat\.level>=m_held\.level && NamesLock\(beat,m_held\)\)"
        r"\s*m_acknowledged=true;",
        source,
    )
    assert source.count("m_acknowledged=true;") == 1
    assert source.count("seen_origin==") == source.count("seen_since==") == 1  # un seul endroit compare le couple
    assert f"#define CONFIRMING_BEATS {CONFIRMING_BEATS}\n" in source
    assert re.search(rf"#define REWRITE_AFTER_SECONDS {REWRITE_AFTER_SECONDS}\s", source)


def test_an_own_lock_carries_the_mark_of_its_event() -> None:
    assert (
        f'return "{OWN_ORIGIN_PREFIX}"+IntegerToString(token)+"-"+IntegerToString(now_ms);'
        in body(LOCK_RULE, "OwnLockOrigin")
    )  # fmt: skip
    own = function("SetOwnLock")
    assert "lock.origin=OwnLockOrigin(g_lease_token,NowMs());" in own
    assert 'origin="GUARDIAN"' not in code(EXPERT)
    timer = function("OnTimer")
    assert timer.index("ClaimLease()") < timer.index("CheckOwnReasons(")  # le jeton est tiré avant tout verrou


# --- configuration : la version qualifiée -----------------------------------------------------------------------------


def test_another_qualified_version_is_refused_and_the_last_rules_stay() -> None:
    read = function("ReadConfig")
    refused = re.search(r'if\(version!="" && version!=EA_VERSION\)\s*\{(.*?)\n     \}', read, flags=re.S)
    assert refused
    assert "g_rejected_sha=sha;" in refused.group(1)
    assert 'Report("CONFIG_VERSION_REFUSED");' in refused.group(1)
    assert refused.group(1).rstrip().endswith("return;")
    assert read.index("ParseConfig(") < refused.start() < read.index("g_rules=rules;") < read.index("g_config_sha=sha;")


def test_a_null_version_keeps_the_protections() -> None:
    """Nulle veut dire « aucune version qualifiée » : l'entrée est refusée par le connecteur, mais le gardien garde ses
    règles de marge et de position sans stop."""
    parse = function("ParseConfig")
    assert re.search(
        r'version="";\s*if\(!json\.IsNull\("rules\.qualified_ea_version"\)\)\s*\{\s*'
        r'if\(!json\.Text\("rules\.qualified_ea_version",version\) \|\| version=="" \|\| StringLen\(version\)>16\)'
        r"\s*return false;",
        parse,
    )


@pytest.mark.parametrize("name", ["config_valid", "config_no_version", "config_other_version"])
def test_the_configuration_reader_knows_the_fields_of_the_examples(name: str) -> None:
    read = set(re.findall(r'json\.(?:Text|Integer|Decimal|IsNull)\("([\w.]+)"', function("ParseConfig")))
    found = scalars(fixture(name))
    magics = {path for path in found if path.startswith("managed_magics.")}
    assert set(found) - magics == (read - {"managed_magics."}) | {"protocol", "login"}
    assert f"#define CONFIG_FIXED_FIELDS {len(found) - len(magics)} " in code(EXPERT)


def test_the_lock_file_keeps_its_first_form() -> None:
    assert keys_written(function("WriteLock")) == list(fixture("lock_guardian"))


# --- preuve de l'artefact ---------------------------------------------------------------------------------------------


def test_the_source_carries_its_own_mark_and_publishes_it() -> None:
    """La marque est l'empreinte des cinq fichiers de l'Expert. Toute modification de la source la change : ce test
    échoue tant qu'elle n'est pas recalculée (``python -m scripts.guardian_artifact mark``)."""
    assert declared_mark(MQL5) == source_mark(MQL5)
    assert 'Report("GUARDIAN_STARTED",EA_VERSION+" "+SOURCE_MARK);' in function("Start")


def test_the_start_event_stays_in_the_status() -> None:
    """La marque reste lisible dans l'état après vingt événements : le premier, celui du départ, n'est jamais chassé."""
    report = function("Report")
    assert 'int first=g_events[0].code=="GUARDIAN_STARTED" ? 1 : 0;' in report
    assert "for(int i=first+1; i<count; i++)" in report


# --- auto-test joué dans MetaTrader -----------------------------------------------------------------------------------


def lock_cases() -> list[tuple[str, str, str]]:
    source = re.sub(r'"\s*\+\s*"', "", code(SELF_TEST))
    return re.findall(r'Check\(LockCase\("([^"]+)"\)\s*==\s*"([^"]+)",\s*"([^"]+)"\);', source)


def test_the_self_test_lock_cases_agree_with_the_python_rule() -> None:
    cases = lock_cases()
    assert len(cases) == code(SELF_TEST).count("Check(LockCase(") >= 14
    for script, expected, name in cases:
        assert run_script(script) == expected, name
    played = " ".join(expected for _, expected, _ in cases)
    for step in ("KEPT", "TAKEN", "DROPPED", "REWRITE"):
        assert step in played, step


def test_the_self_test_plays_the_hole_that_protocol_2_closes() -> None:
    """Verrou du gardien effacé sans avoir été vu, autre arrêt de même niveau actif puis levé : toujours réécrit."""
    names = [name for _, _, name in lock_cases()]
    for name in (
        "unseen lock, other stop active then lifted",
        "same origin, other instant",
        "same instant, other origin",
    ):
        assert name in names, name
    assert "TestLockRule();" in body(SELF_TEST, "OnStart")
    assert 'Check(OwnLockOrigin(3,5000000)=="GUARDIAN-3-5000000"' in code(SELF_TEST)


# --- documentation ----------------------------------------------------------------------------------------------------


def test_the_readme_describes_protocol_2() -> None:
    readme = (MQL5 / "README.md").read_text(encoding="utf-8")
    for words in ("lock_seen", "can_close", "guardian_magic", "qualified_ea_version", "tests/guardian_lock_support.py"):
        assert words in readme, words
    assert "pas l'identité du verrou" not in readme  # la limite du protocole 1 est levée
    assert "scripts/guardian_artifact.py" in readme
