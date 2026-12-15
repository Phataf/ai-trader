"""Préalables de source P1 et P2 du gardien MQL5 (décision E4 du propriétaire) : lecture du texte, sans compilation.

P1 : part du gardien dans la partition 9 + 9 des requêtes de trading du compte (débits D4).
P2 : un seul gardien par identité effective de compte (login et serveur lus à l'exécution), bail à jeton renouvelé,
perte d'exclusivité détectée avant chaque envoi, jamais disputée.

Ces tests ne prouvent ni que le code compile, ni qu'il se comporte comme prévu dans MetaTrader (étapes 3 à 6 du
protocole de qualification).
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from tests.guardian_lease_support import (
    LEASE_DRAW_ATTEMPTS,
    LEASE_EVENTS,
    LEASE_EXPIRY_SPAN,
    LEASE_NAME_HEX,
    LEASE_NAME_PREFIX,
    LEASE_SECONDS,
    LEASE_TOKEN_LIMIT,
    LeaseAction,
    LeaseState,
    lease_action,
    lease_word,
)
from tests.unit.test_mql5_guardian_source import EXPERT, MQL5, REPO, SELF_TEST, code, function

pytestmark = pytest.mark.unit

LEASE_RULE = MQL5 / "Include" / "TraderIA" / "LeaseRule.mqh"
README = MQL5 / "README.md"

# --- P1 ---------------------------------------------------------------------------------------------------------------
# Part du gardien accordée par E4 (débits D4) : 9 requêtes de trading par minute, 0,15 par seconde, rafale 1.
GUARDIAN_TRADES_PER_MINUTE = 9
GUARDIAN_TRADES_PER_SECOND = Decimal("0.15")
GUARDIAN_TRADES_BURST = 1
# Part du connecteur : `sender_shares.TRADE.connector` de config/compliance.yaml version 2, au commit b8d4d33 (branche
# locale, pas encore sur main). Tant que ce fichier n'est pas sur main, la partition 9 + 9 se vérifie contre cette
# constante ; dès qu'il y est, contre le fichier lui-même.
D4_CONNECTOR_TRADES_PER_MINUTE = 9


def raw(path: Path) -> str:
    """Texte complet, commentaires compris : les valeurs dérivées y sont aussi écrites."""
    return path.read_text(encoding="utf-8")


def body(path: Path, name: str) -> str:
    found = re.search(rf"(?ms)^[\w ]+ {name}\([^{{]*\)\s*\{{(.*?)^  \}}", code(path))
    assert found, name
    return found.group(1)


def test_the_guardian_quota_is_its_share_of_the_9_plus_9_partition() -> None:
    defined = dict(re.findall(r"#define (TRADES_\w+) ([\d.]+)", code(EXPERT)))
    assert int(defined["TRADES_PER_MINUTE"]) == GUARDIAN_TRADES_PER_MINUTE
    assert Decimal(defined["TRADES_PER_SECOND"]) == GUARDIAN_TRADES_PER_SECOND
    assert int(defined["TRADES_BURST"]) == GUARDIAN_TRADES_BURST
    assert GUARDIAN_TRADES_PER_SECOND * 60 == GUARDIAN_TRADES_PER_MINUTE  # le débit ne promet pas plus que la minute
    policy = yaml.safe_load((REPO / "config" / "compliance.yaml").read_text(encoding="utf-8"))["compliance"]
    shares = policy.get("sender_shares")
    if shares is None:
        connector = D4_CONNECTOR_TRADES_PER_MINUTE  # b8d4d33, pas encore sur main
    else:
        assert shares["TRADE"]["guardian"] == GUARDIAN_TRADES_PER_MINUTE
        connector = shares["TRADE"]["connector"]
    assert (GUARDIAN_TRADES_PER_MINUTE, connector) == (9, 9)
    account = policy["per_account"]["TRADE"]
    assert GUARDIAN_TRADES_PER_MINUTE + connector <= account["per_minute"]
    assert Decimal(account["per_second"]) >= 2 * GUARDIAN_TRADES_PER_SECOND


def test_no_derived_value_of_the_old_quota_remains() -> None:
    expert = raw(EXPERT)
    assert "0.33" not in expert and "19 a minute" not in expert
    readme = raw(README)
    for old in ("0,33 par seconde", "19 par minute", "au moins 3 s par requête", "quarantaine de secondes"):
        assert old not in readme, old
    assert "9 par minute" in readme and "0,15 par seconde" in readme


# --- P2 : règle pure --------------------------------------------------------------------------------------------------


def test_the_lease_rule_is_pure() -> None:
    source = code(LEASE_RULE)
    forbidden = r"OrderSend|GlobalVariable\w*|AccountInfo\w*|TerminalInfo\w*|File\w+\(|GetTickCount\w*|Time\w+\(|Print"
    assert re.findall(forbidden, source) == []


def test_the_lease_rule_constants_and_names_are_the_python_ones() -> None:
    defined = dict(re.findall(r"#define (LEASE_\w+) (\d+)", code(LEASE_RULE)))
    assert int(defined["LEASE_SECONDS"]) == LEASE_SECONDS
    assert int(defined["LEASE_TOKEN_LIMIT"]) == LEASE_TOKEN_LIMIT
    assert int(defined["LEASE_EXPIRY_SPAN"]) == LEASE_EXPIRY_SPAN
    assert LEASE_TOKEN_LIMIT * LEASE_EXPIRY_SPAN <= 2**53  # tout mot du bail est exact dans un double
    enums = dict(re.findall(r"enum (\w+)\s*\{([^}]*)\}", code(LEASE_RULE)))
    assert re.findall(r"\w+", enums["LEASE_STATE"]) == [s.value for s in LeaseState]
    assert re.findall(r"\w+", enums["LEASE_ACTION"]) == [a.value for a in LeaseAction]
    assert re.search(r"if\(state==LEASE_LOST\)\s*return LEASE_STAY_LOST;", body(LEASE_RULE, "LeaseAction"))


def _arguments(text: str) -> list[str]:
    parts, depth, current = [], 0, ""
    for character in text:
        if character == "," and depth == 0:
            parts.append(current)
            current = ""
            continue
        depth += (character == "(") - (character == ")")
        current += character
    return [*parts, current]


def _value(argument: str) -> int:
    word = re.fullmatch(r"LeaseWord\((\d+),(\d+)\)", argument)
    if word:
        return lease_word(int(word[1]), int(word[2]))
    return int(argument)


def test_the_self_test_cases_agree_with_the_python_rule() -> None:
    """Le script d'auto-test vérifiera la règle MQL5 dans le terminal ; ses attendus sont ceux de la forme Python."""
    source = code(SELF_TEST)
    cases = []
    for start in re.finditer(r"Check\(LeaseAction\(", source):
        depth, index = 1, start.end()
        while depth:
            depth += (source[index] == "(") - (source[index] == ")")
            index += 1
        state, token, held, found, now = _arguments(source[start.end() : index - 1])
        expected = re.match(r'==(LEASE_\w+),"[^"]+"\);', source[index:])
        assert expected, source[start.start() : index + 40]
        actual = lease_action(LeaseState(state), _value(token), _value(held), _value(found), _value(now))
        assert actual is LeaseAction(expected[1]), source[start.start() : index + 40]
        cases.append(actual)
    assert len(cases) >= 12
    assert set(cases) == set(LeaseAction)
    assert "TestLeaseRule();" in body(SELF_TEST, "OnStart")
    assert set(re.findall(r"#include\s+(\S+)", code(SELF_TEST))) == {
        "<TraderIA/Protocol.mqh>",
        "<TraderIA/LockRule.mqh>",
        "<TraderIA/LeaseRule.mqh>",
    }


