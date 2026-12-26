"""Offline contracts for the daily cut. Read source only, without contacting the cluster."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLUSTER = ROOT / 'terraform/cluster'


def source(name):
    lines = (CLUSTER / name).read_text().splitlines()
    return '\n'.join(line.partition('#')[0].rstrip() for line in lines)


def block(text, header):
    """Extract a multiline block by its matching indentation, ignoring alignment."""
    match = re.search(r'^([ ]*)' + re.escape(header) + r' \{\n(.*?)^\1\}$', text, re.M | re.S)
    if not match:
        raise AssertionError(f'Missing block: {header}')
    return ' '.join(match[2].split())


CUT = source('daily-cut.tf')
NIGHTLY = source('nightly.tf')
MATRIX = source('matrix.tf')
JOB = block(CUT, 'resource "kubernetes_cron_job_v1" "daily_cut"')
NAMESPACE = 'namespace = kubernetes_namespace_v1.nightly.metadata[0].name'


class DailyCutConfig(unittest.TestCase):
    def test_only_opted_in_desktop_nightly_waits_for_the_cut(self):
        flag = block(CUT, 'variable "enable_daily_cut"')
        self.assertIn('type = bool default = false', flag)
        self.assertIn('suspend = !var.enable_daily_cut', JOB)
        desktop = block(NIGHTLY, 'container')
        self.assertIn('name = "nightly"', desktop)
        self.assertIn('dynamic "env" { for_each = var.enable_daily_cut ? [1] : [] '
                      'content { name = "WAIT_FOR_DAILY_CUT" value = "yes" } }', desktop)
        self.assertEqual(NIGHTLY.count('WAIT_FOR_DAILY_CUT'), 1)
        self.assertIn('schedule = "30 12 * * *" suspend = false', ' '.join(NIGHTLY.split()))
        self.assertNotRegex(MATRIX, r'WAIT_FOR_DAILY_CUT|enable_daily_cut|nightly_pod\.container\[0\]\.env')
        self.assertNotRegex(NIGHTLY + MATRIX, r'DISPATCH_TOKEN|daily-cut-github')

    def test_desktop_can_read_only_the_cut_schedule(self):
        role = block(CUT, 'resource "kubernetes_role_v1" "cut_reader"')
        binding = block(CUT, 'resource "kubernetes_role_binding_v1" "cut_reader"')
        for item in (role, binding):
            self.assertIn('count = var.enable_daily_cut ? 1 : 0 ', item)
            self.assertIn(NAMESPACE, item)
        self.assertEqual(role.count('rule {'), 1)
        self.assertIn('rule { api_groups = ["batch"] resources = ["cronjobs"] '
                      'resource_names = ["daily-cut"] verbs = ["get"] }', role)
        self.assertIn('name = kubernetes_service_account_v1.nightly.metadata[0].name', binding)

    def test_schedule_and_bounds(self):
        self.assertIn('metadata { name = "daily-cut" ' + NAMESPACE + ' }', JOB)
        for setting in ('schedule = "45 11 * * *"', 'timezone = "Etc/UTC"', 'concurrency_policy = "Forbid"',
                        'starting_deadline_seconds = 300', 'backoff_limit = 0', 'active_deadline_seconds = 7200',
                        'restart_policy = "Never"'):
            self.assertIn(setting + ' ', JOB)

    def test_only_the_pinned_script_is_mounted(self):
        config = block(CUT, 'resource "kubernetes_config_map_v1" "daily_cut"')
        self.assertIn('daily_cut_script = file("${path.module}/../../nightly/daily_cut.py")', block(CUT, 'locals'))
        self.assertTrue((ROOT / 'nightly/daily_cut.py').is_file())
        self.assertIn('name = "daily-cut-${substr(sha256(local.daily_cut_script), 0, 16)}"', config)
        self.assertIn(NAMESPACE, config)
        self.assertIn('immutable = true data = { "daily_cut.py" = local.daily_cut_script }', config)
        self.assertIn('create_before_destroy = true', config)
        self.assertEqual(JOB.count('volume {'), 1)
        self.assertEqual(JOB.count('volume_mount {'), 1)
        self.assertIn('volume { name = "runner" config_map { name = kubernetes_config_map_v1.daily_cut.metadata[0].name } }', JOB)
        self.assertIn('volume_mount { name = "runner" mount_path = "/runner" read_only = true }', JOB)
        self.assertIn('image = local.nightly_pod.container[0].image', JOB)
        self.assertIn('command = ["python3", "-I", "-B", "/runner/daily_cut.py"]', JOB)

    def test_restricted_pod_and_single_optional_credential(self):
        self.assertEqual(JOB.count('container {'), 1)
        self.assertEqual(JOB.count('env {'), 1)
        self.assertIn('env { name = "DISPATCH_TOKEN" value_from { secret_key_ref { '
                      'name = "daily-cut-github" key = "token" optional = true } } }', JOB)
        self.assertNotRegex(JOB, r'GH_TOKEN|GITHUB_TOKEN|env_from|dynamic |service_account_name|privileged = true')
        for setting in ('automount_service_account_token = false', 'run_as_non_root = true', 'run_as_user = 1000',
                        'seccomp_profile { type = "RuntimeDefault" }', 'allow_privilege_escalation = false',
                        'capabilities { drop = ["ALL"] }'):
            self.assertIn(setting + ' ', JOB)

    def test_dispatch_secret_uses_a_separate_store_only_when_enabled(self):
        secret = block(CUT, 'resource "kubernetes_manifest" "daily_cut_github"')
        self.assertIn('count = var.enable_daily_cut ? 1 : 0 ', secret)
        self.assertIn('apiVersion = "external-secrets.io/v1" kind = "ExternalSecret"', secret)
        self.assertIn('metadata = { name = "daily-cut-github" ' + NAMESPACE + ' }', secret)
        self.assertIn('secretStoreRef = { kind = "SecretStore", name = "daily-cut-github" }', secret)
        self.assertIn('target = { name = "daily-cut-github", creationPolicy = "Owner" }', secret)
        self.assertIn('data = [{ secretKey = "token" remoteRef = { key = "putgd-lab/daily-cut-github", '
                      'property = "token" } }]', secret)
        self.assertNotRegex(CUT, r'test-logins|"github-token"|aws_iam|kubernetes_secret_v1|ClusterSecretStore')


if __name__ == '__main__':
    unittest.main()
