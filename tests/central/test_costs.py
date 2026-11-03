"""The control room's cost figures: the actual AWS bill from (fake) Cost Explorer, split by
the agrocast-client tag, plus credits, tax and the shared part."""

from datetime import datetime, timezone

import pytest

from central.cloud import CloudError
from central.costs import KEEP_S, MIN_REFRESH_S, Costs, ExchangeRate, kind_of, months

from .conftest import H

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=timezone.utc).timestamp()
LAST, THIS = "2026-09-01", "2026-10-01"


def group(keys, amount):
    return {"Keys": keys, "Metrics": {"UnblendedCost": {"Amount": str(amount), "Unit": "USD"}}}


class FakeCE:
    """Answers get_cost_and_usage like Cost Explorer: by tag + usage type, or by record type."""

    def __init__(self, by_tag=None, by_record=None, page=None):
        self.by_tag = by_tag if by_tag is not None else {
            LAST: [group(["agrocast-client$bard", "APS3-BoxUsage:g4dn.xlarge"], 5.79),
                   group(["agrocast-client$", "APS3-EBS:VolumeUsage.gp3"], 20.98)],
            THIS: [group(["agrocast-client$bard", "APS3-BoxUsage:g4dn.xlarge"], 0.18),
                   group(["agrocast-client$bard", "APS3-EBS:VolumeUsage.gp3"], 0.03),
                   group(["agrocast-client$bard", "APS3-PublicIPv4:InUseAddress"], 0.01),
                   group(["agrocast-client$bard", "APS3-DataTransfer-Out-Bytes"], 0.012),
                   group(["agrocast-client$", "APS3-EBS:VolumeUsage.gp3"], 16.41),
                   group(["agrocast-client$", "APS3-BoxUsage:t3.medium"], 0.49)]}
        self.by_record = by_record if by_record is not None else {
            LAST: [group(["Usage"], 26.77), group(["Credit"], -4.27), group(["Tax"], 4.05)],
            THIS: [group(["Usage"], 17.13), group(["Credit"], -17.13), group(["Tax"], 0)]}
        self.page, self.calls, self.down = page, [], False

    def get_cost_and_usage(self, TimePeriod, Granularity, Metrics, GroupBy, Filter=None, NextPageToken=None):
        self.calls.append({"TimePeriod": TimePeriod, "GroupBy": GroupBy, "Filter": Filter})
        if self.down:
            from botocore.exceptions import EndpointConnectionError
            raise EndpointConnectionError(endpoint_url="https://ce.us-east-1.amazonaws.com")
        data = self.by_tag if GroupBy[0]["Type"] == "TAG" else self.by_record
        results = []
        for start in (LAST, THIS):
            groups = data.get(start, [])
            if self.page and GroupBy[0]["Type"] == "TAG":         # first page: half the groups
                half = len(groups) // 2
                groups = groups[half:] if NextPageToken else groups[:half]
            results.append({"TimePeriod": {"Start": start, "End": THIS if start == LAST else "2026-10-20"},
                            "Estimated": start == THIS, "Groups": groups})
        more = self.page and GroupBy[0]["Type"] == "TAG" and not NextPageToken
        return {"ResultsByTime": results, **({"NextPageToken": "p2"} if more else {})}


def costs(ce, t=None, registry=None):
    clock = (lambda: t["now"]) if t else (lambda: NOW)
    return Costs(registry, ce, clock=clock, rate=ExchangeRate(fetch=lambda: (94.96, "2026-10-16"), clock=clock))


def test_months_asked_for():
    assert months(NOW) == {"last_month": ("2026-09-01", "2026-10-01"), "this_month": ("2026-10-01", "2026-10-20")}
    jan = datetime(2027, 1, 5, tzinfo=timezone.utc).timestamp()
    assert months(jan)["last_month"] == ("2026-12-01", "2027-01-01")


def test_usage_types_land_on_the_right_line():
    assert kind_of("APS3-BoxUsage:g4dn.xlarge") == "compute"
    assert kind_of("APS3-CPUCredits:t3") == "compute"
    assert kind_of("APS3-EBS:VolumeUsage.gp3") == "disk"
    assert kind_of("APS3-EBS:SnapshotUsage") == "disk"
    assert kind_of("APS3-PublicIPv4:InUseAddress") == "public_ip"
    assert kind_of("APS3-DataTransfer-Out-Bytes") == "data_out"
    assert kind_of("APS3-USE1-AWS-Out-Bytes") == "data_out"
    assert kind_of("APS3-DataTransfer-In-Bytes") == "other"


