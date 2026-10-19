"""What each client costs on AWS: the actual AWS bill (Cost Explorer), split by client with
the "agrocast-client" tag that central puts on every server and disk it makes.

  server time   BoxUsage (and t3 CPU credits)
  disk          EBS (charged all the time, running or stopped)
  public IP     PublicIPv4
  video out     data sent out (DataTransfer-Out / *-Out-Bytes)
  other         anything else

The bill has no client tag for things central didn't make (the old servers, the server
images, the website): those are "shared". Credits and tax are only known for the whole
account, so they are shown once, not per client.

AWS updates these figures about once a day, so today's use shows up tomorrow; the current
month isn't final until AWS closes it. Each request to Cost Explorer costs $0.01, so the
bill is kept 12 hours and "Refresh" asks AWS at most once per 10 minutes.

Rupees: AWS bills in dollars; the figures are also shown in rupees at the day's reference
rate (European Central Bank, via frankfurter.dev, no key), fetched twice a day. If that
site can't be reached, the last rate fetched is used, else FALLBACK_USD_INR.
"""

import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from .cloud import _wrap

TAG = "agrocast-client"
KINDS = ("compute", "disk", "public_ip", "data_out", "other")
KEEP_S = 12 * 3600
MIN_REFRESH_S = 600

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
                rate, day = self.fetch()
                self._value = {"usd_inr": round(rate, 2), "date": day, "source": "ECB"}
            except Exception as e:
                log.warning("exchange rate not fetched, using %s: %s", self._value["usd_inr"], e)
            return dict(self._value)


def kind_of(usage_type):
    """Which line of the client's bill a Cost Explorer usage type belongs to."""
    u = usage_type.split("-", 1)[1] if usage_type[:4].isupper() and "-" in usage_type else usage_type
    if "BoxUsage" in u or "CPUCredits" in u:
        return "compute"
    if u.startswith("EBS:") or "VolumeUsage" in u or "SnapshotUsage" in u:
        return "disk"
    if "PublicIPv4" in u:
        return "public_ip"
    if "DataTransfer-Out" in u or u.endswith("-Out-Bytes"):
        return "data_out"
    return "other"


def months(now):
    """{"last_month": (first day, first day of this month), "this_month": (first day, tomorrow)}
    as ISO dates, UTC (AWS bills in UTC; Cost Explorer's end date is not included)."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    this_start = today.replace(day=1)
    last_start = (this_start - timedelta(days=1)).replace(day=1)
    return {"last_month": (last_start.isoformat(), this_start.isoformat()),
            "this_month": (this_start.isoformat(), (today + timedelta(days=1)).isoformat())}


def _zero():
    return {**{k: 0.0 for k in KINDS}, "total": 0.0}


def _round(m):
    return {k: round(v, 2) for k, v in m.items()}


class Costs:
    def __init__(self, registry, ce, clock=time.time, rate=None, keep_s=KEEP_S, min_refresh_s=MIN_REFRESH_S):
        self.registry, self.ce = registry, ce
        self.rate = rate or ExchangeRate(clock=clock)
        self.clock, self.keep_s, self.min_refresh_s = clock, keep_s, min_refresh_s
        self._bill, self._at = None, None
        self._lock = threading.Lock()

    def bill(self, fresh=False):
        """The whole account's bill, last month and this month:
        {"clients": {id: {"this_month", "last_month": {compute, disk, public_ip, data_out, other, total}}},
         "shared": {...same, for what has no client tag}, "account": {month: {usage, credit, tax, net}},
         "months": {month: {"start", "end", "final"}}, "split_by_client", "as_of", "usd_inr", ...}"""
        with self._lock:
            now = self.clock()
            age = None if self._at is None else now - self._at
            if age is not None and (age < self.min_refresh_s or (age < self.keep_s and not fresh)):
                return self._bill
            bill = self._ask_aws(now)
            self._bill, self._at = bill, now
            return bill

    def client(self, client_id, fresh=False):
        b = self.bill(fresh)
        mine = b["clients"].get(client_id) or {m: _zero() for m in b["months"]}
        common = {k: b[k] for k in ("months", "split_by_client", "as_of", "usd_inr", "rate_date", "rate_source",
                                    "currency")}
        return {**mine, **common}

    # ---------------------------------------------------------------- Cost Explorer
    def _ask_aws(self, now):
        span = months(now)
        start, end = span["last_month"][0], span["this_month"][1]
        by_client = self._get(start, end, [{"Type": "TAG", "Key": TAG}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
                              {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}})
        by_record = self._get(start, end, [{"Type": "DIMENSION", "Key": "RECORD_TYPE"}])

        names = {v[0]: k for k, v in span.items()}          # period start -> month name
        clients, shared = {}, {m: _zero() for m in span}
        info = {m: {"start": span[m][0], "end": span[m][1], "final": True} for m in span}
        unit = "USD"
        for r in by_client:
            m = names.get(r["TimePeriod"]["Start"])
            if not m:
                continue
            info[m]["final"] = not r.get("Estimated", False)
            for g in r.get("Groups", []):
                tag, usage_type = g["Keys"]
                cost = g["Metrics"]["UnblendedCost"]
                unit = cost.get("Unit", unit)
                amount = float(cost["Amount"])
                client_id = tag.split("$", 1)[1] if "$" in tag else ""
                if client_id:
                    target = clients.setdefault(client_id, {mm: _zero() for mm in span})[m]
                else:
                    target = shared[m]
                target[kind_of(usage_type)] += amount
                target["total"] += amount

        account = {m: {"usage": 0.0, "credit": 0.0, "tax": 0.0, "other": 0.0} for m in span}
        for r in by_record:
            m = names.get(r["TimePeriod"]["Start"])
            if not m:
                continue
            for g in r.get("Groups", []):
                record = g["Keys"][0].lower()
                amount = float(g["Metrics"]["UnblendedCost"]["Amount"])
                account[m][record if record in ("usage", "credit", "tax") else "other"] += amount
        for a in account.values():
            a["net"] = a["usage"] + a["credit"] + a["tax"] + a["other"]

        fx = self.rate.get()
        return {"clients": {c: {m: _round(v) for m, v in ms.items()} for c, ms in clients.items()},
                "shared": {m: _round(v) for m, v in shared.items()},
                "account": {m: _round(v) for m, v in account.items()},
                "months": info,
                "split_by_client": bool(clients),
                "currency": unit, "as_of": now,
                "usd_inr": fx["usd_inr"], "rate_date": fx["date"], "rate_source": fx["source"]}

    def _get(self, start, end, group_by, filter_=None):
        out, token = [], None
        while True:
            args = {"TimePeriod": {"Start": start, "End": end}, "Granularity": "MONTHLY",
                    "Metrics": ["UnblendedCost"], "GroupBy": group_by}
            if filter_:
                args["Filter"] = filter_
            if token:
                args["NextPageToken"] = token
            page = _wrap(lambda: self.ce.get_cost_and_usage(**args), "read the AWS bill (Cost Explorer)")
            out += page["ResultsByTime"]
            token = page.get("NextPageToken")
            if not token:
                return out
