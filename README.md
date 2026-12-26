# put.gd Kubernetes lab

[Check a bug fix](docs/bug-checks.md) to build a branch, run unit or desktop tests and compare private pictures. [Choose a workload](docs/workloads.md) to see which checks have run. See [fixture checks](docs/fixture-checks.md) for specific workloads.

This repository owns Kubernetes operations, the [desktop images](images/README.md), [registry and cluster](terraform/cluster), [wall](wall/README.md), [nightly controller](nightly/README.md) and [package publisher](jobs/signer/README.md).

| Repository | What belongs there |
| --- | --- |
| [put.gd-desktop](https://github.com/putgd/put.gd-desktop) | The app, product tests, UI catalog and product documentation |
| [test-harness](https://github.com/putgd/test-harness) | Desktop recipes, fixtures, map code and testing instructions |
| [put.gd-evidence](https://github.com/putgd/put.gd-evidence) | Verified public results and selected synthetic pictures |

Keep all credentials, private pictures, infrastructure state and machine-specific connection details outside this public repository.