def test_the_bill_split_by_client_with_shared_credits_and_tax():
    ce = FakeCE()
    b = costs(ce).bill()
    bard = b["clients"]["bard"]
    assert bard["this_month"] == {"compute": 0.18, "disk": 0.03, "public_ip": 0.01, "data_out": 0.01,
                                  "other": 0.0, "total": 0.23}
    assert bard["last_month"]["total"] == 5.79
    assert b["shared"]["this_month"]["total"] == 16.9 and b["shared"]["last_month"]["disk"] == 20.98
    assert b["account"]["last_month"] == {"usage": 26.77, "credit": -4.27, "tax": 4.05, "other": 0.0, "net": 26.55}
    assert b["account"]["this_month"]["net"] == 0
    assert b["months"]["this_month"] == {"start": THIS, "end": "2026-10-20", "final": False}
    assert b["months"]["last_month"]["final"] is True
    assert b["split_by_client"] is True and b["currency"] == "USD"
    assert (b["usd_inr"], b["rate_date"], b["rate_source"]) == (94.96, "2026-10-16", "ECB")
    # one request for the client split (usage only), one for credits and tax
    assert len(ce.calls) == 2
    assert ce.calls[0]["Filter"] == {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}}
    assert ce.calls[0]["TimePeriod"] == {"Start": LAST, "End": "2026-10-20"}


def test_one_client_and_a_client_with_nothing_billed():
    c = costs(FakeCE())
    assert c.client("bard")["this_month"]["total"] == 0.23
    other = c.client("new-client")
    assert other["this_month"]["total"] == 0 and other["last_month"]["total"] == 0
    assert other["split_by_client"] is True


def test_tag_just_switched_on_nothing_split_yet():
    ce = FakeCE(by_tag={THIS: [group(["agrocast-client$", "APS3-EBS:VolumeUsage.gp3"], 16.41)]})
    b = costs(ce).bill()
    assert b["split_by_client"] is False and b["clients"] == {}
    assert b["shared"]["this_month"]["total"] == 16.41


def test_answers_in_several_pages():
    b = costs(FakeCE(page=True)).bill()
    assert b["clients"]["bard"]["this_month"]["total"] == 0.23
    assert b["shared"]["this_month"]["total"] == 16.9


def test_kept_12_hours_and_refresh_asks_aws_at_most_every_10_minutes():
    ce, t = FakeCE(), {"now": NOW}
    c = costs(ce, t)
    c.bill()
    c.bill()
    assert len(ce.calls) == 2                       # kept
    t["now"] += 60
    c.bill(fresh=True)
    assert len(ce.calls) == 2                       # refresh too soon: still the kept one
    t["now"] += MIN_REFRESH_S
    c.bill(fresh=True)
    assert len(ce.calls) == 4
    t["now"] += KEEP_S + 1
    c.bill()
    assert len(ce.calls) == 6                       # 12 hours on: asked again by itself


def test_aws_not_answering_is_an_error_not_a_crash():
    ce = FakeCE()
    ce.down = True
    with pytest.raises(CloudError):
        costs(ce).bill()


def test_rate_site_down_keeps_the_last_rate_and_does_not_retry_every_call():
    from central.costs import FALLBACK_USD_INR, RATE_EVERY_S
    t = {"now": 1000.0}
    calls = []

    def fetch():
        calls.append(1)
        if len(calls) > 1:
            raise OSError("no network")
        return 94.96, "2026-10-16"

    fx = ExchangeRate(fetch=fetch, clock=lambda: t["now"])
    assert fx.get()["usd_inr"] == 94.96
    t["now"] += RATE_EVERY_S + 1
    assert fx.get() == {"usd_inr": 94.96, "date": "2026-10-16", "source": "ECB"}    # failed: last one kept
    fx.get()
    assert len(calls) == 2

    never = ExchangeRate(fetch=lambda: (_ for _ in ()).throw(OSError("down")), clock=lambda: 0.0)
    assert never.get()["usd_inr"] == FALLBACK_USD_INR and never.get()["source"] == "fixed"


# ---------------------------------------------------------------- through the control room
@pytest.fixture
def room(central):
    central.setup_client(client="bard")
    central.app.state.costs.ce = FakeCE()
    central.app.state.costs.clock = lambda: NOW     # FakeCE's figures are for October 2026
    return central


def test_control_room_shows_the_bill(room):
    r = room.http.get("/admin/api/costs", headers=H)
    assert r.status_code == 200
    b = r.json()
    assert b["clients"]["bard"]["this_month"]["total"] == 0.23 and b["account"]["last_month"]["tax"] == 4.05
    r = room.http.get("/admin/api/clients/bard/costs", params={"fresh": 1}, headers=H)
    assert r.status_code == 200 and r.json()["this_month"]["compute"] == 0.18
    assert room.http.get("/admin/api/clients/nobody/costs", headers=H).status_code == 404


def test_control_room_when_aws_does_not_answer(room):
    room.app.state.costs.ce.down = True
    assert room.http.get("/admin/api/costs", headers=H).status_code == 503
    assert room.http.get("/admin/api/clients/bard/costs", headers=H).status_code == 503


def test_costs_are_for_admins_only(room):
    room.http.post("/admin/api/logout", headers=H)
    assert room.http.get("/admin/api/costs", headers=H).status_code == 401