# --- P2 : passage du gardien ------------------------------------------------------------------------------------------


def test_the_lease_changes_only_by_compare_and_set() -> None:
    source = code(EXPERT)
    assert "#include <TraderIA/LeaseRule.mqh>" in source
    assert not re.search(
        r"GlobalVariableSet\s*\(|GlobalVariableDel|GlobalVariablesDeleteAll|GlobalVariablesFlush", source
    )
    assert re.findall(r"GlobalVariableTemp\((\w+)\)", source) == ["name"]
    swaps = re.findall(r"GlobalVariableSetOnCondition\((\w+),", source)
    assert sorted(swaps) == ["g_lease_name", "g_lease_name", "name"]
    assert "GlobalVariableSetOnCondition(name,(double)(last+1),(double)last)" in function("DrawLeaseToken")
    defined = dict(re.findall(r"#define (LEASE_\w+) (\S+)", code(EXPERT)))
    assert int(defined["LEASE_DRAW_ATTEMPTS"]) == LEASE_DRAW_ATTEMPTS
    assert int(defined["LEASE_NAME_HEX"]) == LEASE_NAME_HEX
    assert defined["LEASE_NAME_PREFIX"] == f'"{LEASE_NAME_PREFIX}"'


def test_the_claim_follows_the_rule_and_a_lost_lease_is_never_fought_for() -> None:
    claim = function("ClaimLease")
    assert re.match(r"\s*if\(g_lease_state==LEASE_LOST\)\s*return false;", claim)
    order = [
        "DrawLeaseToken()",
        "ReadLeaseWord(g_lease_name,found)",
        "LeaseAction(g_lease_state,g_lease_token,g_lease_word,found,now)",
        "GlobalVariableSetOnCondition(g_lease_name,(double)word,(double)found)",
        "g_lease_state=LEASE_OWNER;",
    ]
    assert [claim.index(step) for step in order] == sorted(claim.index(step) for step in order)
    assert "long now=(long)(GetTickCount64()/1000);" in claim
    assert "long word=LeaseWord(g_lease_token,now+LEASE_SECONDS);" in claim
    assert re.search(
        r"if\(action==LEASE_LOSE \|\| action==LEASE_STAY_LOST\)\s*\{\s*LoseLease\(\);\s*return false;", claim
    )
    assert re.search(r"if\(action==LEASE_RENEW\)\s*LoseLease\(\);", claim)
    source = code(EXPERT)
    assert re.findall(r"g_lease_state=(\w+);", source).count("LEASE_LOST") == 1
    assert "g_lease_state=LEASE_LOST;" in function("LoseLease")
    assert "Alert(" in function("LoseLease") and "Alert(" in function("RefuseLease")
    codes = set(re.findall(r'Report\("([A-Z_]+)"', claim + function("LoseLease") + function("RefuseLease")))
    assert codes == set(LEASE_EVENTS)


