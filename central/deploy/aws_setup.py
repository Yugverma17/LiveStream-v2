"""One-time AWS setup for Agrocast, as a script instead of an hour of console clicking.

    python central/deploy/aws_setup.py              # DRY RUN: shows what exists and what it would create
    python central/deploy/aws_setup.py --apply      # creates what's missing (safe to run again)
    python central/deploy/aws_setup.py --apply --images      # also builds the two server images (~30 min)
    python central/deploy/aws_setup.py --apply --attach-central-to i-0abc...   # give the website machine its role
    python central/deploy/aws_setup.py --apply --central user  # website machine outside this AWS account:
                                                                # a limited IAM user instead (you make its key)

Needs AWS credentials with admin rights on THIS computer (run `aws configure` yourself, or
set AWS_PROFILE). It never deletes anything. Everything it makes is named agrocast-*.

Creates, in ap-south-1:
  1. IAM role + instance profile  agrocast-edge-role     (client servers: SSM agent only)
  2. IAM policy agrocast-central (central/iam-policy.json), given to central either as
       a role + profile  agrocast-central        (website machine in this account), or
       an IAM user       agrocast-central-user   (--central user: machine elsewhere; no key is made,
                                                  you create it in the console and put it on that machine)
  3. Security group               agrocast-edge          (1935, 5000, 8889 tcp; 8189 udp; no SSH)
  4. Server images (--images)     agrocast-edge-live, agrocast-edge-ai: a temporary instance is
                                  started, edge/boot/build-image.sh is run on it through SSM, an
                                  image is made from it, the temporary instance is terminated
  5. Launch templates             agrocast-edge-live, agrocast-edge-ai (what "Create server" uses)
"""

import argparse
import base64
import io
import json
import os
import sys
import tarfile
import time

import boto3
from botocore.exceptions import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BOOT = os.path.join(REPO, "edge", "boot")

EDGE_ROLE = "agrocast-edge-role"
CENTRAL = "agrocast-central"
CENTRAL_USER = "agrocast-central-user"
SG_NAME = "agrocast-edge"
PORTS = [("tcp", 1935, "OBS video in (RTMP)"), ("tcp", 5000, "control API"),
         ("tcp", 8889, "video signalling (WebRTC)"), ("udp", 8189, "video (WebRTC)")]
