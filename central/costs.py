"""What each client costs on AWS: this month so far and last month, worked out from what
AWS itself recorded about the client's servers, times the AWS price list.

  server time   CloudWatch samples each running server's CPU once a minute and keeps one
                reading per 5 minutes with the number of samples in it (kept 63 days,
                nothing to set up), so running minutes = the sum of those counts
  public IP     $ per hour while running (AWS charges every public IPv4 address)
  disk          charged all the time, running or stopped: GB x $ per GB-month
  video out     CloudWatch NetworkOut (bytes the server sent: viewers, recordings)

It is an estimate: the real bill (AWS Billing) can differ by a few percent - running time
is counted to the minute, and the 100 GB of free data out per month (whole account)
and taxes are left out. Shared costs (the website server, the server images) are not
split between clients.

Rupees: AWS prices are in dollars; the figures are also shown in rupees at the day's
reference rate (European Central Bank, via frankfurter.dev, no key), fetched twice a day.
If that site can't be reached, the last rate fetched is used, else FALLBACK_USD_INR.
"""

import calendar
import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timezone

from .cloud import CloudError, _wrap

# AWS price list, Asia Pacific (Mumbai) ap-south-1, on-demand Linux, USD (October 2026).
# Change here when AWS changes them or when another server type is used.
HOURLY = {"t3.medium": 0.0448, "t3.large": 0.0896, "t3.xlarge": 0.1792,
          "g4dn.xlarge": 0.579, "g4dn.2xlarge": 0.828, "g4dn.4xlarge": 1.325}
DISK_GB_MONTH = {"gp3": 0.0912, "gp2": 0.114}
PUBLIC_IP_HOUR = 0.005
DATA_OUT_GB = 0.1093                      # first 10 TB a month
GB = 1024 ** 3
STEP = 300                                # one CloudWatch reading per 5 min ...
SAMPLES_PER_STEP = STEP // 60             # ... holding up to 5 one-minute samples

RATE_URL = "https://api.frankfurter.dev/v1/latest?from=USD&to=INR"
FALLBACK_USD_INR = 95.0                   # used only until the first rate is fetched
RATE_EVERY_S = 12 * 3600

log = logging.getLogger("costs")


