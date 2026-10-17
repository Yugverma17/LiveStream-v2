import pytest
from botocore.exceptions import EndpointConnectionError

from central.cloud import CloudError, Fleet, Secrets

from .conftest import launch


def test_describe_running_has_ip_and_type(aws):
    ec2, _ = aws
    iid = launch(ec2, "t3.large")
    inst = Fleet(ec2).describe([iid])[iid]
    assert (inst.state, inst.instance_type) == ("running", "t3.large")
    assert inst.public_ip


def test_unknown_instance_is_missing_not_an_error(aws):
    ec2, _ = aws
    iid = launch(ec2)
    got = Fleet(ec2).describe([iid, "i-0000000000000dead"])
    assert got["i-0000000000000dead"].state == "missing" and got[iid].state == "running"


def test_stop_and_start(aws):
    ec2, _ = aws
    iid = launch(ec2)
    f = Fleet(ec2, cache_s=60)
    f.describe([iid])
    f.stop(iid)
    assert f.describe([iid])[iid].state in ("stopping", "stopped")        # cache dropped on action
    f.start(iid)
    assert f.describe([iid])[iid].state in ("pending", "running")


def test_cache_avoids_repeat_calls(aws):
    ec2, _ = aws
    iid = launch(ec2)
    now = [0.0]
    f = Fleet(ec2, cache_s=5, clock=lambda: now[0])
    calls = []
    real = f._fetch
    f._fetch = lambda ids: calls.append(ids) or real(ids)
    f.describe([iid]); f.describe([iid])
    now[0] = 6
    f.describe([iid])
    assert len(calls) == 2


class Down:
    def get_paginator(self, name):
        raise EndpointConnectionError(endpoint_url="https://ec2")

    def start_instances(self, **kw):
        raise EndpointConnectionError(endpoint_url="https://ec2")


def test_aws_failure_is_a_cloud_error():
    f = Fleet(Down())
    with pytest.raises(CloudError):
        f.describe(["i-0123456789abcdef0"])
    with pytest.raises(CloudError):
        f.start("i-0123456789abcdef0")


def test_tags(aws):
    ec2, _ = aws
    iid = launch(ec2)
    Fleet(ec2).tag_for_client(iid, "acme", "ai")
    tags = {t["Key"]: t["Value"] for t in ec2.describe_tags(
        Filters=[{"Name": "resource-id", "Values": [iid]}])["Tags"]}
    assert tags["agrocast-client"] == "acme" and tags["agrocast-managed"] == "true"


def test_api_key_created_once_as_securestring_and_cached(aws):
    _, ssm = aws
    s = Secrets(ssm)
    assert s.api_key("acme") is None
    key = s.ensure_api_key("acme")
    assert key.startswith("agk_") and s.ensure_api_key("acme") == key
    p = ssm.get_parameter(Name="/agrocast/clients/acme/api_key", WithDecryption=True)["Parameter"]
    assert p["Type"] == "SecureString" and p["Value"] == key
    # a fresh instance reads it back from Parameter Store
    assert Secrets(ssm).api_key("acme") == key


def test_cached_key_survives_parameter_store_outage(aws):
    _, ssm = aws
    s = Secrets(ssm)
    key = s.ensure_api_key("acme")

    class Broken:
        def get_parameter(self, **kw):
            raise EndpointConnectionError(endpoint_url="https://ssm")
    s.ssm = Broken()
    assert s.api_key("acme") == key
    with pytest.raises(CloudError):
        s.api_key("other")
