# Node branch review

Review base `node/dev` at `7d74859`. The [review standard](../CONTRIBUTING.md) defines
the target design. This review covers committed branch tips and selected behavior.
Production snapshots, stashes and private deployment data stay outside integration.

## Findings

**P1 · Preserve all routing assignments.** In [OutboundService](../services/node/src/domain/outbound_service.py)
lines 67, 109 and 139, lookup stops at the first matching rule. With a port rule
followed by a user rule for the same outbound, deletion succeeded and removed both
rules. Removing the assigned user separately returned successfully but left the
assignment intact. Both outcomes reproduced with temporary files on `7d74859`
and `7e85d4f`. Adding users also rebuilds rules from the first match. Check every
reference before deletion and preserve unrelated selectors when editing membership.
Test both rule orders and reopen the saved file to verify the result.

**P1 · Keep private subscription paths out of logs.** Local HTTP tests on both
trees logged the full subscription path. [Request logging](../services/node/src/main.py)
includes the path in messages and structured fields. The [subscription handler](../services/node/src/api/routers/sub.py)
also logs identifiers on the review base. Use route templates, cover error and
access logs, and assert that a synthetic subscriber identifier never appears.

**P1 · Scope API configuration to its owner.** Rendering [Compose](../deploy/docker-compose.yml)
with a placeholder showed that all four services received the API secret. Scope
each service to its required variables and verify the resulting service environments
with synthetic data. Check installation, certificate renewal and updates before rollout.

**P1 · Preserve independent backups during migration.** The layout branch at
`7e85d4f` uses a timestamp and opens the destination for writing in
`services/node/src/store/configuration.py`. Two saves with a fixed clock returned
the same backup path. Retain the [exclusive file creation](../services/node/src/adapters/singbox_file_store.py)
from dev and verify that both snapshots restore independently.

**P2 · Align verification with the checkout.** Pipeline's node adapter expects
`services/node`, which is absent on dev. It also names
`tests/contract/transport_stability_contract.py`, absent from `7e85d4f`.
Resolve the scenario mapping before using a stage result as merge evidence.
The layout branch's service README still describes the old packages.

## Branch inventory

Matching local and remote tips share an entry. Local-only work is marked.
The production branch families below use wildcards for the snapshot component.

### Integration and shared history

- `dev` / `node/dev` · `7d74859` includes the RU reconciliation, distinct
  backup files, idempotent user requests and the service contract suite.
- `node/main` · `485b7f0` has five merge-only commits outside dev. No unique
  non-merge commits were found. Local `main`, `zeron/swift-lynx` and
  `zeron/update` point to the earlier image build baseline `e427f65`.
- `codex/node-review-cleanup` and local `codex/sdk-managed-interconnect` ·
  `ac0e53f` is shared history. It includes managed install/update, SSH checks,
  low-port runtimes, protocol publication, VLESS Reality, HY2, Shadowsocks,
  Xray, reverse transport, outbound assignments, authenticated interconnect,
  subscription routing, probes, rollback and shallow-ref switching.
- Local `codex/hy2-udp443` · `f7f5b23` covers legacy UDP port migration,
  published protocol selection and private probe candidates. All four patches
  have equivalents in dev according to `git cherry`.
- `acceptance-test` · `95bd3ed` permits partial readiness before firewall
  setup. Keep the final full health check in the current installer.

### Independent work

- `feature/amnezia-export` · `29ec7bf` adds a user endpoint and compressed
  Amnezia Xray VLESS Reality profile. Validate missing UUIDs, publication policy
  and real client import before porting. This branch does not implement AmneziaWG.
- `feature/reconcile-node-runtime` · `de4a04f` adds application-owned services,
  traffic checkpoints, partial Xray hot-update recovery, authenticated
  interconnect preparation and rollback, resource and transport checks, runtime
  overlays and custom Xray build inputs. Included in the layout branch.
- `feature/repository-layout` and local `zeron/project-code-review-setup` ·
  `7e85d4f` move builds, templates, tests, Compose and operator tooling, split
  application layers and simplify outbound changes. From `ac0e53f`, layout has
  13 unique commits and dev has five. Reconcile dev fixes, SDK paths and Pipeline
  before migration. This tree still uses horizontal layers.

### Local infrastructure work

`feature/node-infra-review` · `aa6b830` already combines the five branches
below on the review base. Integrate each change once.

- `feature/node-log-rotation` · `7a1fe26` caps JSON logs at three 20 MB files
  per service, including interconnect. Both Compose models rendered correctly.
- `feature/node-tls-renewal` · `cf233e9` reloads certificate pairs on new
  connections and adjusts Certbot key permissions. Local TLS rotation passed.
  Container permissions and the actual renewal cycle remain unverified.
- `feature/probe-resilience` · `3c68885` bounds retries, reports fetch errors
  and isolates candidate probes. Six offline tests passed.
- `feature/route-quality` · `4f2ca19` measures complete 1 MB transfers, peer
  latency and rolling history across four paths. Four tests passed. The host
  supplies the external observer module.
- `feature/udp-drop-accounting` · `3e3527f` tracks socket drop deltas per port
  and kernel receive-buffer counters. Two fixture tests passed.

### Production reconciliation

- `baseline/prod-*-{ru,duck,ge,sw}` · `bc129fc`, `011708b`, `18a6d3c`,
  `320437b` respectively. These are captured source snapshots. Compare individual
  behaviors before porting any differences.
- `feature/sync-production-*` · unsuffixed `47e042c` is already merged. It
  includes RU runtime control, SOCKS rendering, TUIC, traffic tracking,
  subscription changes, backup and no-op fixes.
- Duck suffix · `02bda21` covers Xray SOCKS rendering and file storage.
- GE suffix · `f8bc3b1` covers Xray control, runtime dependencies, subscription
  and outbound changes.
- SW suffix · `d57fce0` covers Xray control, TUIC runtime, links and traffic.
  The three suffixed branches diverged from the shared base. Their smaller
  snapshots do not establish parity with the RU implementation.

## Verification scope

On the dev base, Ruff lint and formatting, basedpyright, six service tests and
the loopback HTTP subscription scenario passed. The layout HTTP scenario also
passed in isolation. The infrastructure checks above used a separate archive
of the combined tip. Docker Engine was unavailable. Container acceptance,
WAN behavior, client import and live host operations remain unverified.

`feature/review` carries this inventory and the review standard into dev.
Runtime changes and branch merges are outside this documentation update.
