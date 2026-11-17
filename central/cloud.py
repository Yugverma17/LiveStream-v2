"""Everything central asks AWS, behind small classes so the rest never imports boto3.

Fleet:    which state each EC2 server is in and its current public IP; launch from a
          launch template; start; stop; tag.
Secrets:  each client's edge API key and video publish password, in Parameter Store
          (SecureString). Never in the database or code.
Commands: SSM Run Command on an edge server (deploy, logs, restart). No SSH, no .pem.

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
SERVER_TAG = "agrocast-server"          # on a capacity reservation: the server it is for


class CloudError(Exception):
    pass


@dataclass(frozen=True)
class Instance:
    instance_id: str
    state: str                    # pending / running / stopping / stopped / ... / missing
    public_ip: str = None
    instance_type: str = None
    zone: str = None              # availability zone, e.g. ap-south-1a


def make_clients(region):
    return (boto3.client("ec2", region_name=region, config=AWS_CONFIG),
            boto3.client("ssm", region_name=region, config=AWS_CONFIG))


def make_quotas(region):
    """Read-only: the account's limits (how many vCPUs of each kind may run at once)."""
    return boto3.client("service-quotas", region_name=region, config=AWS_CONFIG)


def make_cost_explorer():
    """Read-only: the AWS bill (Cost Explorer answers only in us-east-1, for every region)."""
    return boto3.client("ce", region_name="us-east-1", config=AWS_CONFIG)


def _wrap(fn, what):
    try:
        return fn()
    except (ClientError, BotoCoreError) as e:
        raise CloudError(f"{what}: {e}") from e


def client_tags(client_id, role):
    return [{"Key": MANAGED_TAG, "Value": "true"},
            {"Key": "agrocast-client", "Value": client_id},
            {"Key": "agrocast-role", "Value": role},
            {"Key": "Name", "Value": f"agrocast-{client_id}-{role}"}]


LIMIT_CACHE_S = 600.0                    # an account limit changes only when AWS raises it


