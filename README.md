# put.gd lab

The Kubernetes test lab for [put.gd](https://github.com/putgd/put.gd-desktop): six machines on one OS, running
builds and desktop tests as containers.

One machine is installed so far: `lab72`, the k3s server. There is no worker yet, so nothing runs on the cluster.
Start with [the plan](docs/plan.md).

This repository is public. Never commit a token, key, Terraform state file, kubeconfig or built USB image.
