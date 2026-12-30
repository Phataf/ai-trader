"""Source du gardien : la règle du silence y est câblée comme dans son modèle Python. Lecture du texte, sans
compilation : ni le code compilé, ni le terminal ne sont prouvés ici (H-GUARD-08, H-GUARD-09)."""

from __future__ import annotations

import re
from typing import get_args

import pytest

from tests.guardian_silence_support import ABLE_STATES, SILENCE_STEP_MAX_MS, able_state, run_silence, schedule_closed
from tests.unit.test_mql5_guardian_source import EXPERT, LOCK_RULE, MQL5, REPO, SELF_TEST, code, function
from traderia.core.contracts.guardian import Heartbeat

pytestmark = pytest.mark.unit

STATES = get_args(Heartbeat.model_fields["connector_state"].annotation)


def packed(text: str) -> str:
    return "".join(text.split())


def body(name: str) -> str:
    found = re.search(rf"(?ms)^[\w ]+ {name}\([^{{]*\)\s*\{{(.*?)^  \}}", code(LOCK_RULE))
    assert found, name
    return packed(found.group(1))


def self_test() -> str:
    return re.sub(r'"\s*\+\s*"', "", code(SELF_TEST))


# --- la règle pure ----------------------------------------------------------------------------------------------------


def test_the_silence_rule_is_the_python_one() -> None:
    assert re.search(rf"#define SILENCE_STEP_MAX_MS {SILENCE_STEP_MAX_MS}\s", code(LOCK_RULE))
    assert body("SilencePass") == (
        "longstep=now_ms-silence.last_ms;silence.last_ms=now_ms;"
        "if(life){silence.counted_ms=0;return;}"
        "if(closed||step<=0)return;"
        "silence.counted_ms+=step>SILENCE_STEP_MAX_MS?SILENCE_STEP_MAX_MS:step;"
    )
    assert body("SilenceActs") == "returnto_close>0&&silence.counted_ms>=stale_seconds*1000;"
    assert body("SilenceStart") == "silence.last_ms=now_ms;silence.counted_ms=0;"


def test_only_a_program_able_to_act_is_a_sign_of_life() -> None:
    assert set(re.findall(r'state=="(\w+)"', body("AbleState"))) == ABLE_STATES
    assert body("AbleState").count("||") == 1 and "!" not in body("AbleState")
    parse = function("ParseBeat")
    state = parse.index('json.Text("connector_state",word)')
    assert state < parse.index("beat.able=AbleState(word);") < parse.index('json.Text("kill_level",word)')
    assert body("SignOfLife") == ("returnbeat.able&&(!last.valid||beat.seq!=last.seq||beat.written!=last.written);")


# --- le câblage dans l'Expert -----------------------------------------------------------------------------------------


def test_the_lock_on_silence_never_reads_the_written_age() -> None:
    """L'âge écrit ne sert plus qu'à l'alerte et à l'état : lui seul fermait tout après une veille ou au démarrage."""
    own = packed(function("CheckOwnReasons"))
    assert (
        "if(g_rules.close_on_stale&&SilenceActs(g_silence,g_rules.stale_seconds,PositionsTotal()+OrdersTotal()))"
        'SetOwnLock("LOCK_SET_STALE",'
    ) in own
    assert own.count("stale)") == 1 and 'if(stale)Report("HEARTBEAT_STALE");' in own
    assert own.index("if(!g_configured)return;") < own.index("SilenceActs(")
    assert code(EXPERT).count('"LOCK_SET_STALE"') == 1


def test_the_count_goes_on_at_each_pass_and_starts_only_with_the_guardian() -> None:
    timer = function("OnTimer")
    order = ["ClaimLease()", "ReadBeat(", "WatchSilence();", "CheckOwnReasons(", "Protect("]
    assert [timer.index(step) for step in order] == sorted(timer.index(step) for step in order)
    assert timer.count("WatchSilence();") == 1
    assert packed(function("WatchSilence")) == "SilencePass(g_silence,NowMs(),g_beat_alive,EverythingClosed());"
    assert "SilenceStart(g_silence,g_beat_tick);" in function("Start")
    assert code(EXPERT).count("SilenceStart(") == code(EXPERT).count("SilencePass(") == 1
    for kept in ("g_silence", "g_last_read", "g_beat_alive", "g_prices"):
        assert kept not in function("OnInit"), kept  # un changement de graphique ne remet pas le compte à zéro


