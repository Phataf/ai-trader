"""Garde du code source du gardien MQL5 (jalon 1.8, ADR 0027) : lecture du texte, sans compilation ni terminal.

Ces tests refusent ce que le gardien n'a pas le droit de contenir et vérifient que ses noms de champs suivent les
contrats. Ils ne prouvent ni que le code compile (seul MetaEditor le dit), ni qu'il se comporte comme prévu (testeur de
stratégies, AC1-25).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from traderia.core.contracts import GuardianConfig, GuardianStatus, Heartbeat, LockFile
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.contracts.guardian import GuardianEvent, GuardianRules, LockSeen

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MQL5 = REPO / "mql5"
EXPERT = MQL5 / "Experts" / "TraderIA" / "Guardian.mq5"
PROTOCOL = MQL5 / "Include" / "TraderIA" / "Protocol.mqh"
LOCK_RULE = MQL5 / "Include" / "TraderIA" / "LockRule.mqh"
LEASE_RULE = MQL5 / "Include" / "TraderIA" / "LeaseRule.mqh"  # exclusivité par identité de compte (E4, P2)
QUOTA_RULE = MQL5 / "Include" / "TraderIA" / "QuotaRule.mqh"  # quota de la variante S (T4)
SELF_TEST = MQL5 / "Scripts" / "TraderIA" / "GuardianSelfTest.mq5"
SOURCES = (EXPERT, PROTOCOL, LOCK_RULE, LEASE_RULE, QUOTA_RULE, SELF_TEST)
INCLUDES = {
    "<TraderIA/Protocol.mqh>",
    "<TraderIA/LockRule.mqh>",
    "<TraderIA/LeaseRule.mqh>",
    "<TraderIA/QuotaRule.mqh>",
}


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
    assert set(re.findall(r"#include\s+(\S+)", code(path))) <= INCLUDES


def test_only_the_expert_can_send_and_only_from_one_place() -> None:
    sending = re.compile(r"\bOrderSend\w*\s*\(|\bMqlTradeRequest\b")
    for path in (PROTOCOL, LOCK_RULE, LEASE_RULE, QUOTA_RULE, SELF_TEST):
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


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_the_terminal_and_account_reads_have_one_argument(path: Path) -> None:
    """Ces familles n'ont pas de forme à deux arguments (compilation du 2026-12-13, erreur 199)."""
    assert not re.search(r"\b(?:AccountInfo|TerminalInfo|MQLInfo)(?:Integer|Double|String)\([^()]*,", code(path))


def test_a_failed_account_read_is_unknown_never_demo() -> None:
    """DEMO vaut 0, comme une lecture échouée. Rien ne garantit qu'un échec pose une erreur : le mode n'est cru que
    si le compte est chargé au même moment, login identique avant et après, serveur nommé."""
    assert re.search(
        r"ResetLastError\(\);\s*value=AccountInfoInteger\(property\);\s*return GetLastError\(\)==0;",
        function("ReadAccount"),
    )
    assert not re.search(r"AccountInfoInteger\(ACCOUNT_(?:LOGIN|TRADE_MODE)\)", code(EXPERT))
    check = function("CheckAccount")
    expected = (
        r"login=0;\s*long number=0;\s*long mode=-1;\s*long again=0;"
        r"\s*if\(!ReadAccount\(ACCOUNT_LOGIN,number\) \|\| number<=0\)\s*return ACCOUNT_IS_UNKNOWN;"
        r"\s*bool read=ReadAccount\(ACCOUNT_TRADE_MODE,mode\);"
        r"\s*if\(!ReadAccount\(ACCOUNT_LOGIN,again\) \|\| again!=number \|\| !read\)\s*return ACCOUNT_IS_UNKNOWN;"
        r"\s*ResetLastError\(\);\s*string server=AccountInfoString\(ACCOUNT_SERVER\);"
        r'\s*if\(GetLastError\(\)!=0 \|\| server==""\)\s*return ACCOUNT_IS_UNKNOWN;\s*login=number;'
    )
    trusted = re.match(r"\s*" + expected, check)
    assert trusted
    rest = check[trusted.end() :]
    order = ["login!=g_login", "TERMINAL_CONNECTED", "mode!=ACCOUNT_TRADE_MODE_DEMO", "return ACCOUNT_IS_ACCEPTED;"]
    assert [rest.index(step) for step in order] == sorted(rest.index(step) for step in order)
    assert check.count("ACCOUNT_IS_ACCEPTED") == 1


def test_a_failed_position_read_never_closes_nor_reverses() -> None:
    """Zéro voudrait dire « achat », « sans stop » ou « volume nul »."""
    source = code(EXPERT)
    assert not re.search(r"PositionGet\w+\(POSITION_(?:TYPE|VOLUME|SL)\)", source)
    closing = function("CloseSelectedPosition")
    guard = (
        r"if\(!PositionGetInteger\(POSITION_TYPE,type\) \|\| !PositionGetDouble\(POSITION_VOLUME,volume\)"
        r" \|\| volume<=0\.0\)\s*return;"
    )
    found = re.search(guard, closing)
    assert found and found.end() < closing.index("SendOnce(")
    assert re.search(r"if\(type!=POSITION_TYPE_BUY && type!=POSITION_TYPE_SELL\)\s*return;", closing)
    watch = function("WatchStops")
    unread = re.search(r"if\(!PositionGetDouble\(POSITION_SL,stop\)\)\s*\{([^}]*)\}", watch)
    assert unread and "without_stop++;" in unread.group(1) and "continue;" in unread.group(1)
    assert ".unprotected=false;" in unread.group(1)
    assert unread.end() < watch.index(".unprotected=true;")


def test_the_version_is_declared_once() -> None:
    """``#property version`` n'admet que la forme du Market, à partir de 1.0 (avertissement 68) : elle laisserait croire
    à une version publiée. Seule ``EA_VERSION`` fait foi, écrite dans l'état du gardien."""
    for path in SOURCES:
        assert "#property version" not in code(path), path.name
    assert re.search(r'#define EA_VERSION "\d+\.\d+\.\d+"', code(EXPERT))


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
    beat = function("ParseBeat")
    seen = {f"lock_seen.{name}" for name in LockSeen.model_fields}
    assert common | set(re.findall(read, beat)) == set(Heartbeat.model_fields) - {"lock_seen"} | seen
    assert 'beat.has_seen=!json.IsNull("lock_seen");' in beat
    without_lock = len(Heartbeat.model_fields)
    assert f"json.Count()!=(beat.has_seen ? {without_lock - 1 + len(seen)} : {without_lock})" in beat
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
