"""Garde du code source du gardien MQL5 (jalon 1.8, ADR 0027) : lecture du texte, sans compilation ni terminal.

Ces tests refusent ce que le gardien n'a pas le droit de contenir et vérifient que ses noms de champs suivent les
contrats. Ils ne prouvent ni que le code compile, ni qu'il se comporte comme prévu (testeur de stratégies, AC1-25).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from traderia.core.contracts import GuardianConfig, GuardianStatus, Heartbeat, LockFile
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.contracts.guardian import GuardianEvent, GuardianRules

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MQL5 = REPO / "mql5"
EXPERT = MQL5 / "Experts" / "TraderIA" / "Guardian.mq5"
PROTOCOL = MQL5 / "Include" / "TraderIA" / "Protocol.mqh"
LOCK_RULE = MQL5 / "Include" / "TraderIA" / "LockRule.mqh"
SELF_TEST = MQL5 / "Scripts" / "TraderIA" / "GuardianSelfTest.mq5"
SOURCES = (EXPERT, PROTOCOL, LOCK_RULE, SELF_TEST)


def code(path: Path) -> str:
    """Source sans commentaires."""
    text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="ascii"), flags=re.S)
    return re.sub(r"(?m)//.*$", "", text)


def function(name: str) -> str:
    """Corps d'une fonction de l'Expert Advisor (accolade fermante en retrait de deux espaces)."""
    found = re.search(rf"(?ms)^[\w ]+ {name}\([^{{]*\)\s*\{{(.*?)^  \}}", code(EXPERT))
    assert found, name
    return found.group(1)


def test_every_source_is_known() -> None:
    assert {p for p in MQL5.rglob("*") if p.is_file() and p.suffix != ".md"} == set(SOURCES)


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_no_network_no_dll_no_other_program(path: Path) -> None:
    forbidden = (
        r"#import|#resource|WebRequest|Socket\w+|SendMail|SendFTP|SendNotification|Database\w+|\.ex5|\.dll|CTrade"
    )
    assert re.findall(forbidden, code(path)) == []
    assert set(re.findall(r"#include\s+(\S+)", code(path))) <= {"<TraderIA/Protocol.mqh>", "<TraderIA/LockRule.mqh>"}


def test_only_the_expert_can_send_and_only_from_one_place() -> None:
    sending = re.compile(r"\bOrderSend\w*\s*\(|\bMqlTradeRequest\b")
    for path in (PROTOCOL, LOCK_RULE, SELF_TEST):
        assert not sending.search(code(path)), path.name
    assert len(re.findall(r"\bOrderSend\w*\s*\(", code(EXPERT))) == 1
    assert "OrderSend(request,result)" in function("SendOnce")
    assert "TakeTradeToken()" in function("SendOnce")


def test_requests_only_close_a_position_or_delete_an_order() -> None:
    source = code(EXPERT)
    assert re.findall(r"TRADE_ACTION_\w+", source) == ["TRADE_ACTION_DEAL", "TRADE_ACTION_REMOVE"]
    assert re.findall(r"ORDER_TYPE_(?!FILLING)\w+", source) == ["ORDER_TYPE_SELL", "ORDER_TYPE_BUY"]
    assert not re.search(r"request\.(sl|tp|stoplimit|position_by)\b", source)  # ne déplace jamais un stop
    closing = function("CloseSelectedPosition")
    assert "request.position=ticket;" in closing  # sans ce champ, la requête ouvrirait une position
    assert "request.volume=volume;" in closing
    assert re.search(r"if\(bought\)\s*\{\s*request\.type=ORDER_TYPE_SELL;", closing)
    assert re.search(r"else\s*\{\s*request\.type=ORDER_TYPE_BUY;", closing)
    assert "request.magic=(ulong)GuardianMagic;" in closing
    assert "request.order=ticket;" in function("DeletePendingOrders")


def test_the_guardian_refuses_anything_but_a_demo_account() -> None:
    assert re.search(r"mode!=ACCOUNT_TRADE_MODE_DEMO\)\s*return ACCOUNT_IS_REFUSED;", function("CheckAccount"))
    assert "ACCOUNT_TRADE_MODE_REAL" not in code(EXPERT)
    refused = r"==ACCOUNT_IS_REFUSED\)\s*\{[^}]*"
    assert re.search(refused + r"return INIT_FAILED;", function("OnInit"))
    assert re.search(refused + r"ExpertRemove\(\);\s*return;", function("OnTimer"))


def test_a_failed_account_read_is_unknown_never_demo() -> None:
    # DEMO vaut 0, comme une lecture échouée : seule la forme à deux arguments dit si la valeur a été lue
    assert not re.search(r"AccountInfoInteger\(ACCOUNT_(?:LOGIN|TRADE_MODE)\)", code(EXPERT))
    check = function("CheckAccount")
    assert "long mode=-1;" in check
    for name, value in (("LOGIN", "login"), ("TRADE_MODE", "mode")):
        assert re.search(rf"!AccountInfoInteger\(ACCOUNT_{name},{value}\)[^;]*return ACCOUNT_IS_UNKNOWN;", check)


def test_an_unknown_account_is_waited_for_without_acting() -> None:
    assert "ACCOUNT_IS_UNKNOWN" not in function("OnInit")  # INIT_FAILED retirerait le gardien du graphique
    timer = function("OnTimer")
    waiting = re.search(r"if\(account==ACCOUNT_IS_UNKNOWN\)\s*\{(.*?)\n     \}", timer, flags=re.S)
    assert waiting and waiting.group(1).rstrip().endswith("return;")
    for action in ("ReadConfig", "FollowLock", "Protect", "WriteStatus"):
        assert action not in waiting.group(1)
        assert timer.index(f"{action}(") > waiting.end()


def test_a_new_init_reads_the_rules_again_and_keeps_the_lock() -> None:
    # MetaTrader garde les variables globales quand le symbole ou l'unité de temps du graphique change
    init = function("OnInit")
    for line in ("DefaultRules(g_rules);", "g_configured=false;", 'g_config_sha="";', 'g_rejected_sha="";'):
        assert line in init
    assert "ArrayResize(g_magics,0);" in init
    for kept in ("g_lock", "g_beat", "g_tokens", "g_sent", "g_login"):
        assert kept not in init, kept
    assert re.search(r"g_login!=0 && login!=g_login\)\s*return ACCOUNT_IS_REFUSED;", function("CheckAccount"))
    assert re.search(r"if\(g_login==0\)\s*Start\(login\);", function("OnTimer"))


def test_the_request_quota_is_the_share_of_one_terminal_and_account() -> None:
    policy = yaml.safe_load((REPO / "config" / "compliance.yaml").read_text(encoding="utf-8"))["compliance"]
    defined = dict(re.findall(r"#define (TRADES_\w+) ([\d.]+)", code(EXPERT)))
    for level in ("per_terminal", "per_account"):
        trade = policy[level]["TRADE"]
        assert float(defined["TRADES_PER_SECOND"]) <= float(trade["per_second"])
        assert int(defined["TRADES_BURST"]) <= trade["burst"]
        assert int(defined["TRADES_PER_MINUTE"]) <= trade["per_minute"]
    assert policy["buckets_start_empty_after_restart"] is True
    assert re.search(r"double\s+g_tokens=0\.0;", code(EXPERT))


def test_the_account_number_is_never_printed_nor_reported() -> None:
    for call in re.findall(r"(?:Print|Report)\((.*)\);", code(EXPERT)):
        assert "login" not in call.lower() and "prefix" not in call.lower(), call


def test_the_guardian_never_deletes_nor_lowers_a_lock() -> None:
    assert "FileDelete" not in code(EXPERT)
    assert re.findall(r"FileDelete\((\w+),", code(PROTOCOL)) == ["temporary"]
    own = function("SetOwnLock")
    assert "lock.level=LEVEL_CLOSE;" in own and "LEVEL_PAUSE" not in own


def keys_written(body: str) -> list[str]:
    return re.findall(r'\\"(\w+)\\":', body)


def test_written_fields_match_the_contracts() -> None:
    assert keys_written(function("WriteLock")) == list(LockFile.model_fields)
    status = keys_written(function("WriteStatus"))
    events = list(GuardianEvent.model_fields)
    assert [key for key in status if key not in events] == list(GuardianStatus.model_fields)
    assert [key for key in status if key in events] == events


def test_read_fields_match_the_contracts() -> None:
    read = r'json\.(?:Text|Integer|Decimal)\("([\w.]+)"'
    common = {"protocol", "login"}
    assert set(re.findall(read, function("SameAccount"))) == common
    assert common | set(re.findall(read, function("ParseBeat"))) == set(Heartbeat.model_fields)
    assert common | set(re.findall(read, function("ParseLock"))) == set(LockFile.model_fields)
    config = common | set(re.findall(read, function("ParseConfig")))
    rules = {f"rules.{name}" for name in GuardianRules.model_fields}
    assert config | {"managed_magics.", "rules"} == set(GuardianConfig.model_fields) - {"managed_magics"} | rules | {
        "managed_magics."
    }
    fixed = len(GuardianConfig.model_fields) - 2 + len(GuardianRules.model_fields)
    assert f"#define CONFIG_FIXED_FIELDS {fixed} " in code(EXPERT)


def test_levels_and_event_codes_are_valid() -> None:
    for level in KillSwitchLevel:
        assert f'"{level.value}"' in code(PROTOCOL)
    codes = set(re.findall(r'(?:Report|SetOwnLock)\("([^"]+)"', code(EXPERT)))
    codes |= set(re.findall(r'"([A-Z]+(?:_[A-Z]+)+)"', function("Protect") + function("DeletePendingOrders")))
    assert len(codes) > 15
    for value in codes:
        GuardianEvent(at_server="2026.12.13 00:00:00", code=value)
