import pytest
from mfdataindia.tagging import franklin_concentration as f


def text():
    return (
        "    Scheme Name"
        + " " * (167 - len("    Scheme Name"))
        + f.HEADING
        + "\n"
        + f.DATE
        + "\n"
        + "Top 10 Holdings %"
        + " " * 35
        + "10.00"
        + " " * 20
        + "20.00"
        + " " * 20
        + "30.00"
        + " " * 61
        + "40.00"
        + " " * 20
        + "50.00"
        + " " * 20
        + "60.00"
        + " " * 20
        + "70.00"
        + " " * 20
        + "80.00"
    )


def test_column_date_and_aggregate():
    assert f._layout(text())[0]["value"] == "40.00"
    assert f._layout(text())[0]["reporting_date"] == "2025-12-31"


@pytest.mark.parametrize(
    "old,new",
    [
        (f.DATE, "NAV as on 31 December 2025"),
        ("Top 10 Holdings %", "Single Holding %"),
        ("40.00", "140.00"),
        (f.HEADING, "Different Fund"),
        ("Top 10 Holdings %", "Top 10 Holdings amount"),
    ],
)
def test_layout_drift_is_field_local(old, new):
    independent = {"benchmark": "held-date"}
    assert not f._layout(text().replace(old, new))
    assert independent == {"benchmark": "held-date"}


def test_unenrolled_page_or_family_never_certifies():
    kw = dict(
        issuer="Franklin Templeton Mutual Fund",
        original_sha256=f.PDF,
        physical_page=7,
        codes=[101],
        family_id="synthetic",
    )
    assert not f.verify(text().encode(), **kw)
    for key, value in [
        ("issuer", "other"),
        ("physical_page", True),
        ("original_sha256", "a" * 64),
        ("family_id", "other"),
    ]:
        assert not f.verify(text().encode(), **dict(kw, **{key: value}))
