"""Keep the observed future-dated Debt ETF feed row fail closed."""

from datetime import date, timedelta

import pytest

from test_refresh_daily import _feed, _module, _scheme


def test_next_day_debt_etf_row_does_not_pass_liquid_overnight_exception():
    as_of = date(2026, 12, 19)
    schemes, report = _feed(as_of - timedelta(days=1))
    schemes.append(_scheme(1_001, as_of + timedelta(days=1), category="Debt Scheme - Debt ETF"))
    report.data_rows = len(schemes)

    with pytest.raises(RuntimeError, match="disallowed future NAV rows"):
        _module().validate_feed(schemes, report, as_of=as_of)
