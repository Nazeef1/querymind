from datetime import date

import pytest

from querymind.config import PROJECT_ROOT
from querymind.schema_catalog import SchemaCatalog
from querymind.telco.hub import make_hub_engine, sqlite_urls
from querymind.telco.identifiers import msisdn_porting, norm_msisdn
from querymind.telco.lookup import LookupService, mask_result


@pytest.fixture(scope="module")
def engine(telco_dir):
    e = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    yield e
    e.dispose()


@pytest.fixture(scope="module")
def svc(engine):
    return LookupService(engine, reference_date=date(2026, 11, 30))


@pytest.fixture(scope="module")
def stories(telco_dir):
    return telco_dir.data.stories


def test_any_number_format_finds_the_same_customer(svc, stories):
    s = stories["sim_swap_port_out"][0]
    e164 = norm_msisdn(s["msisdn"])
    ids = set()
    for typed in (s["msisdn"], e164, e164[1:], msisdn_porting(e164[1:]), s["ic"], s["ic"].replace("-", "")):
        r = svc.lookup(typed)
        assert r.status == "found", typed
        ids.add(r.profile.customer_id)
    assert len(ids) == 1


def test_profile_has_all_four_systems_with_timings(svc, stories):
    r = svc.lookup(stories["sim_swap_port_out"][0]["account_no"])
    assert [s.system for s in r.profile.sections] == ["crm", "billing", "network", "porting"]
    for s in r.profile.sections:
        assert s.elapsed_ms >= 0 and s.queries and all(":" in q.sql for q in s.queries)
        assert any(s.tables.values())
    assert r.profile.timeline and r.profile.timeline[0].at >= r.profile.timeline[-1].at


def test_sim_swap_then_port_out_is_flagged(svc, stories):
    for s in stories["sim_swap_port_out"]:
        flags = svc.lookup(s["msisdn"]).profile.flags
        assert any(f.severity == "high" and "SIM swap" in f.title for f in flags), s


def test_unpaid_rejection_is_explained(svc, stories):
    s = stories["port_out_unpaid"][0]
    titles = [f.title for f in svc.lookup(s["account_no"]).profile.flags]
    assert any(t.startswith("Overdue balance RM") for t in titles)
    assert "Port-out rejected: outstanding balance" in titles


def test_duplicate_crm_records_are_shown_together(svc, stories):
    d = next(d for d in stories["duplicate_crm"] if not d.get("ic_typo"))
    r = svc.lookup(str(d["customer_ids"][1]))
    assert r.profile.crm_ids == sorted(d["customer_ids"])
    assert len(r.profile.sections[0].tables["crm.customers"]) == 2
    assert any("CRM records for one person" in f.title for f in r.profile.flags)


def test_not_found_and_invalid(svc):
    assert svc.lookup("850101-14-5671").status == "not_found"
    assert svc.lookup("please help").status == "invalid"


def test_date_range_filters_events(svc, stories):
    s = stories["sim_swap_port_out"][0]
    day = s["swapped_at"][:10]
    r = svc.lookup(s["msisdn"], date_from=date.fromisoformat(day), date_to=date.fromisoformat(day))
    assert r.profile.timeline and all(e.at[:10] == day for e in r.profile.timeline)
    assert len(r.profile.sections[2].tables["network.sim_swaps"]) == 1


def test_masking_hides_pii_but_keeps_business_fields(svc, engine, stories):
    cat = SchemaCatalog.from_engine(
        engine, PROJECT_ROOT / "data" / "telco_descriptions.yaml", sample_values=False
    )
    s = stories["sim_swap_port_out"][0]
    raw = svc.lookup(s["ic"])
    masked = mask_result(raw, cat.pii_columns())
    cust = masked.profile.sections[0].tables["crm.customers"][0]
    assert cust["ic_number"].endswith("-**-****") and cust["address_line"] == "****"
    assert cust["state"] == raw.profile.sections[0].tables["crm.customers"][0]["state"]
    dumped = masked.model_dump_json()
    for secret in (s["ic"], norm_msisdn(s["msisdn"]), s["msisdn"]):
        assert secret not in dumped
    assert s["account_no"] in dumped  # account numbers stay visible to staff
    assert raw.profile.sections[0].tables["crm.customers"][0]["ic_number"] == s["ic"]  # original untouched
