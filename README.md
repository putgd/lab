# put.gd lab

The Kubernetes test lab for [put.gd](https://github.com/putgd/put.gd-desktop): six machines on one OS, running
builds and desktop tests as containers.

Two machines are installed: `lab72`, the k3s server, and `lab66`, the first worker. It runs [the wall](wall/README.md) and
an image registry; no put.gd build or test uses it yet. Start with [the plan](docs/plan.md).

This repository is public. Never commit a token, key, Terraform state file, kubeconfig or built USB image.
