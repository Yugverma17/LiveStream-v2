"""central/deploy/aws_setup.py against simulated AWS (moto)."""

import base64
import importlib.util
import io
import os
import re
import tarfile

import boto3
import pytest
from moto import mock_aws

from central.settings import REPO_ROOT

spec = importlib.util.spec_from_file_location("aws_setup", os.path.join(REPO_ROOT, "central", "deploy", "aws_setup.py"))
aws_setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aws_setup)


@pytest.fixture
def session(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "ap-south-1",
                 "MOTO_IAM_LOAD_MANAGED_POLICIES": "true"}.items():   # AWS's built-in policies
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield boto3.Session(region_name="ap-south-1")


def run(session, apply):
    lines = []
    aws_setup.Setup(session, apply, say=lines.append, sleep=lambda s: None).run()
    return "\n".join(lines)


def test_dry_run_changes_nothing(session):
    out = run(session, apply=False)
    assert "DRY RUN" in out and "would create role agrocast-edge-role" in out
    iam = session.client("iam")
    assert not [r for r in iam.list_roles()["Roles"] if r["RoleName"].startswith("agrocast")]
    assert not session.client("ec2").describe_security_groups(
        Filters=[{"Name": "group-name", "Values": ["agrocast-edge"]}])["SecurityGroups"]


def test_apply_creates_roles_policy_and_firewall_then_is_idempotent(session):
    out = run(session, apply=True)
    iam, ec2 = session.client("iam"), session.client("ec2")
    edge = iam.list_attached_role_policies(RoleName="agrocast-edge-role")["AttachedPolicies"]
    assert [p["PolicyName"] for p in edge] == ["AmazonSSMManagedInstanceCore"]
    central = iam.list_attached_role_policies(RoleName="agrocast-central")["AttachedPolicies"]
    assert [p["PolicyName"] for p in central] == ["agrocast-central"]
    assert iam.get_instance_profile(InstanceProfileName="agrocast-edge-role")["InstanceProfile"]["Roles"]
    sg = ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": ["agrocast-edge"]}])["SecurityGroups"][0]
    ports = sorted((p["IpProtocol"], p["FromPort"]) for p in sg["IpPermissions"])
    assert ports == [("tcp", 1935), ("tcp", 5000), ("tcp", 8889), ("udp", 8189)]          # no SSH
    assert "missing image agrocast-edge-live" in out
    again = run(session, apply=True)
    assert "creating" not in again and "ok  role agrocast-edge-role" in again and "ok  agrocast-edge" in again


def test_changed_policy_file_updates_the_policy(session, monkeypatch, tmp_path):
    run(session, apply=True)
    iam = session.client("iam")
    arn = [p["Arn"] for p in iam.list_policies(Scope="Local")["Policies"] if p["PolicyName"] == "agrocast-central"][0]
    assert "ok  policy agrocast-central" in run(session, apply=True)
    # simulate an older policy in AWS: version 2 without terminate
    import json as _json
    old = _json.loads(open(os.path.join(REPO_ROOT, "central", "iam-policy.json")).read())
    old["Statement"] = [s for s in old["Statement"] if s["Sid"] != "DeleteOnlyAgrocastServers"]
    iam.create_policy_version(PolicyArn=arn, PolicyDocument=_json.dumps(old), SetAsDefault=True)
    out = run(session, apply=True)
    assert "creating new version of policy agrocast-central" in out
    default = iam.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    doc = iam.get_policy_version(PolicyArn=arn, VersionId=default)["PolicyVersion"]["Document"]
    assert "ec2:TerminateInstances" in (doc if isinstance(doc, str) else _json.dumps(doc))


def test_central_as_a_limited_user_without_a_key(session):
    lines = []
    aws_setup.Setup(session, True, say=lines.append, sleep=lambda s: None, central="user").run()
    iam = session.client("iam")
    pols = iam.list_attached_user_policies(UserName="agrocast-central-user")["AttachedPolicies"]
    assert [p["PolicyName"] for p in pols] == ["agrocast-central"]
    assert iam.list_access_keys(UserName="agrocast-central-user")["AccessKeyMetadata"] == []   # you make the key
    assert not [r for r in iam.list_roles()["Roles"] if r["RoleName"] == "agrocast-central"]
    assert any("NEXT:" in l for l in lines)


def test_launch_templates_follow_the_newest_image(session):
    run(session, apply=True)
    ec2 = session.client("ec2")
    inst = ec2.run_instances(ImageId="ami-12c6146b", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    for kind in ("live", "ai"):
        ec2.create_image(InstanceId=inst, Name=f"agrocast-edge-{kind}-1",
                         TagSpecifications=[{"ResourceType": "image", "Tags": [{"Key": "agrocast-image", "Value": kind}]}])
    out = run(session, apply=True)
    assert "creating launch template agrocast-edge-live" in out and "creating launch template agrocast-edge-ai" in out
    data = ec2.describe_launch_template_versions(LaunchTemplateName="agrocast-edge-ai", Versions=["$Default"])[
        "LaunchTemplateVersions"][0]["LaunchTemplateData"]
    assert data["IamInstanceProfile"]["Name"] == "agrocast-edge-role"
    assert data["MetadataOptions"]["HttpTokens"] == "required"
    assert data["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == 100
    assert "ok  launch template agrocast-edge-ai" in run(session, apply=True)


def test_image_build_command_carries_the_build_script_and_units():
    cmd = aws_setup.Setup.build_command("ai")
    payload = re.search(r"echo '([A-Za-z0-9+/=]+)' \| base64 -d", cmd).group(1)
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(payload)), mode="r:gz") as tar:
        names = sorted(tar.getnames())
        script = tar.extractfile("boot/build-image.sh").read()
    assert "boot/build-image.sh" in names and "boot/systemd/agrocast-api.service" in names
    assert b"\r\n" not in script
    assert cmd.strip().endswith("echo AGROCAST-IMAGE-OK") and "bash boot/build-image.sh ai" in cmd
    assert len(cmd) < 20000                 # well inside SSM's command size limit