IMAGES = {
    "live": {"builder_type": "t3.medium", "disk_gb": 20,
             "base": {"owner": "099720109477",          # Canonical
                      "name": "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"}},
    "ai": {"builder_type": "g4dn.xlarge", "disk_gb": 100,
           "base": {"owner": "amazon",
                    "name": "Deep Learning OSS Nvidia Driver AMI GPU PyTorch * (Ubuntu 22.04) *"}},
}
EC2_TRUST = {"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}


class Setup:
    def __init__(self, session, apply, say=print, sleep=time.sleep, central="role"):
        self.central = central
        self.iam = session.client("iam")
        self.ec2 = session.client("ec2")
        self.ssm = session.client("ssm")
        self.apply, self.say, self.sleep = apply, say, sleep
        self.account = session.client("sts").get_caller_identity()["Account"]

    def _do(self, what):
        self.say(("  + creating " if self.apply else "  would create ") + what)
        return self.apply

    # ---------------------------------------------------------------- IAM
    def _role(self, name, policy_arns):
        try:
            self.iam.get_role(RoleName=name)
            self.say(f"  ok  role {name}")
        except ClientError:
            if not self._do(f"role {name}"):
                return
            self.iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(EC2_TRUST),
                                 Description="Agrocast", Tags=[{"Key": "agrocast-managed", "Value": "true"}])
        for arn in policy_arns:
            self.iam.attach_role_policy(RoleName=name, PolicyArn=arn)
        try:
            self.iam.get_instance_profile(InstanceProfileName=name)
        except ClientError:
            self.iam.create_instance_profile(InstanceProfileName=name)
            self.iam.add_role_to_instance_profile(InstanceProfileName=name, RoleName=name)
            self.sleep(10)                    # new profiles take a moment before EC2 accepts them

    def roles(self):
        self.say("IAM")
        self._role(EDGE_ROLE, ["arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"])
        arn = f"arn:aws:iam::{self.account}:policy/{CENTRAL}"
        try:
            pol = self.iam.get_policy(PolicyArn=arn)["Policy"]
            self._update_policy(arn, pol["DefaultVersionId"])
        except ClientError:
            if self._do(f"policy {CENTRAL} (from central/iam-policy.json)"):
                with open(os.path.join(REPO, "central", "iam-policy.json"), encoding="utf-8") as f:
                    self.iam.create_policy(PolicyName=CENTRAL, PolicyDocument=f.read(), Description="Agrocast central")
        if self.central == "role":
            self._role(CENTRAL, [arn])
        else:
            self._central_user(arn)

    def _update_policy(self, arn, current_version):
        """Bring the policy in line with central/iam-policy.json (a new default version)."""
        from urllib.parse import unquote
        with open(os.path.join(REPO, "central", "iam-policy.json"), encoding="utf-8") as f:
            wanted_text = f.read()
        doc = self.iam.get_policy_version(PolicyArn=arn, VersionId=current_version)["PolicyVersion"]["Document"]
        have = json.loads(unquote(doc)) if isinstance(doc, str) else doc
        if have == json.loads(wanted_text):
            self.say(f"  ok  policy {CENTRAL}")
            return
        if not self._do(f"new version of policy {CENTRAL} (central/iam-policy.json changed)"):
            return
        versions = self.iam.list_policy_versions(PolicyArn=arn)["Versions"]
        if len(versions) >= 5:                    # AWS keeps at most 5: drop the oldest old one
            oldest = min((v for v in versions if not v["IsDefaultVersion"]), key=lambda v: v["CreateDate"])
            self.iam.delete_policy_version(PolicyArn=arn, VersionId=oldest["VersionId"])
        self.iam.create_policy_version(PolicyArn=arn, PolicyDocument=wanted_text, SetAsDefault=True)

    def _central_user(self, policy_arn):
        try:
            self.iam.get_user(UserName=CENTRAL_USER)
            self.say(f"  ok  user {CENTRAL_USER}")
        except ClientError:
            if not self._do(f"user {CENTRAL_USER} with only the {CENTRAL} policy (no console login, no key yet)"):
                return
            self.iam.create_user(UserName=CENTRAL_USER, Tags=[{"Key": "agrocast-managed", "Value": "true"}])
        self.iam.attach_user_policy(UserName=CENTRAL_USER, PolicyArn=policy_arn)
        keys = self.iam.list_access_keys(UserName=CENTRAL_USER)["AccessKeyMetadata"]
        if not keys:
            self.say(f"  NEXT: in the IAM console open {CENTRAL_USER} > Security credentials > Create access key"
                     " (\"Application running outside AWS\") and put it on the website machine (docs/SETUP.md)")

    def attach_central(self, instance_id):
        self.say(f"Website machine {instance_id}")
        have = self.ec2.describe_iam_instance_profile_associations(
            Filters=[{"Name": "instance-id", "Values": [instance_id]}])["IamInstanceProfileAssociations"]
        if have:
            self.say(f"  it already has a role ({have[0]['IamInstanceProfile']['Arn']}); not changing it")
            return
        if self._do(f"role {CENTRAL} on {instance_id}"):
            self.ec2.associate_iam_instance_profile(IamInstanceProfile={"Name": CENTRAL}, InstanceId=instance_id)

    # ---------------------------------------------------------------- network
    def security_group(self):
        self.say("Security group")
        vpc = self.ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
        if not vpc:
            raise SystemExit("no default VPC in this region; create one (VPC console > Actions > Create default VPC)")
        found = self.ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [SG_NAME]},
                                                           {"Name": "vpc-id", "Values": [vpc[0]["VpcId"]]}])["SecurityGroups"]
        if found:
            self.say(f"  ok  {SG_NAME} ({found[0]['GroupId']})")
            return found[0]["GroupId"]
        if not self._do(f"{SG_NAME}: " + ", ".join(f"{p}/{proto}" for proto, p, _ in PORTS) + " open; no SSH"):
            return None
        gid = self.ec2.create_security_group(GroupName=SG_NAME, VpcId=vpc[0]["VpcId"],
                                             Description="Agrocast client servers")["GroupId"]
        self.ec2.authorize_security_group_ingress(GroupId=gid, IpPermissions=[
            {"IpProtocol": proto, "FromPort": p, "ToPort": p,
             "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": why}]} for proto, p, why in PORTS])
        return gid

    # ---------------------------------------------------------------- images
    def base_image(self, kind):
        spec = IMAGES[kind]["base"]
        imgs = self.ec2.describe_images(Owners=[spec["owner"]], Filters=[
            {"Name": "name", "Values": [spec["name"]]}, {"Name": "architecture", "Values": ["x86_64"]},
            {"Name": "state", "Values": ["available"]}])["Images"]
        if not imgs:
            raise SystemExit(f"no base image found for {kind} ({spec['name']})")
        return max(imgs, key=lambda i: i["CreationDate"])

    def our_image(self, kind):
        imgs = self.ec2.describe_images(Owners=["self"], Filters=[
            {"Name": "tag:agrocast-image", "Values": [kind]}, {"Name": "state", "Values": ["available", "pending"]}])["Images"]
        return max(imgs, key=lambda i: i["CreationDate"]) if imgs else None

    @staticmethod
    def build_command(kind):
        """The SSM command: unpack edge/boot (sent inline, ~4 KB) and run build-image.sh."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for rel in ["build-image.sh"] + [f"systemd/{n}" for n in sorted(os.listdir(os.path.join(BOOT, "systemd")))]:
                with open(os.path.join(BOOT, rel), "rb") as f:
                    data = f.read().replace(b"\r\n", b"\n")
                info = tarfile.TarInfo(f"boot/{rel}")
                info.size, info.mode = len(data), 0o755 if rel.endswith(".sh") else 0o644
                tar.addfile(info, io.BytesIO(data))
        payload = base64.b64encode(buf.getvalue()).decode()
        return (f"set -e\nmkdir -p /tmp/agrocast && cd /tmp/agrocast\n"
                f"echo '{payload}' | base64 -d | tar -xz\nbash boot/build-image.sh {kind}\necho AGROCAST-IMAGE-OK\n")

    def _wait(self, check, what, timeout_s, every_s=15):
        end = time.time() + timeout_s
        while not check():
            if time.time() > end:
                raise SystemExit(f"timed out waiting for {what}")
            self.sleep(every_s)

    def build_image(self, kind, sg):
        existing = self.our_image(kind)
        if existing:
            self.say(f"  ok  image agrocast-edge-{kind} ({existing['ImageId']})")
            return existing["ImageId"]
        base = self.base_image(kind)
        cfg = IMAGES[kind]
        if not self._do(f"image agrocast-edge-{kind} from {base['Name']} on a temporary {cfg['builder_type']} (~15 min)"):
            return None
        iid = self.ec2.run_instances(
            ImageId=base["ImageId"], InstanceType=cfg["builder_type"], MinCount=1, MaxCount=1,
            IamInstanceProfile={"Name": EDGE_ROLE}, SecurityGroupIds=[sg],
            MetadataOptions={"HttpTokens": "required"},
            BlockDeviceMappings=[{"DeviceName": base["RootDeviceName"],
                                  "Ebs": {"VolumeSize": cfg["disk_gb"], "VolumeType": "gp3"}}],
            TagSpecifications=[{"ResourceType": "instance", "Tags": [
                {"Key": "Name", "Value": f"agrocast-image-builder-{kind}"},
                {"Key": "agrocast-managed", "Value": "true"}]}])["Instances"][0]["InstanceId"]
        self.say(f"    builder {iid} started; waiting for it to reach SSM")
        self._wait(lambda: bool(self.ssm.describe_instance_information(
            Filters=[{"Key": "InstanceIds", "Values": [iid]}])["InstanceInformationList"]), "SSM", 900)
        cmd = self.ssm.send_command(InstanceIds=[iid], DocumentName="AWS-RunShellScript",
                                    Parameters={"commands": [self.build_command(kind)], "executionTimeout": ["3600"]},
                                    Comment=f"agrocast build image {kind}")["Command"]["CommandId"]
        self.say("    running build-image.sh on it (system packages, mediamtx, Python)...")
        result = {}

        def done():
            try:
                result.update(self.ssm.get_command_invocation(CommandId=cmd, InstanceId=iid))
            except ClientError:
                return False
            return result.get("Status") not in ("Pending", "InProgress", "Delayed")
        self._wait(done, "build-image.sh", 3600, every_s=20)
        if result.get("Status") != "Success" or "AGROCAST-IMAGE-OK" not in result.get("StandardOutputContent", ""):
            self.say(result.get("StandardOutputContent", "")[-3000:])
            self.say(result.get("StandardErrorContent", "")[-3000:])
            # left running on purpose, so the failure can be looked at (Session Manager)
            raise SystemExit(f"build-image.sh failed on {iid}; terminate it in the EC2 console when done looking")
        self.ec2.stop_instances(InstanceIds=[iid])
        self.ec2.get_waiter("instance_stopped").wait(InstanceIds=[iid])
        ami = self.ec2.create_image(InstanceId=iid, Name=f"agrocast-edge-{kind}-{time.strftime('%Y%m%d-%H%M')}",
                                    Description="Agrocast client server image",
                                    TagSpecifications=[{"ResourceType": "image", "Tags": [
                                        {"Key": "agrocast-image", "Value": kind}]}])["ImageId"]
        self.say(f"    image {ami} being saved...")
        self.ec2.get_waiter("image_available").wait(ImageIds=[ami], WaiterConfig={"Delay": 30, "MaxAttempts": 80})
        self.ec2.terminate_instances(InstanceIds=[iid])
        self.say(f"    done; builder {iid} terminated")
        return ami

    # ---------------------------------------------------------------- launch templates
    def launch_template(self, kind, ami, sg):
        name = f"agrocast-edge-{kind}"
        root = self.ec2.describe_images(ImageIds=[ami])["Images"][0].get("RootDeviceName", "/dev/sda1")
        data = {"ImageId": ami, "SecurityGroupIds": [sg], "IamInstanceProfile": {"Name": EDGE_ROLE},
                "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
                "BlockDeviceMappings": [{"DeviceName": root,
                                         "Ebs": {"VolumeSize": IMAGES[kind]["disk_gb"], "VolumeType": "gp3"}}]}
        try:
            lt = self.ec2.describe_launch_templates(LaunchTemplateNames=[name])["LaunchTemplates"][0]
        except ClientError:
            lt = None
        if lt:
            cur = self.ec2.describe_launch_template_versions(LaunchTemplateName=name, Versions=["$Default"])
            if cur["LaunchTemplateVersions"][0]["LaunchTemplateData"].get("ImageId") == ami:
                self.say(f"  ok  launch template {name} (uses {ami})")
                return
            if self._do(f"new version of {name} using {ami}"):
                v = self.ec2.create_launch_template_version(LaunchTemplateName=name, LaunchTemplateData=data)
                self.ec2.modify_launch_template(LaunchTemplateName=name,
                                                DefaultVersion=str(v["LaunchTemplateVersion"]["VersionNumber"]))
            return
        if self._do(f"launch template {name} using {ami}"):
            self.ec2.create_launch_template(LaunchTemplateName=name, LaunchTemplateData=data)

    def run(self, images=False, attach=None):
        self.say(f"AWS account {self.account}, region {self.ec2.meta.region_name}"
                 + ("" if self.apply else "   (DRY RUN: nothing is changed; add --apply)"))
        self.roles()
        if attach:
            self.attach_central(attach)
        sg = self.security_group()
        self.say("Server images and launch templates")
        for kind in ("live", "ai"):
            img = self.our_image(kind)
            ami = img["ImageId"] if img else None
            if images and sg:
                ami = self.build_image(kind, sg) or ami
            elif not img:
                self.say(f"  missing image agrocast-edge-{kind} (add --images to build it)")
            if ami and sg:
                self.launch_template(kind, ami, sg)
        self.say("Finished." if self.apply else "Dry run finished. Run again with --apply to make these changes.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--apply", action="store_true", help="make the changes (default: only show them)")
    p.add_argument("--images", action="store_true", help="also build the server images (~30 min, small cost)")
    p.add_argument("--attach-central-to", metavar="INSTANCE_ID", help="give this EC2 instance (website) central's role")
    p.add_argument("--central", choices=["role", "user"], default="role",
                   help="how central gets AWS access: role (website machine in this account) or user (elsewhere)")
    p.add_argument("--region", default="ap-south-1")
    p.add_argument("--profile", default=None)
    a = p.parse_args(argv)
    session = boto3.Session(profile_name=a.profile, region_name=a.region)
    try:
        Setup(session, a.apply, central=a.central).run(images=a.images, attach=a.attach_central_to)
    except ClientError as e:
        raise SystemExit(f"AWS refused: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
