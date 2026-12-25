# put.gd lab

The Kubernetes test lab for [put.gd](https://github.com/putgd/put.gd-desktop): six machines on one OS, running
builds and desktop tests as containers.

Three machines are installed: `lab72`, the k3s server, and the workers `lab66` and `lab71`. They run
[the wall](wall/README.md), an image registry, [desktops](images/README.md) and [tests](tests/README.md) on fresh ones.
See [the plan](docs/plan.md) for the migration and [the nightly](nightly/README.md) for running a release through the cluster.
The [package publisher](jobs/signer/README.md) is installed and suspended while d69 remains the only writer.

This repository is public. Never commit a token, key, Terraform state file, kubeconfig or built USB image.