class Fleet:
    def __init__(self, ec2, cache_s=5.0, clock=time.time, quotas=None):
        self.ec2 = ec2
        self.cache_s = cache_s
        self.clock = clock
        self.quotas = quotas             # Service Quotas client, or None: limits unknown
        self._cache = {}                 # instance_id -> (fetched_at, Instance)
        self._limits = {}                # quota code -> (fetched_at, vCPUs or None)
        self._reserved = None            # (fetched_at, {instance_id: reservation})
        self._lock = threading.Lock()

    def vcpu_limit(self, quota_code):
        """How many vCPUs of this kind the account may run at once; None if not known (no
        permission to read it, or AWS didn't answer). Asked at most every LIMIT_CACHE_S."""
        if self.quotas is None or not quota_code:
            return None
        now = self.clock()
        with self._lock:
            hit = self._limits.get(quota_code)
        if hit and now - hit[0] < LIMIT_CACHE_S:
            return hit[1]
        value = None
        try:
            try:
                value = self.quotas.get_service_quota(ServiceCode="ec2", QuotaCode=quota_code)["Quota"]["Value"]
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") != "NoSuchResourceException":
                    raise
                # never changed for this account: AWS's default applies
                value = self.quotas.get_aws_default_service_quota(ServiceCode="ec2",
                                                                  QuotaCode=quota_code)["Quota"]["Value"]
        except Exception:                # any trouble: not known (the page must never fail on it)
            value = None
        value = int(value) if isinstance(value, (int, float)) else None
        with self._lock:
            self._limits[quota_code] = (now, value)
        return value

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
                                                         inst.get("PublicIpAddress"), inst.get("InstanceType"),
                                                         inst.get("Placement", {}).get("AvailabilityZone"))
        return found

    # ---------------------------------------------------------------- capacity reservations
    # The only sure way to start a GPU server when AWS is short of them: AWS holds one machine
    # of the server's size in its zone from the moment the reservation is made until it is
    # cancelled, and bills it by the hour all that time (running or not; a running server uses
    # it, so it isn't billed twice). Made "open": the server uses it by itself at Start.
    def reservations(self):
        """{instance_id: {"id", "instance_type", "zone", "since"}} of the reservations central
        made (tagged with their server); {} when AWS can't say (the page must not fail)."""
        now = self.clock()
        with self._lock:
            hit = self._reserved
        if hit and now - hit[0] <= self.cache_s:
            return hit[1]
        found = {}
        try:
            r = self.ec2.describe_capacity_reservations(Filters=[
                {"Name": f"tag:{MANAGED_TAG}", "Values": ["true"]},
                {"Name": "state", "Values": ["active", "pending"]}])
            for cr in r.get("CapacityReservations", []):
                tags = {t["Key"]: t["Value"] for t in cr.get("Tags", [])}
                server = tags.get(SERVER_TAG)
                if server:
                    created = cr.get("CreateDate")
                    found[server] = {"id": cr["CapacityReservationId"], "instance_type": cr.get("InstanceType"),
                                     "zone": cr.get("AvailabilityZone"), "state": cr.get("State"),
                                     "since": created.timestamp() if hasattr(created, "timestamp") else None}
        except Exception:
            found = {}
        with self._lock:
            self._reserved = (now, found)
        return found

    def reserve(self, instance_id, client_id):
        """Hold one machine of this server's size in its zone; returns the reservation id."""
        inst = self.describe([instance_id])[instance_id]
        if not inst.instance_type or not inst.zone:
            raise CloudError(f"reserve for {instance_id}: its size or zone is not known")
        tags = [{"Key": MANAGED_TAG, "Value": "true"}, {"Key": "agrocast-client", "Value": client_id},
                {"Key": SERVER_TAG, "Value": instance_id}]
        r = _wrap(lambda: self.ec2.create_capacity_reservation(
            InstanceType=inst.instance_type, InstancePlatform="Linux/UNIX", AvailabilityZone=inst.zone,
            InstanceCount=1, InstanceMatchCriteria="open", EndDateType="unlimited",
            TagSpecifications=[{"ResourceType": "capacity-reservation", "Tags": tags}]),
            f"reserve {inst.instance_type} in {inst.zone}")
        with self._lock:
            self._reserved = None
        return r["CapacityReservation"]["CapacityReservationId"]

    def cancel_reservation(self, reservation_id):
        _wrap(lambda: self.ec2.cancel_capacity_reservation(CapacityReservationId=reservation_id),
              f"cancel reservation {reservation_id}")
        with self._lock:
            self._reserved = None

    def forget(self, instance_id):
        with self._lock:
            self._cache.pop(instance_id, None)

    def start(self, instance_id):
        _wrap(lambda: self.ec2.start_instances(InstanceIds=[instance_id]), f"start {instance_id}")
        self.forget(instance_id)

    def stop(self, instance_id):
        _wrap(lambda: self.ec2.stop_instances(InstanceIds=[instance_id]), f"stop {instance_id}")
        self.forget(instance_id)

    def resize(self, instance_id, instance_type):
        """Change a STOPPED server's size (AWS refuses while it runs). Its disk, IP setup and
        everything on it stay; only the machine it starts on changes."""
        _wrap(lambda: self.ec2.modify_instance_attribute(InstanceId=instance_id,
                                                         InstanceType={"Value": instance_type}),
              f"resize {instance_id}")
        self.forget(instance_id)

    def client_tag(self, instance_id):
        """The agrocast-client tag on a server ("" if none, None if the server doesn't exist)."""
        r = _wrap(lambda: self.ec2.describe_tags(Filters=[{"Name": "resource-id", "Values": [instance_id]}]),
                  f"tags of {instance_id}")
        tags = {t["Key"]: t["Value"] for t in r.get("Tags", [])}
        if not tags and self.describe([instance_id])[instance_id].state == "missing":
            return None
        return tags.get("agrocast-client", "")

    def terminate(self, instance_id):
        """Delete a server and its disk for good (only Agrocast-tagged ones, by IAM policy too)."""
        _wrap(lambda: self.ec2.terminate_instances(InstanceIds=[instance_id]), f"terminate {instance_id}")
        self.forget(instance_id)

    def tag_for_client(self, instance_id, client_id, role):
        _wrap(lambda: self.ec2.create_tags(Resources=[instance_id], Tags=client_tags(client_id, role)),
              f"tag {instance_id}")

    def launch(self, launch_template, instance_type, client_id, role):
        """A new server from the launch template (golden image, security group, IAM role
        and IMDSv2 all come from the template). Returns the instance id."""
        tags = client_tags(client_id, role)
        r = _wrap(lambda: self.ec2.run_instances(
            LaunchTemplate={"LaunchTemplateName": launch_template, "Version": "$Default"},
            InstanceType=instance_type, MinCount=1, MaxCount=1,
            TagSpecifications=[{"ResourceType": "instance", "Tags": tags},
                               {"ResourceType": "volume", "Tags": tags}]),
            f"launch {instance_type} from {launch_template}")
        return r["Instances"][0]["InstanceId"]