def fetch_usd_inr(timeout=5):
    """(rupees per dollar, date of the rate) from the reference-rate site."""
    req = urllib.request.Request(RATE_URL, headers={"User-Agent": "agrocast-central"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    rate = float(d["rates"]["INR"])
    if not 10 < rate < 1000:
        raise ValueError(f"odd rate {rate}")
    return rate, d.get("date")


class ExchangeRate:
    def __init__(self, fetch=None, clock=time.time):
        self.fetch = fetch or fetch_usd_inr
        self.clock = clock
        self._value = {"usd_inr": FALLBACK_USD_INR, "date": None, "source": "fixed"}
        self._at = None
        self._lock = threading.Lock()

    def get(self):
        """{"usd_inr", "date", "source": "ECB" | "fixed"}; never raises."""
        with self._lock:
            now = self.clock()
            if self._at is not None and now - self._at < RATE_EVERY_S:
                return dict(self._value)
            self._at = now                         # a failed fetch is retried later, not on every call
            try:
                rate, date = self.fetch()
                self._value = {"usd_inr": round(rate, 2), "date": date, "source": "ECB"}
            except Exception as e:
                log.warning("exchange rate not fetched, using %s: %s", self._value["usd_inr"], e)
            return dict(self._value)


def month_bounds(ts):
    """(start of this month, start of next month) in UTC, as timestamps (AWS bills in UTC)."""
    d = datetime.fromtimestamp(ts, timezone.utc)
    start = datetime(d.year, d.month, 1, tzinfo=timezone.utc)
    days = calendar.monthrange(d.year, d.month)[1]
    return start.timestamp(), start.timestamp() + days * 86400


def _zero():
    return {"hours": 0.0, "data_out_gb": 0.0, "disk_gb": 0,
            "compute": 0.0, "public_ip": 0.0, "disk": 0.0, "data_out": 0.0, "total": 0.0}


class Costs:
    def __init__(self, registry, ec2, cloudwatch, cache_s=600, clock=time.time, rate=None):
        self.registry, self.ec2, self.cw = registry, ec2, cloudwatch
        self.rate = rate or ExchangeRate(clock=clock)
        self.cache_s, self.clock = cache_s, clock
        self._cache = {}                   # client id -> (fetched at, result)
        self._lock = threading.Lock()

    def client(self, client_id, fresh=False):
        """{"this_month", "last_month": {hours, data_out_gb, disk_gb, compute, public_ip, disk,
        data_out, total}, "per_running_hour", "disk_per_month", "unpriced": [types], ...}"""
        now = self.clock()
        with self._lock:
            hit = self._cache.get(client_id)
            if hit and not fresh and now - hit[0] < self.cache_s:
                return hit[1]
        result = self._work_out(client_id, now)
        with self._lock:
            self._cache[client_id] = (now, result)
        return result

    def all_clients(self):
        """{client id: costs, or {"error": ...}} - one client failing never hides the others."""
        out = {}
        for c in self.registry.clients():
            try:
                out[c["id"]] = self.client(c["id"])
            except CloudError as e:
                out[c["id"]] = {"error": str(e)}
        return out

    # ---------------------------------------------------------------- the sums
    def _work_out(self, client_id, now):
        this_start, this_end = month_bounds(now)
        last_start, _ = month_bounds(this_start - 1)
        months = {"this_month": (this_start, this_end), "last_month": (last_start, this_start)}
        servers = self.registry.servers(client_id)
        usage = self._usage(servers, last_start, now)
        disks = self._disks(client_id, servers)

        out = {name: _zero() for name in months}
        unpriced = set()
        for s in servers:
            hourly = HOURLY.get(s["instance_type"] or "")
            if hourly is None:
                unpriced.add(s["instance_type"] or "unknown")
            u = usage.get(s["instance_id"], {"running": [], "net": []})
            for name, (a, b) in months.items():
                hours = sum(min(n, SAMPLES_PER_STEP) for t, n in u["running"] if a <= t < b) / 60
                gb = sum(v for t, v in u["net"] if a <= t < b) / GB
                m = out[name]
                m["hours"] += hours
                m["data_out_gb"] += gb
                m["compute"] += hours * (hourly or 0)
                m["public_ip"] += hours * PUBLIC_IP_HOUR
                m["data_out"] += gb * DATA_OUT_GB
        for name, (a, b) in months.items():
            month_s = b - a
            for d in disks:
                # the disk is billed from when it was made to when it was deleted (now, if not)
                held = max(0.0, min(b, now) - max(a, d["created"]))
                out[name]["disk"] += d["size"] * DISK_GB_MONTH.get(d["type"], DISK_GB_MONTH["gp3"]) * held / month_s
                if held:
                    out[name]["disk_gb"] += d["size"]
        for m in out.values():
            m["total"] = m["compute"] + m["public_ip"] + m["disk"] + m["data_out"]
            for k in m:
                m[k] = round(m[k], 2)
        disk_month = sum(d["size"] * DISK_GB_MONTH.get(d["type"], DISK_GB_MONTH["gp3"]) for d in disks)
        fx = self.rate.get()
        return {**out, "currency": "USD", "as_of": now,
                "usd_inr": fx["usd_inr"], "rate_date": fx["date"], "rate_source": fx["source"],
                "per_running_hour": round(sum(HOURLY.get(s["instance_type"] or "", 0) + PUBLIC_IP_HOUR
                                              for s in servers), 3),
                "disk_per_month": round(disk_month, 2),
                "unpriced": sorted(unpriced)}

    def _usage(self, servers, start, end):
        """{instance id: {"running": [(time, minutes)], "net": [(time, bytes out)]}} from CloudWatch."""
        if not servers:
            return {}
        queries, names = [], {}
        for i, s in enumerate(servers):
            dims = [{"Name": "InstanceId", "Value": s["instance_id"]}]
            for kind, metric, stat in (("r", "CPUUtilization", "SampleCount"), ("n", "NetworkOut", "Sum")):
                qid = f"{kind}{i}"
                names[qid] = (s["instance_id"], kind)
                queries.append({"Id": qid, "ReturnData": True, "MetricStat": {
                    "Metric": {"Namespace": "AWS/EC2", "MetricName": metric, "Dimensions": dims},
                    "Period": STEP, "Stat": stat}})
        out = {s["instance_id"]: {"running": [], "net": []} for s in servers}
        token = None
        while True:
            args = {"MetricDataQueries": queries, "ScanBy": "TimestampAscending",
                    "StartTime": datetime.fromtimestamp(start, timezone.utc),
                    "EndTime": datetime.fromtimestamp(end, timezone.utc)}
            if token:
                args["NextToken"] = token
            page = _wrap(lambda: self.cw.get_metric_data(**args), "read server usage (CloudWatch)")
            for r in page["MetricDataResults"]:
                iid, kind = names[r["Id"]]
                times = [t.timestamp() for t in r["Timestamps"]]
                out[iid]["running" if kind == "r" else "net"] += list(zip(times, r["Values"]))
            token = page.get("NextToken")
            if not token:
                return out

    def _disks(self, client_id, servers):
        """The client's disks: attached to its servers, or tagged with it (left over)."""
        found = {}
        filters = [[{"Name": "tag:agrocast-client", "Values": [client_id]}]]
        ids = [s["instance_id"] for s in servers]
        if ids:
            filters.append([{"Name": "attachment.instance-id", "Values": ids}])
        for f in filters:
            pages = _wrap(lambda f=f: list(self.ec2.get_paginator("describe_volumes").paginate(Filters=f)),
                          "read disks")
            for page in pages:
                for v in page["Volumes"]:
                    found[v["VolumeId"]] = {"size": v["Size"], "type": v["VolumeType"],
                                            "created": v["CreateTime"].timestamp()}
        return list(found.values())
