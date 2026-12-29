"""``BrokerAnswers.verifying`` : un quota occupé pendant la vérification du compte est dit tel, et lui seul."""

from __future__ import annotations

import pytest

from tests.dispatch_support import closing
from traderia.control_service.exit_alerts import WaitCause
from traderia.core.ports import BrokerError
from traderia.mt5.dispatch import Call, Command
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.xm_sending import BrokerAnswers

pytestmark = pytest.mark.unit


def never(command: Command) -> Call:
    pytest.fail(f"préparée : {command.command_id}")


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        pytest.param(QuotaBusyError("liaison"), WaitCause.QUOTA_BUSY, id="quota"),
        pytest.param(BrokerError("compte illisible"), WaitCause.OTHER, id="lecture"),
    ],
)
def test_only_a_busy_quota_names_itself_and_every_error_goes_on(error: Exception, cause: WaitCause) -> None:
    answers, command = BrokerAnswers(never), closing()

    def verify(_command: Command) -> tuple[str, ...]:
        raise error

    with pytest.raises(type(error)):
        answers.verifying(verify)(command)
    assert answers.held_here(command.command_id) is cause


def test_what_the_verification_found_is_given_as_it_is() -> None:
    answers, command = BrokerAnswers(never), closing()
    assert answers.verifying(lambda _command: ("autre compte",))(command) == ("autre compte",)
    assert answers.held_here(command.command_id) is WaitCause.OTHER