class Secrets:
    """Per-client secrets in Parameter Store: /agrocast/clients/<client>/<name>."""

    def __init__(self, ssm, prefix="/agrocast/clients"):
        self.ssm = ssm
        self.prefix = prefix.rstrip("/")
        self._cache = {}                 # values don't change unless rotated through here
        self._lock = threading.Lock()

    def parameter_name(self, client_id, name="api_key"):
        return f"{self.prefix}/{client_id}/{name}"

    def get(self, client_id, name):
        """The value, or None if not created yet. Cached after the first read, so a later
        Parameter Store outage doesn't affect discovery or the portal."""
        with self._lock:
            if (client_id, name) in self._cache:
                return self._cache[(client_id, name)]
        try:
            r = self.ssm.get_parameter(Name=self.parameter_name(client_id, name), WithDecryption=True)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "ParameterNotFound":
                return None
            raise CloudError(f"read {name}: {e}") from e
        except BotoCoreError as e:
            raise CloudError(f"read {name}: {e}") from e
        value = r["Parameter"]["Value"]
        with self._lock:
            self._cache[(client_id, name)] = value
        return value

    def ensure(self, client_id, name, make):
        value = self.get(client_id, name)
        if value:
            return value
        value = make()
        _wrap(lambda: self.ssm.put_parameter(Name=self.parameter_name(client_id, name), Value=value,
                                             Type="SecureString", Overwrite=False,
                                             Description=f"Agrocast {name} for {client_id}"),
              f"store {name}")
        with self._lock:
            self._cache[(client_id, name)] = value
        return value

    def put(self, client_id, name, value):
        """Store (or replace) a secret."""
        _wrap(lambda: self.ssm.put_parameter(Name=self.parameter_name(client_id, name), Value=value,
                                             Type="SecureString", Overwrite=True,
                                             Description=f"Agrocast {name} for {client_id}"),
              f"store {name}")
        with self._lock:
            self._cache[(client_id, name)] = value

    # the two secrets every client has
    def api_key(self, client_id):
        return self.get(client_id, "api_key")

    def ensure_api_key(self, client_id):
        return self.ensure(client_id, "api_key", security.new_api_key)

    def publish_password(self, client_id):
        return self.get(client_id, "publish_pass")

    def ensure_publish_password(self, client_id):
        return self.ensure(client_id, "publish_pass", security.new_publish_password)

    def delete_all(self, client_id):
        """Remove a client's secrets from Parameter Store (missing ones are fine)."""
        kinds = ("api_key", "publish_pass", "portal_password")
        names = [self.parameter_name(client_id, n) for n in kinds]
        _wrap(lambda: self.ssm.delete_parameters(Names=names), f"delete secrets of {client_id}")
        with self._lock:
            for n in kinds:
                self._cache.pop((client_id, n), None)


class Commands:
    """Shell scripts on edge servers through SSM Run Command, as root.

    Never put a secret in a script: command text is kept in SSM's history. Scripts get
    short-lived signed links to central instead, and fetch what they need themselves.
    """

    DOCUMENT = "AWS-RunShellScript"

    def __init__(self, ssm):
        self.ssm = ssm

    def online(self, instance_id):
        r = _wrap(lambda: self.ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]), "SSM status")
        info = r.get("InstanceInformationList", [])
        return bool(info) and info[0].get("PingStatus") == "Online"

    def run(self, instance_id, script, comment, timeout_s=900):
        r = _wrap(lambda: self.ssm.send_command(
            DocumentName=self.DOCUMENT, InstanceIds=[instance_id], Comment=comment[:100],
            Parameters={"commands": [script], "executionTimeout": [str(int(timeout_s))]},
            TimeoutSeconds=60), f"send command to {instance_id}")
        return r["Command"]["CommandId"]

    def result(self, command_id, instance_id):
        """{"status": Pending|InProgress|Success|Failed|..., "stdout", "stderr"}."""
        try:
            r = self.ssm.get_command_invocation(CommandId=command_id, InstanceId=instance_id)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "InvocationDoesNotExist":
                return {"status": "Pending", "stdout": "", "stderr": ""}
            raise CloudError(f"command result: {e}") from e
        except BotoCoreError as e:
            raise CloudError(f"command result: {e}") from e
        return {"status": r.get("Status", "Pending"), "stdout": r.get("StandardOutputContent", ""),
                "stderr": r.get("StandardErrorContent", "")}

    def run_and_wait(self, instance_id, script, comment, timeout_s=900, poll_s=3.0,
                     sleep=time.sleep, clock=time.time):
        command_id = self.run(instance_id, script, comment, timeout_s)
        deadline = clock() + timeout_s + 60
        while True:
            res = self.result(command_id, instance_id)
            if res["status"] not in ("Pending", "InProgress", "Delayed"):
                return res
            if clock() > deadline:
                return {**res, "status": "TimedOut"}
            sleep(poll_s)
