import re
from datetime import datetime

import pytest

from querymind.telco import identifiers as ids
from querymind.telco.generator import REFERENCE_DATE, generate
from querymind.telco.hub import make_hub_engine, sqlite_urls


@pytest.fixture(scope="module")
def data(telco_dir):
    return telco_dir.data


@pytest.fixture(scope="module")
def hub(telco_dir):
    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    yield engine
    engine.dispose()


def test_generation_is_deterministic():
    a, b = generate(scale=0.05, seed=3), generate(scale=0.05, seed=3)
    assert a.tables == b.tables and a.stories == b.stories
    assert generate(scale=0.05, seed=4).tables != a.tables


def test_each_system_writes_numbers_its_own_way(data):
    t = data.tables
    assert all(c["mobile_no"].startswith("+601") for c in t["crm"]["customers"])
    assert all(re.fullmatch(r"01\d{8,9}", s["service_no"]) for s in t["billing"]["subscriptions"])
    assert all(re.fullmatch(r"601\d{8,9}", s["msisdn"]) for s in t["network"]["sims"])
    assert all(re.fullmatch(r"\+60 1\d-\d{3,4} \d{4}", p["msisdn"]) for p in t["porting"]["port_requests"])
    # the four formats normalize to the same numbers
    billing = {ids.norm_msisdn(s["service_no"]) for s in t["billing"]["subscriptions"]}
    assert {ids.norm_msisdn(s["msisdn"]) for s in t["network"]["sims"]} == billing
    assert {ids.norm_msisdn(p["msisdn"]) for p in t["porting"]["port_requests"]} <= billing


def test_mykad_numbers_are_realistic(data):
    for c in data.tables["crm"]["customers"]:
        if c["nationality"] != "Malaysia":
            continue
        digits = ids.norm_ic(c["ic_number"])
        assert ids.is_valid_mykad(digits), c["ic_number"]
        assert digits[:6] == c["date_of_birth"].strftime("%y%m%d")
        assert int(digits[-1]) % 2 == (1 if c["gender"] == "M" else 0)
    assert all("-" not in a["id_no"] for a in data.tables["billing"]["accounts"])


def test_planted_stories(data):
    t = data.tables
    for s in data.stories["sim_swap_port_out"]:
        assert 0 < s["hours_between"] < 48
        port = next(p for p in t["porting"]["port_requests"] if p["port_ref"] == s["port_ref"])
        assert port["status"] == "completed" and port["direction"] == "port_out"
    for s in data.stories["port_out_unpaid"]:
        port = next(p for p in t["porting"]["port_requests"] if p["port_ref"] == s["port_ref"])
        assert port["rejection_reason"] == "outstanding_balance"
        unpaid = [
            i
            for i in t["billing"]["invoices"]
            if i["account_no"] == s["account_no"]
            and i["status"] != "paid"
            and i["due_date"] < port["requested_at"].date()
        ]
        assert unpaid, "the rejection must be explained by overdue invoices"
    dupes = data.stories["duplicate_crm"]
    assert dupes and all(len(d["customer_ids"]) == 2 for d in dupes)
    assert all(data.crm_person[a] == data.crm_person[b] for a, b in (d["customer_ids"] for d in dupes))


def test_no_activity_after_reference_date(data):
    limit = datetime.combine(REFERENCE_DATE, datetime.max.time())
    t = data.tables
    assert max(p["paid_at"] for p in t["billing"]["payments"]) <= limit
    assert max(p["requested_at"] for p in t["porting"]["port_requests"]) <= limit
    assert max(s["swapped_at"] for s in t["network"]["sim_swaps"]) <= limit


def test_norm_functions_agree_between_sql_and_python(hub):
    samples = ["+60123456789", "0123456789", "60123456789", "+60 12-345 6789", "011-1234 5678", "123456789"]
    with hub.connect() as conn:
        for raw in samples:
            assert conn.exec_driver_sql("SELECT norm_msisdn(?)", (raw,)).scalar() == ids.norm_msisdn(raw)
        assert conn.exec_driver_sql("SELECT norm_ic('850312-14-5671')").scalar() == "850312145671"


def test_identity_view_links_every_system(hub, data):
    s = data.stories["sim_swap_port_out"][0]
    with hub.connect() as conn:
        cust = (
            conn.exec_driver_sql(
                "SELECT DISTINCT customer_id FROM identity.customer_identity WHERE id_type = 'msisdn' AND id_value = ?",
                (ids.norm_msisdn(s["msisdn"]),),
            )
            .scalars()
            .all()
        )
        assert len(cust) == 1
        systems = (
            conn.exec_driver_sql(
                "SELECT DISTINCT source_system FROM identity.customer_identity WHERE customer_id = ?",
                (cust[0],),
            )
            .scalars()
            .all()
        )
    assert set(systems) == {"crm", "billing", "network", "porting"}


def test_identity_view_merges_duplicate_crm_records(hub, data):
    dupe = next(d for d in data.stories["duplicate_crm"] if not d.get("ic_typo"))
    with hub.connect() as conn:
        canon = (
            conn.exec_driver_sql(
                "SELECT DISTINCT customer_id FROM identity.customer_identity "
                "WHERE id_type = 'crm_customer_id' AND id_value IN (?, ?)",
                tuple(str(c) for c in dupe["customer_ids"]),
            )
            .scalars()
            .all()
        )
    assert canon == [min(dupe["customer_ids"])]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("850312-14-5671", [("ic", "850312145671")]),
        ("+60 12-345 6789", [("msisdn", "+60123456789")]),
        ("0123456789", [("msisdn", "+60123456789")]),
        ("acc12345678", [("account", "ACC12345678")]),
        ("8960991234567890123", [("iccid", "8960991234567890123")]),
        ("MNP-261109-24451", [("port_ref", "MNP-261109-24451")]),
        ("A12345678", [("ic", "A12345678")]),
        ("601123456789", [("msisdn", "+601123456789"), ("ic", "601123456789")]),
        ("100262", [("crm_customer_id", "100262")]),
    ],
)
def test_classify(raw, expected):
    assert [(i.type, i.value) for i in ids.classify(raw)] == expected


def test_find_identifiers_in_free_text():
    text = (
        "Pls send SIM swap history for 012-345 6789 (IC 850312-14-5671, acct ACC12345678), "
        "email tan.wm@example.com, since 2026-01-01. Ref MNP-261109-24451, ticket TCK-2291."
    )
    found = [(i.type, i.value) for i in ids.find_identifiers(text)]
    assert found == [
        ("msisdn", "+60123456789"),
        ("ic", "850312145671"),
        ("account", "ACC12345678"),
        ("email", "tan.wm@example.com"),
        ("port_ref", "MNP-261109-24451"),
    ]


def test_masks():
    assert ids.mask_ic("850312-14-5671") == "850312-**-****"
    assert ids.mask_msisdn("0123456789") == "+6012-***-6789"
    assert ids.mask_email("tan.wm@example.com") == "t***@example.com"
    assert ids.mask_name("Tan Wei Ming") == "Tan W. M."
