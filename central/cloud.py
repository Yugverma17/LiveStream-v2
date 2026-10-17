"""Everything central asks AWS, behind two small classes so the rest never imports boto3.

Fleet:   which state each EC2 server is in and its current public IP; start; stop; tag.
Secrets: each client's edge API key, kept in Parameter Store (SecureString), which is
         also where the edge server reads it at boot. Never in the database or code.

Credentials come from the machine's IAM role. Every call has short timeouts; failures
raise CloudError, which callers turn into "unknown"/"last known" instead of crashing.
"""

import threading
import time
from dataclasses import dataclass

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import security

AWS_CONFIG = Config(connect_timeout=3, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
MANAGED_TAG = "agrocast-managed"


class CloudError(Exception):
    pass


@dataclass(frozen=True)
class Instance:
    instance_id: str
    state: str                    # pending / running / stopping / stopped / ... / missing
    public_ip: str = None
    instance_type: str = None


def make_clients(region):
    return (boto3.client("ec2", region_name=region, config=AWS_CONFIG),
            boto3.client("ssm", region_name=region, config=AWS_CONFIG))


def _wrap(fn, what):
    try:
        return fn()
    except (ClientError, BotoCoreError) as e:
        raise CloudError(f"{what}: {e}") from e


class Fleet:
    def __init__(self, ec2, cache_s=5.0, clock=time.time):
        self.ec2 = ec2
        self.cache_s = cache_s
        self.clock = clock
        self._cache = {}                 # instance_id -> (fetched_at, Instance)
        self._lock = threading.Lock()

    def describe(self, instance_ids):
        """{instance_id: Instance} for every id asked for, fetching only stale entries,
        all in one AWS call. Unknown ids come back as state "missing"."""
        ids = sorted(set(instance_ids))
        now = self.clock()
        with self._lock:
            stale = [i for i in ids if i not in self._cache or now - self._cache[i][0] > self.cache_s]
        if stale:
            found = _wrap(lambda: self._fetch(stale), "describe instances")
            with self._lock:
                for i in stale:
                    self._cache[i] = (now, found.get(i, Instance(i, "missing")))
        with self._lock:
            return {i: self._cache[i][1] for i in ids}

    def _fetch(self, ids):
        found = {}
        # a filter (not InstanceIds=) so one deleted instance doesn't fail the whole call
        pages = self.ec2.get_paginator("describe_instances").paginate(
            Filters=[{"Name": "instance-id", "Values": ids}])
        for page in pages:
            for res in page["Reservations"]:
                for inst in res["Instances"]:
                    found[inst["InstanceId"]] = Instance(inst["InstanceId"], inst["State"]["Name"],
                                                         inst.get("PublicIpAddress"), inst.get("InstanceType"))
        return found

    def forget(self, instance_id):
        with self._lock:
            self._cache.pop(instance_id, None)

    def start(self, instance_id):
        _wrap(lambda: self.ec2.start_instances(InstanceIds=[instance_id]), f"start {instance_id}")
        self.forget(instance_id)

    def stop(self, instance_id):
        _wrap(lambda: self.ec2.stop_instances(InstanceIds=[instance_id]), f"stop {instance_id}")
        self.forget(instance_id)

    def tag_for_client(self, instance_id, client_id, role):
        _wrap(lambda: self.ec2.create_tags(Resources=[instance_id], Tags=[
            {"Key": MANAGED_TAG, "Value": "true"},
            {"Key": "agrocast-client", "Value": client_id},
            {"Key": "agrocast-role", "Value": role},
            {"Key": "Name", "Value": f"agrocast-{client_id}-{role}"},
        ]), f"tag {instance_id}")


class Secrets:
    def __init__(self, ssm, prefix="/agrocast/clients"):
        self.ssm = ssm
        self.prefix = prefix.rstrip("/")
        self._cache = {}                 # keys don't change unless rotated through here
        self._lock = threading.Lock()

    def parameter_name(self, client_id):
        return f"{self.prefix}/{client_id}/api_key"

    def api_key(self, client_id):
        """The client's key, or None if it has none yet. Cached after the first read, so
        a later Parameter Store outage doesn't affect discovery or the portal."""
        with self._lock:
            if client_id in self._cache:
                return self._cache[client_id]
        try:
            r = self.ssm.get_parameter(Name=self.parameter_name(client_id), WithDecryption=True)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ParameterNotFound":
                return None
            raise CloudError(f"read api key: {e}") from e
        except BotoCoreError as e:
            raise CloudError(f"read api key: {e}") from e
        key = r["Parameter"]["Value"]
        with self._lock:
            self._cache[client_id] = key
        return key

    def ensure_api_key(self, client_id):
        key = self.api_key(client_id)
        if key:
            return key
        key = security.new_api_key()
        _wrap(lambda: self.ssm.put_parameter(Name=self.parameter_name(client_id), Value=key,
                                             Type="SecureString", Overwrite=False,
                                             Description=f"Agrocast edge API key for {client_id}"),
              "store api key")
        with self._lock:
            self._cache[client_id] = key
        return key