def test_every_pass_send_and_write_needs_the_lease() -> None:
    send = function("SendOnce")
    assert send.index("ClaimLease()") < send.index("TakeTradeToken()") < send.index("OrderSend(")
    assert re.match(r"\s*if\(!ClaimLease\(\)\)\s*return false;", function("WriteLock"))
    assert re.match(r"\s*if\(!ClaimLease\(\)\)\s*return;", function("WriteStatus"))
    timer = function("OnTimer")
    claimed = re.search(r"if\(!ClaimLease\(\)\)\s*return;", timer)
    assert claimed and timer.index("Start(login);") < claimed.start()
    for action in ("ReadConfig", "ReadBeat", "FollowLock", "CheckOwnReasons", "Protect", "WriteStatus"):
        assert timer.index(f"{action}(") > claimed.end(), action
    assert len(re.findall(r"!ClaimLease\(\)", code(EXPERT))) == 4  # passage, envoi, verrou, état


def test_the_lease_belongs_to_the_effective_account_identity() -> None:
    check = function("CheckAccount")
    assert "g_read_key=AccountKey(number,server);" in check
    assert check.index("login=number;") < check.index("g_read_key=AccountKey(number,server);")
    assert re.search(r'if\(g_read_key==""\)\s*return ACCOUNT_IS_UNKNOWN;', check)
    assert re.search(r"if\(g_login!=0 && g_read_key!=g_account_key\)\s*return ACCOUNT_IS_REFUSED;", check)
    assert check.index("g_read_key!=g_account_key") < check.index("return ACCOUNT_IS_ACCEPTED;")
    key = function("AccountKey")
    assert "Sha256Hex(data)" in key and "server" in key and "IntegerToString(login)" in key
    start = function("Start")
    assert "g_account_key=g_read_key;" in start
    assert "g_lease_name=LEASE_NAME_PREFIX+StringSubstr(g_account_key,0,LEASE_NAME_HEX);" in start
    refused = re.search(r"==ACCOUNT_IS_REFUSED\)\s*\{([^}]*)\}", function("OnTimer"))
    assert refused and re.search(r"if\(g_login!=0\)\s*LoseLease\(\);", refused.group(1))
    assert refused.group(1).index("LoseLease();") < refused.group(1).index("ExpertRemove();")


