"""Run only in the short-lived init container. The destination is a memory volume."""
import os
from pathlib import Path

import boto3

os.umask(0o077)
client = boto3.client('secretsmanager', region_name='us-east-2',
                      aws_access_key_id=Path('/reader/id').read_text(),
                      aws_secret_access_key=Path('/reader/secret').read_text())
key = client.get_secret_value(SecretId='putgd-lab/nightly-evidence', VersionStage='AWSCURRENT')['SecretBinary']
with Path('/publisher/key').open('xb') as stream:
    stream.write(key)
