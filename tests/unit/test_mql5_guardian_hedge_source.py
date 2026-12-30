"""Source du gardien : le refus d'agir hors du mode de couverture y est câblé comme dans son modèle Python. Lecture du
texte, sans compilation : ni le code compilé, ni le terminal ne sont prouvés ici (H-GUARD-10)."""

from __future__ import annotations

import re

import pytest

from tests.guardian_hedge_support import BACK, EVENT_REPEAT_MS, NOT_HEDGING, UNREADABLE
from tests.unit.test_mql5_guardian_source import EXPERT, MQL5, REPO, SOURCES, code, function

pytestmark = pytest.mark.unit


def packed(text: str) -> str:
    return "".join(text.split())


def test_the_mode_is_believed_only_when_it_is_read_as_hedging() -> None:
    """Une lecture échouée rend zéro, soit « compensation », parfois sans erreur. Elle se dit donc illisible, sauf entre
    deux lectures du login du gardien."""
    assert packed(function("ReadHedging")) == (
        "longnumber=0;longmode=-1;longagain=0;"
        "boolread=ReadAccount(ACCOUNT_LOGIN,number)&&ReadAccount(ACCOUNT_MARGIN_MODE,mode);"
        "if(!ReadAccount(ACCOUNT_LOGIN,again)||!read||number!=g_login||again!=g_login)returnHEDGING_UNREAD;"
        "returnmode==ACCOUNT_MARGIN_MODE_RETAIL_HEDGING?HEDGING_ON:HEDGING_OFF;"
    )
    assert re.findall(r"ACCOUNT_MARGIN_MODE\w*", code(EXPERT)) == [
        "ACCOUNT_MARGIN_MODE",
        "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING",
    ]


def test_the_mode_is_read_again_just_before_the_only_request() -> None:
    send = packed(function("SendOnce"))
    assert "if(now<state.next_try||!ClaimLease()||ReadHedging()!=HEDGING_ON||!TakeTradeToken())return;" in send
    assert send.index("ReadHedging()") < send.index("QuotaJournalWrite(true)") < send.index("OrderSend(")
    assert "g_hedging" not in send  # la lecture du passage ne suffit pas


def test_the_mode_is_read_at_each_pass_before_any_decision_to_close() -> None:
    assert packed(function("WatchTrading")).startswith("WatchHedging();")
    assert packed(function("WatchHedging")) == (
        "HEDGING_READlast=g_hedging;g_hedging=ReadHedging();boolchanged=g_hedging!=last;"
        f'if(g_hedging==HEDGING_ON){{if(changed)Report("{BACK}");return;}}'
        f'Report(g_hedging==HEDGING_OFF?"{NOT_HEDGING}":"{UNREADABLE}");'
        "if(changed)Alert(g_hedging==HEDGING_OFF?"
        '"TraderIAguardian:accountnotinhedgingmode,thisguardianclosesnothing":'
        '"TraderIAguardian:accountmodeunreadable,thisguardianclosesnothinguntilitisread");'
    )
    source = code(EXPERT)
    # déclaration, puis cette seule écriture
    assert re.findall(r"\bg_hedging=([\w()]+);", source) == ["HEDGING_NOT_ASKED", "ReadHedging()"]
    assert len(re.findall(r"\bWatchHedging\(\)", source)) == 2  # définition et appel
    assert f"#define EVENT_REPEAT_MS {EVENT_REPEAT_MS}\n" in source


def test_off_hedging_no_status_is_written() -> None:
    status = packed(function("WriteStatus"))
    assert status.startswith("if(!ClaimLease())return;if(g_hedging!=HEDGING_ON)return;")


def test_nothing_is_final_and_the_account_check_does_not_change() -> None:
    """Une lecture fausse coûte un passage. Un gardien qui se retirerait ne reviendrait pas seul."""
    source = code(EXPERT)
    assert len(re.findall(r"\bReadHedging\(\)", source)) == 3  # définition, passage et demande
    assert source.count("ExpertRemove(") == 1
    for name in ("CheckAccount", "Start", "OnInit", "OnDeinit", "OnTimer"):
        assert "hedging" not in function(name).lower(), name


def test_only_the_expert_reads_the_mode() -> None:
    for path in SOURCES:
        if path != EXPERT:
            assert "MARGIN_MODE" not in code(path), path.name


def test_the_documents_describe_the_rule_and_name_its_hypothesis() -> None:
    readme = (MQL5 / "README.md").read_text(encoding="utf-8")
    facts = (REPO / "docs" / "runbook" / "xm-facts.md").read_text(encoding="utf-8")
    for words in (NOT_HEDGING, UNREADABLE, "tests/guardian_hedge_support.py", "H-GUARD-10"):
        assert words in readme, words
    assert "| H-GUARD-10 |" in facts