def test_a_sign_of_life_does_not_depend_on_the_wall_clock() -> None:
    """Un battement nouveau, même daté du futur, prouve que le programme écrit. Il ne confirme toujours aucun verrou."""
    read = function("ReadBeat")
    steps = [
        "g_beat_alive=false;",
        "!ParseBeat(",
        "g_beat_alive=SignOfLife(g_last_read,current);",
        "g_last_read=current;",
        "g_last_read.valid=true;",
        "FUTURE_SKEW_SECONDS",
        "current.valid=true;",
    ]
    assert [read.index(step) for step in steps] == sorted(read.index(step) for step in steps)
    assert code(EXPERT).count("g_beat_alive=") == 3  # déclaration, puis les deux lignes ci-dessus
    assert "g_last_read.valid=false;" in function("Start")


def test_the_count_waits_only_when_everything_to_close_is_surely_closed() -> None:
    everything = packed(function("EverythingClosed"))
    for total, ticket, symbol in (
        ("PositionsTotal", "PositionGetTicket", "PositionGetString(POSITION_SYMBOL)"),
        ("OrdersTotal", "OrderGetTicket", "OrderGetString(ORDER_SYMBOL)"),
    ):
        assert f"if({ticket}(i)==0||!MarketClosed({symbol}))closed=false;" in everything, total
        assert f"for(inti={total}()-1;i>=0;i--)" in everything
    assert everything.startswith("boolclosed=PositionsTotal()+OrdersTotal()>0;")
    assert everything.endswith("returnclosed;") and "closed=true" not in everything
    market = packed(function("MarketClosed"))
    assert market.startswith("boolfresh=NewPrice(symbol);")  # lu à chaque passage, même hors séance
    assert "if(fresh||server<=0||!TimeToStruct(server,parts))returnfalse;" in market
    assert "datetimeserver=TimeTradeServer();" in market
    assert market.endswith("returnScheduleClosed(parts.hour*3600+parts.min*60+parts.sec,opened,ended,week);")
    assert "if(day!=parts.day_of_week)continue;" in market
    price = packed(function("NewPrice"))
    assert "if(!SymbolInfoTick(symbol,tick))returntrue;" in price  # prix illisible : au moindre doute, il compte
    assert "boolfresh=tick.time_msc!=g_prices[i].time_msc;" in price


# --- l'auto-test joué dans MetaTrader ---------------------------------------------------------------------------------


def test_the_self_test_silence_cases_agree_with_the_python_rule() -> None:
    cases = re.findall(r'Check\(SilenceCase\((\d+),"([^"]+)"\)=="([^"]+)",\s*"([^"]+)"\);', self_test())
    assert len(cases) == code(SELF_TEST).count("Check(SilenceCase(") >= 14
    for stale, script, expected, name in cases:
        assert run_silence(int(stale), script) == expected, name
    outcomes = {word for _, _, expected, _ in cases for word in expected.split(":")[0].split(",")}
    assert outcomes == {"WAIT", "ACT"}
    assert re.search(r"TestSilenceRule\(\);", code(SELF_TEST).split("void OnStart()")[1])


def test_the_self_test_schedule_cases_agree_with_the_python_rule() -> None:
    cases = re.findall(r'Check\((!?)ScheduleCase\((\d+),"([\d,]*)","([\d,]*)",(\d+)\),"([^"]+)"\);', self_test())
    assert len(cases) == len(re.findall(r"Check\(!?ScheduleCase\(", code(SELF_TEST))) >= 10
    for negated, second, opened, ended, week, name in cases:
        starts = [int(value) for value in opened.split(",") if value]
        ends = [int(value) for value in ended.split(",") if value]
        assert schedule_closed(int(second), starts, ends, int(week)) is (negated == ""), name


def test_the_self_test_plays_every_state() -> None:
    cases = set(re.findall(r'!?AbleState\("\w*"\)', self_test()))
    assert len(STATES) == 5
    for state in STATES:
        expected = ("" if able_state(state) else "!") + f'AbleState("{state}")'
        assert expected in cases, state


# --- documentation ----------------------------------------------------------------------------------------------------


def test_the_documents_describe_the_rule_and_name_its_hypotheses() -> None:
    readme = (MQL5 / "README.md").read_text(encoding="utf-8")
    facts = (REPO / "docs" / "runbook" / "xm-facts.md").read_text(encoding="utf-8")
    assert "tests/guardian_silence_support.py" in readme
    for hypothesis in ("H-GUARD-08", "H-GUARD-09"):
        assert hypothesis in readme and f"| {hypothesis} |" in facts, hypothesis
