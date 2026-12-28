"""Un quota occupé pendant la signature d'une fermeture n'est pas une panne : avertissement, et la sortie reste due.

Si l'attente dure, ``exit_alert.overdue`` le dit au propriétaire. Une ligne critique à chaque essai cacherait les vraies
pannes.
"""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.unit.test_runtime_exit_sending import Bench, events
from traderia.mt5.quota_patience import QuotaBusyError

pytestmark = pytest.mark.unit


def test_a_busy_quota_during_the_signature_is_a_warning_and_sends_nothing() -> None:
    bench = Bench()
    bench.issuer.error = QuotaBusyError("quota")
    with capture_logs() as logs:
        assert bench.act() is False
    [entry] = events(logs, "runtime.exit_signing_failed")
    assert (entry["log_level"], entry["error_type"]) == ("warning", "QuotaBusyError")
    assert bench.sent == [] and bench.still_due()
