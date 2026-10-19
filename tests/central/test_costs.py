"""Cost figures per client: server time and data out from (fake) CloudWatch readings, disks
from (simulated) EC2, times the price list."""

import time
from datetime import datetime, timezone

import pytest

from central.cloud import CloudError
from central.costs import DATA_OUT_GB, DISK_GB_MONTH, GB, HOURLY, PUBLIC_IP_HOUR, STEP, Costs, month_bounds

from .conftest import H, launch


class FakeCloudWatch:
    """Answers get_metric_data from {(instance id, metric): [(time, value)]}, a page at a time."""

    def __init__(self, data=None, page=1000):
        self.data, self.page, self.calls, self.down = data or {}, page, 0, False

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, ScanBy, NextToken=None):
        self.calls += 1
        if self.down:
            from botocore.exceptions import EndpointConnectionError
            raise EndpointConnectionError(endpoint_url="https://monitoring")
        skip = int(NextToken or 0)
        results, more = [], False
        for q in MetricDataQueries:
            m = q["MetricStat"]["Metric"]
            pts = self.data.get((m["Dimensions"][0]["Value"], m["MetricName"]), [])
            part = pts[skip:skip + self.page]
            more = more or len(pts) > skip + self.page
            results.append({"Id": q["Id"], "Timestamps": [datetime.fromtimestamp(t, timezone.utc) for t, _ in part],
                            "Values": [v for _, v in part]})
        return {"MetricDataResults": results, **({"NextToken": str(skip + self.page)} if more else {})}


def readings(start, hours):
    """A server running the whole time: every 5-minute reading holds 5 one-minute samples."""
    return [(start + i * STEP, 5.0) for i in range(int(hours * 3600 / STEP))]


@pytest.fixture
def setup(central):
    ids = central.setup_client(instance_type="t3.medium")
    now = time.time()
    this_start, _ = month_bounds(now)
    last_start, _ = month_bounds(this_start - 1)
    iid = ids["instance_id"]
    cw = FakeCloudWatch({
        (iid, "CPUUtilization"): readings(last_start + 3600, 2) + readings(this_start + 60, 10),
        (iid, "NetworkOut"): [(last_start + 3600, 1 * GB), (this_start + 60, 1.5 * GB), (this_start + 400, 0.5 * GB)],
    })
    return central, iid, cw, now


def test_this_month_and_last_month_from_running_time_data_and_disk(setup):
    central, iid, cw, now = setup
    c = Costs(central.registry, central.ec2, cw, clock=lambda: now).client("acme")
    m = c["this_month"]
    assert m["hours"] == 10 and m["data_out_gb"] == 2
    assert m["compute"] == round(10 * HOURLY["t3.medium"], 2)
    assert m["public_ip"] == round(10 * PUBLIC_IP_HOUR, 2)
    assert m["data_out"] == round(2 * DATA_OUT_GB, 2)
    vol = central.ec2.describe_volumes(Filters=[{"Name": "attachment.instance-id", "Values": [iid]}])["Volumes"][0]
    a, b = month_bounds(now)
    want_disk = vol["Size"] * DISK_GB_MONTH[vol["VolumeType"]] * (now - vol["CreateTime"].timestamp()) / (b - a)
    assert m["disk"] == round(want_disk, 2) and m["disk_gb"] == vol["Size"]
    assert m["total"] == pytest.approx(m["compute"] + m["public_ip"] + m["disk"] + m["data_out"], abs=0.02)

    last = c["last_month"]
    assert last["hours"] == 2 and last["data_out_gb"] == 1
    assert last["disk"] == 0                 # the disk didn't exist last month
    assert c["per_running_hour"] == round(HOURLY["t3.medium"] + PUBLIC_IP_HOUR, 3)
    assert c["unpriced"] == []


def test_running_time_is_counted_to_the_minute(central):
    ids = central.setup_client(instance_type="g4dn.xlarge")
    now = time.time()
    start, _ = month_bounds(now)
    # what AWS recorded for bard: on ~1 min after launch, later ~16 min (readings 1,1 / 4,5,5,3)
    cw = FakeCloudWatch({(ids["instance_id"], "CPUUtilization"):
                         [(start + t * STEP, n) for t, n in ((0, 1), (1, 1), (20, 4), (21, 5), (22, 5), (23, 3))]})
    m = Costs(central.registry, central.ec2, cw, clock=lambda: now).client("acme")["this_month"]
    assert m["hours"] == round(19 / 60, 2)
    assert m["compute"] == round(19 / 60 * HOURLY["g4dn.xlarge"], 2)


def test_readings_come_in_several_pages(setup):
    central, _, cw, now = setup
    cw.page = 7
    c = Costs(central.registry, central.ec2, cw, clock=lambda: now).client("acme")
    assert c["this_month"]["hours"] == 10 and cw.calls > 1


def test_kept_for_a_while_unless_asked_fresh(setup):
    central, _, cw, now = setup
    costs = Costs(central.registry, central.ec2, cw, clock=lambda: now)
    costs.client("acme")
    costs.client("acme")
    assert cw.calls == 1
    costs.client("acme", fresh=True)
    assert cw.calls == 2


def test_a_server_type_without_a_price_is_named(central):
    central.setup_client(instance_type="m5.large")
    c = Costs(central.registry, central.ec2, FakeCloudWatch(), clock=time.time).client("acme")
    assert c["unpriced"] == ["m5.large"]


def test_a_client_with_no_server_costs_nothing(central):
    central.login()
    central.post("/admin/api/clients", {"id": "empty", "name": "Empty", "plan": "live", "cameras": 1})
    c = Costs(central.registry, central.ec2, FakeCloudWatch(), clock=time.time).client("empty")
    assert c["this_month"]["total"] == 0 and c["per_running_hour"] == 0


def test_aws_not_answering_is_an_error_not_a_crash(setup):
    central, _, cw, now = setup
    cw.down = True
    costs = Costs(central.registry, central.ec2, cw, clock=lambda: now)
    with pytest.raises(CloudError):
        costs.client("acme")
    assert "error" in costs.all_clients()["acme"]


def test_control_room_shows_costs(central):
    central.setup_client()
    r = central.http.get("/admin/api/costs", headers=H)
    assert r.status_code == 200
    acme = r.json()["clients"]["acme"]
    assert set(acme["this_month"]) >= {"compute", "disk", "data_out", "public_ip", "total"}
    r = central.http.get("/admin/api/clients/acme/costs", params={"fresh": 1}, headers=H)
    assert r.status_code == 200 and r.json()["currency"] == "USD"
    assert central.http.get("/admin/api/clients/nobody/costs", headers=H).status_code == 404


def test_costs_are_for_admins_only(central):
    central.setup_client()
    central.http.post("/admin/api/logout", headers=H)
    assert central.http.get("/admin/api/costs", headers=H).status_code == 401


def test_rupees_at_the_days_rate(setup):
    central, _, cw, now = setup
    c = Costs(central.registry, central.ec2, cw, clock=lambda: now).client("acme")
    assert (c["usd_inr"], c["rate_date"], c["rate_source"]) == (90.0, "2026-10-16", "ECB")


def test_rate_site_down_keeps_the_last_rate_and_does_not_retry_every_call():
    from central.costs import FALLBACK_USD_INR, RATE_EVERY_S, ExchangeRate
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