def test_no_identity_is_shown() -> None:
    """Aucun argument affiché n'est tiré de l'identité ni du bail. Les textes fixes sont écartés : un code d'événement
    comme ``LEASE_TOKEN_UNAVAILABLE`` ne montre rien ; ils sont des constantes, donc sans identifiant."""
    calls = re.findall(r"(?:Print|Report|Alert)\((.*)\);", code(EXPERT))
    assert any("LEASE_" in call for call in calls)
    for call in calls:
        expressions = re.sub(r'"(?:[^"\\]|\\.)*"', '""', call).lower()
        for word in ("login", "prefix", "key", "server", "lease_name", "token", "word", "account", "number"):
            assert word not in expressions, call


def test_a_new_init_keeps_the_lease_and_only_a_real_end_releases_it() -> None:
    init = function("OnInit")
    for kept in ("g_lease", "g_account_key", "g_read_key"):
        assert kept not in init, kept
    end = function("OnDeinit")
    same = re.search(r"if\(reason==REASON_CHARTCHANGE \|\| reason==REASON_PARAMETERS\)\s*return;", end)
    assert same
    release = re.search(
        r"if\(g_lease_state==LEASE_OWNER\)\s*GlobalVariableSetOnCondition\(g_lease_name,0\.0,\(double\)g_lease_word\);",
        end,
    )
    assert release and release.start() > same.end()


def test_the_readme_documents_the_exclusivity() -> None:
    readme = raw(README)
    for words in ("identité de compte", "LeaseRule.mqh", "H-GUARD-07", "tests/guardian_lease_support.py"):
        assert words in readme, words
    assert "One per terminal" not in raw(EXPERT)
    assert "H-GUARD-07" in (REPO / "docs" / "runbook" / "xm-facts.md").read_text(encoding="utf-8")


# --- Renforcement demandé par la coordination (V21-r1) : aucun affichage dans la règle du bail, aucun appel sur
# plusieurs lignes qui échappe au contrôle, noms interdits étendus. Les tests ci-dessus restent tels quels.

DISPLAYS = ("Print", "PrintFormat", "Report", "Alert", "Comment")
FORBIDDEN_IN_DISPLAY = (
    "login",
    "prefix",
    "key",
    "server",
    "lease_name",
    "token",
    "word",
    "account",
    "number",
    "ident",
    "hash",
    "sha",
)


def displayed_calls(text: str) -> list[str]:
    """Arguments de chaque appel d'affichage, parenthèses équilibrées, sur autant de lignes qu'il en faut. Les
    parenthèses des textes entre guillemets ne comptent pas."""
    calls = []
    for found in re.finditer(rf"\b(?:{'|'.join(DISPLAYS)})\s*\(", text):
        depth, position, quoted = 1, found.end(), False
        while depth:
            assert position < len(text), f"appel non fermé : {found.group(0)}"
            char = text[position]
            if quoted:
                if char == "\\":
                    position += 1
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            position += 1
        calls.append(text[found.end() : position - 1])
    return calls


def test_the_call_finder_sees_calls_written_on_several_lines() -> None:
    sample = 'void F()\n  {\n   Alert("a (b)",\n         g_login,\n         Fn(x));\n   Print("y");\n  }\n'
    assert displayed_calls(sample) == ['"a (b)",\n         g_login,\n         Fn(x)', '"y"']


def test_the_lease_rule_displays_nothing() -> None:
    assert displayed_calls(code(LEASE_RULE)) == []


@pytest.mark.parametrize("path", [EXPERT, LEASE_RULE], ids=["expert", "lease_rule"])
def test_no_displayed_argument_comes_from_the_identity_even_across_lines(path: Path) -> None:
    calls = displayed_calls(code(path))
    single_line = re.findall(r"(?:Print|Report|Alert)\((.*)\);", code(path))
    assert len(calls) >= len(single_line)
    for call in calls:
        expressions = re.sub(r'"(?:[^"\\]|\\.)*"', '""', call).lower()
        for word in FORBIDDEN_IN_DISPLAY:
            assert word not in expressions, (path.name, word, call)
