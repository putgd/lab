// The build machines that are not in the cluster yet. One SSH connection to each carries its health
// numbers, and every VNC stream to its desktop or to a VM on it. collector.py runs at the other end.
import { spawn } from 'node:child_process';
import { rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import readline from 'node:readline';

const HISTORY = 300; // samples: ten minutes at one every two seconds

export class Builder {
  state = 'connecting';
  last = null;
  data = null;
  history = [];

  constructor({ id, name, host, user, vnc }, { key, knownHosts, sockets }) {
    Object.assign(this, { id, name, host, vnc, socket: `${sockets}/ssh-${id}` });
    this.options = ['-T', '-S', this.socket, '-i', key, '-l', user, '-o', `UserKnownHostsFile=${knownHosts}`,
      ...['BatchMode=yes', 'IdentitiesOnly=yes', 'StrictHostKeyChecking=yes', 'ConnectTimeout=4',
        'ServerAliveInterval=5', 'ServerAliveCountMax=2'].flatMap(option => ['-o', option])];
  }

  start() {
    rmSync(this.socket, { force: true });
    const ssh = spawn('ssh', ['-M', ...this.options, this.host], { stdio: ['ignore', 'pipe', 'inherit'] });
    ssh.on('error', error => console.error(`${this.id}: ${error.message}`));
    readline.createInterface({ input: ssh.stdout }).on('line', line => {
      let data;
      try { data = JSON.parse(line); } catch { return; }
      this.data = data;
      this.last = Date.now() / 1000;
      this.state = 'live';
      this.history.push([data.ts, data.cpu.percent, Math.round(1000 * data.memory.used / data.memory.total) / 10]);
      if (this.history.length > HISTORY) this.history.shift();
    });
    ssh.on('close', () => {
      this.state = 'unreachable';
      setTimeout(() => this.start(), 5000);
    });
  }

  // A byte stream to a VNC port on that machine's own loopback address.
  open(port) {
    return spawn('ssh', [...this.options, '-W', `127.0.0.1:${port}`, this.host], { stdio: ['pipe', 'pipe', 'ignore'] });
  }

  machines() {
    const make = (key, machine, port) => ({
      id: createHash('sha256').update(`builder:${this.id}:${key}`).digest('hex').slice(0, 20),
      group: null, head: null, ...machine, endpoint: this.state === 'live' ? { builder: this, port } : null,
    });
    const found = [make('desktop', { name: this.name, type: 'physical', detail: `${this.id} · ${this.host}` }, this.vnc)];
    if (this.state !== 'live') return found;
    for (const vm of this.data.vms) {
      for (const { head, port } of vm.heads ?? []) {
        found.push(make(`${vm.pid}:${vm.start}:${port}`, {
          name: vm.profile ? `${vm.profile} (${vm.name})` : vm.name, type: 'vm', detail: `VM on ${this.id} · PID ${vm.pid}`,
          ...(vm.heads.length > 1 ? { group: `${this.id}:${vm.pid}:${vm.start}`, head } : null),
        }, port));
      }
    }
    return found;
  }

  health() {
    const stale = this.state === 'live' && Date.now() / 1000 - this.last > 10;
    return {
      id: `builder/${this.id}`, label: this.id, kind: 'builder', address: this.host, state: stale ? 'stale' : this.state,
      last: this.last, data: this.data,
      history: { t: this.history.map(h => h[0]), cpu: this.history.map(h => h[1]), mem: this.history.map(h => h[2]) },
    };
  }
}
