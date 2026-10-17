# IAM role for edge servers: `agrocast-edge-role`

Edge servers need **only** the AWS-managed policy **AmazonSSMManagedInstanceCore**, so
the SSM agent can receive central's deploy/logs/restart commands.

They get **no** Parameter Store or EC2 permissions. Their API key and video password
come from central during a deploy, through a signed link that works for that one server
for 15 minutes. So a compromised client server can't read any other client's secrets.

Create it once: IAM → Roles → Create role → trusted entity "AWS service", use case
"EC2" → attach `AmazonSSMManagedInstanceCore` → name it `agrocast-edge-role`. Then pick
it as the IAM instance profile in both launch templates (see docs/SETUP.md).
