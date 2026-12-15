---
migration: none
audience:
  - operators
  - cloud-core-internal
---

# Cloud Core runtime tuning benchmarks

As part of [Cloud Core resource profile optimization], Core Operator reduced
garbage collection (GC) during startup and Control Plane reduced CPU time per
route read. Both kept their existing container limits.

The tables show the ranges reported in the linked pull requests. Each comparison
used one replica on Kubernetes node `node2`, a fixed image digest and two trials
per setting. Percentage changes compare the means of those trials.

## Core Operator JVM settings

[Core Operator PR #243] updated the `dev`, `dev-ha`, `prod` and `prod-nonha`
Helm profiles.

- Increasing the initial heap (`-Xms`) from 8 to 32 MiB gives the JVM more room
  for startup allocations. Changing this flag alone reduced startup collections
  in both dev and prod.
- Raising the JIT code cache limit (`-XX:ReservedCodeCacheSize`) from 20 to 32
  MiB reduced collections triggered by code cache pressure.
- Setting the initial metaspace GC threshold (`-XX:MetaspaceSize`) to 64 MiB
  across profiles raised it from 32 MiB in dev and lowered it from 128 MiB in
  prod. The higher dev threshold avoided a metadata-triggered startup
  collection. The metaspace cap stayed at 128 MiB.
- The profiles now select Serial GC explicitly (`-XX:+UseSerialGC`) and drop the
  Parallel GC sizing options. The previous prod profile already used Serial GC
  on the single-CPU test pod.

The maximum heap stayed at 64 MiB in dev and 96 MiB in prod. The corresponding
container memory limits stayed at 256 and 380 MiB.

### Production profile results

[The Core Operator benchmark](extra/bench-core-operator.py) runs with a limit of
1 CPU and 380 MiB. After the pod becomes ready, eight parallel writers update
100 synthetic Mesh resources through the Kubernetes API. Each update requests a
no-op route deletion.

| Metric | Previous JVM settings | Tuned JVM settings |
| --- | ---: | ---: |
| Startup GC pauses | 53–56 | 36–37 |
| Full collections during startup | 7–8 | 3 |
| Total startup GC pause time | 558–625 ms | 342–384 ms |
| Time to reconcile all 100 resources | 4.40–6.41 s | 3.79–5.17 s |
| Peak container memory | 194–196 MiB | 194–202 MiB |

Mean startup GC pause time fell by **39%**. Pods still took about 23 seconds to
become ready. Batch completion times overlapped, so these trials do not
establish a consistent reconciliation speedup.

## Control Plane Go settings

[Control Plane PR #502] raised the Helm default for `GOGC` from `20` to `100`.
The higher target lets the Go heap grow further between collections. The runtime
spends less CPU time collecting garbage at the cost of higher peak memory use.

### Route-read results

[The Control Plane benchmark](extra/bench-control-plane.py) runs with a limit of
2 CPUs and 256 MiB. Eight clients warm up the v3 route-read endpoint for 6
seconds. Then 16 clients send reads for 20 seconds, followed by eight sequential
Mesh route updates.

| Metric | `GOGC=20` | `GOGC=100` |
| --- | ---: | ---: |
| Route reads per second | 3,189–3,308 | 5,013–5,027 |
| Route-read p95 latency | 9.60–9.96 ms | 6.96–7.04 ms |
| CPU time per read | 0.597–0.620 ms | 0.323–0.329 ms |
| GC cycles during reads | 4,000–4,087 | 834–858 |
| Peak container memory across reads and updates | 29–30 MiB | 43–44 MiB |

Mean throughput rose by **55%** and CPU time per read fell by **46%**. Peak
memory increased by about 14 MiB. All four trials completed without HTTP errors
or out-of-memory events. Median Mesh reconciliation stayed near 1.2 seconds.

A separate in-cluster rerun with the linked script showed a smaller throughput
gain. Mean throughput rose from 6,404 to 6,814 reads/s (6%), while p95 latency
rose from 4.86–4.91 to 5.72–5.74 ms. CPU time per read still fell, from
0.280–0.314 to 0.183 ms. These single-replica tests used one virtual service and
did not measure large route inventories, high availability or end-to-end xDS
propagation.

## Reproduce the benchmarks

Each script starts a fresh pod for each trial in baseline → tuned → tuned →
baseline order. By default, the Control Plane script uses a `python:3.13-alpine`
load pod to send requests directly to the target pod IP.

Run the examples from `doc/lts/27.1` with Python 3 and `kubectl`. Replace the
context, namespace, and node with values for a dedicated Cloud Core test
namespace with one replica and no HPA for each target deployment. The target
containers need cgroup v2 metrics, including `memory.peak`. Control Plane uses
the `mesh-test-routes` fixture by default. Use `--mesh` to select an existing
fixture or `--create-fixture` to create one for the run.

```sh
python3 extra/bench-core-operator.py --context default \
  -n qubership-bench-dec07 --node node2 \
  > core-operator.jsonl
python3 extra/bench-control-plane.py --context default \
  -n qubership-bench-dec07 --node node2 \
  > control-plane.jsonl
python3 extra/bench-control-plane.py --context default \
  -n qubership-bench-dec07 --node node2 --local-client \
  > control-plane-mac.jsonl
```

Run the commands sequentially. The third command sends traffic through a local
port-forward, so its throughput includes forwarding overhead. The scripts
restart the target deployment, restore the original settings on exit, and remove
temporary resources.

[Cloud Core resource profile optimization]: https://github.com/Netcracker/qubership-core-infra/issues/470
[Core Operator PR #243]: https://github.com/Netcracker/qubership-core-core-operator/pull/243
[Control Plane PR #502]: https://github.com/Netcracker/qubership-core-control-plane/pull/502
