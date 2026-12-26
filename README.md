# put.gd lab

The Kubernetes test lab for [put.gd](https://github.com/putgd/put.gd-desktop): six machines on one OS, running
builds and desktop tests as containers.

The k3s server, `lab72`, runs [the wall](wall/README.md), the [nightly controller](nightly/README.md)
and the [package publisher](jobs/signer/README.md). Workers `lab66`, `lab71` and `lab74` run builds and
[tests](tests/README.md) on fresh [desktops](images/README.md). The registry uses the SSD on `lab74`.
See [the plan](docs/plan.md) for the migration.

This repository is public. Never commit a token, key, Terraform state file, kubeconfig or built USB image.
