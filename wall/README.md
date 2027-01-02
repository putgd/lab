# The wall

Live desktops, machine health and cluster state on one site: port 30080 of any cluster machine. It is plain
HTTP for the lab's own network. Get the password with:

```sh
kubectl --context lab -n wall get secret wall -o jsonpath='{.data.password}' | base64 -d; echo
```

| Page | Shows |
| --- | --- |
| Desktops | a one-line cluster summary and every VNC screen in the lab: test pods, the old build machines, and the VMs running on those |
| Health | CPU, memory and disk of each machine, with ten minutes of history |
| Cluster | machines, pods, what they use, and recent warnings |
| Images | the lab registry's images and tags, their on-disk size, where they run now, and 30-day test run history |

It only reads the cluster and registry and can't change them. Finished test runs in `runs` are remembered in a small
1 GiB volume (`runs.jsonl`, trimmed to 90 days) because Kubernetes deletes finished test pods after an hour. Desktops
are view only until someone turns control on.

## Put a pod on the wall

Give a container a port named `vnc`. The pod appears within a few seconds of starting and leaves when it ends.

```yaml
metadata:
  annotations:
    lab.put.gd/name: GNOME 51 on Fedora 45 # optional; the pod's name otherwise
spec:
  containers:
    - name: desktop
      ports:
        - name: vnc
          containerPort: 5900
```

For several screens, name the ports `vnc-1`, `vnc-2` and so on. They share one card. The VNC server has to listen on the
pod's address, not only on `127.0.0.1`, and must not ask for a password.

Desktop pods that add monitors at runtime may also serve a `screens` list on port `5909` (`/screens.json`, ports `5900`–`5905` with logical `x`, `y`, `width`, `height`, `scale`, `rotation`); the wall draws those screens at their real positions on one card and leaves single-screen pods unchanged. Set `LAB_WALL_SCREENS=0` in a session to disable `lab-wall-screens` during timed runs.

## The old build machines

They are listed in [cluster.auto.tfvars](../terraform/cluster/cluster.auto.tfvars). The wall reaches them with its own
SSH key, which can only run the health script there and connect to VNC ports 5900-5999. To add one, run this from
the repository:

```sh
ssh MACHINE 'mkdir -p ~/.local/share/lab-wall && cat > ~/.local/share/lab-wall/collector.py' < wall/collector.py
terraform -chdir=terraform/cluster output -raw wall_authorized_key | ssh MACHINE 'cat >> ~/.ssh/authorized_keys'
```

Once a machine joins the cluster, take it out of the list.

## Change it

Commit the change, run `images/build.sh wall`, put the printed version in `cluster.auto.tfvars`, and apply
`terraform/cluster`. The image is built and tested on `lab66` and stored in the lab's own registry.
