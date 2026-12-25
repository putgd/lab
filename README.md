# put.gd lab

The Kubernetes test lab for [put.gd](https://github.com/putgd/put.gd-desktop): six machines on one OS, running
builds and desktop tests as containers.

Two machines are installed: `lab72`, the k3s server, and `lab66`, the first worker. They run [the wall](wall/README.md),
an image registry and the first [desktop image](images/README.md), GNOME with put.gd. No put.gd build or test uses
the cluster yet. Start with [the plan](docs/plan.md).

This repository is public. Never commit a token, key, Terraform state file, kubeconfig or built USB image.
