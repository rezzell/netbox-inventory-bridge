# Optional centralized hardware writes (proposed)

This is a proposed contract, not a shipped feature. Direct hardware writes remain the default; centralized writes require explicit opt-in. Runtime, chart, schema, version, release and deployment changes are outside this planning change. The outstanding user decision is **whether unaccepted agent observations must survive Pod replacement**. The alternatives below preserve that question; silence does not select one. Other details are concrete engineering proposals to validate during implementation, not additional approval requests.

## Baseline and scope

Observed at `6a4d62f7d64bbe4c84eece71f29e3a552bf3e9c4`: the agent collects and reconciles hardware directly; its dry-run is offline. The companion reconciles lifecycle and optionally placement with Nodes get/list/watch, one replica and Recreate. There is no ingest endpoint, queue or distributed fence. Existing serial, explicit Device mapping, ownership, ETag and ambiguous-write recovery protections must survive reuse of the hardware reconciler. Reconciliation can partially update multiple NetBox objects.

Centralized mode sends complete observations to the companion, which owns all NetBox writes. No Kafka, batching, public ingress or central HA is proposed. Disabling central mode does not delete inventory or queue contents. No automatic direct fallback is allowed.

## Physical topology and virtualization boundaries

User topology requirement (2026-12-03): four independent Kubernetes nodes can occupy one 2U chassis; a Kubernetes node can also be a VM hosted by a separate virtualization cluster. Kubernetes membership is not authority to change physical containment or virtualization membership.

For physical sleds, model one parent Device with four DeviceBays and four child Devices, mapping each node to its own child Device. NetBox documents this exact chassis pattern ([Device bays](https://netbox.readthedocs.io/en/stable/models/dcim/devicebay/)). Preserve curated parent/bay membership, rack position and face; central hardware reconciliation must never detach, reparent or move a child. Existing placement blocks site/location/rack changes when `parent_device` is present and rack changes when a rack position is assigned. Existing optional placement **can** change `cluster` when configured; omit cluster from managed placement to preserve an existing assignment. The bridge's Kubernetes `cluster_id` is an ownership identifier, not an instruction to set a NetBox virtualization Cluster. Absent placement inputs preserve existing values; catalogue creation remains disabled by default.

Current 0.3 mappings and hardware reconciliation support DCIM Devices only. Where chassis product serials are shared, use a reviewed per-sled `board_serial` mapping matching that child Device's serial; do not map four nodes onto the chassis or weaken serial validation. VM targets are unsupported: do not map a guest onto its hypervisor Device or materialize guest-reported CPUs, DIMMs or NICs as host hardware. NetBox models VMs separately, with host/cluster associations and virtual components ([Virtual machines](https://netbox.readthedocs.io/en/stable/models/virtualization/virtualmachine/)).

Centralized mode initially retains this Device-only scope. Any future VM support requires an explicit typed target (`device` or `virtual_machine`), separate validation/component rules and an independently reviewed implementation. Reject unsupported target kinds, ambiguous bindings and stale replay after target identity/type changes. Preserve VM host/cluster associations by default; no inference of hosting cluster from Kubernetes membership and no automatic guest migration or reclassification. Existing explicitly opted-in Device placement remains a separate policy; hardware ingest grants no additional placement authority.

Implementation acceptance must cover four child Devices retaining their parent bays and curated rack data through sync, retry and replay; correct per-sled serial selection and rejection of shared/ambiguous Device bindings; preservation of a pre-existing cluster when cluster placement is unmanaged; existing explicit cluster-placement behavior; and fail-closed rejection of unsupported VM targets without host writes. A later VM implementation must additionally test preserved host/cluster relationships, guest-only resource updates and replay across a manually changed host/target.

## Identity and trust

| Boundary | Required check | Remaining trust |
| --- | --- | --- |
| Agent → ingest | Verified HTTPS origin/SAN/CA; Pod-bound projected SA token with dedicated ingest audience | Bearer theft permits impersonation within the bound identity |
| Ingest → Kubernetes | TokenReview on every client request, then live Pod/controller/Node reads | Cluster administrators, kubelet/node root and principals allowed to launch the agent SA are trusted |
| Observation → Device | Companion-owned mapping, Node UID, serial and ownership validation | Local hardware reports are not cryptographic hardware attestation |
| Queue → NetBox | Fresh guards, policy/generation checks and conditional writes | NetBox and its network/storage remain external failure domains |

Disable default token automount on central agents; explicitly project a proposed one-hour ingest token and reread it for every request. Reject plaintext, redirects, unexpected origins and URL credentials/query/fragment. Provision service TLS from an existing certificate Secret and configured CA; document renewal/reload. Use separate companion API credentials/audience. mTLS issuance is not required in this proposal.

TokenReview must return authenticated=true, no error, the requested audience and exact allowed SA namespace/name/UID. Require authenticated Pod name/UID extras; reject legacy/unbound identities. Fetch that Pod independently: exact UID, allowed SA, non-deleting/non-terminal, scheduled node. Verify controller ownerReference against the configured DaemonSet UID fetched from Kubernetes. Fetch its current Node and require matching UID; authenticated node extras, when present, must agree. Body node/cluster must match server-derived identity; body Device IDs, destinations and mutation operations carry no authority. Labels, IPs and decoded unverified JWTs are insufficient. Kubernetes does not independently verify token node claims, hence live reads ([Kubernetes token binding](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/)).

Central-only RBAC adds companion TokenReview create and namespace Pod get plus named DaemonSet get; retain Nodes get/list/watch. Central agents receive no Kubernetes API roles, TokenRequest privileges or NetBox credentials. Kubernetes workload binding cannot prevent compromised node root from falsifying hardware. Never persist bearer tokens, JWTs or whole TokenReview responses in queue, logs or errors; retain only minimal attestation fields. Restrict inventory/PVC/Secret access. Authentication failure or unavailable verification fails closed, without a revocation-extending offline cache.

## Durability choice

| Variant | Guarantee | Cost and failure behavior |
| --- | --- | --- |
| **Recommended: durable after companion acceptance** | Accepted records survive companion restart on supported retained storage | One bounded pending observation in agent memory; pause collection while retrying identical bytes. Process/Pod loss before acceptance loses it; replacement recollects. No new host write mount |
| Every collected observation survives agent Pod replacement | Collection becomes durable before submission | Requires per-node persistent spool, fsync, identity/recovery, quota and retention design plus writable storage permissions; larger implementation scope |

`emptyDir` can survive container restart, not Pod replacement. A durable companion queue does not imply agent durability. Do not implement transport/storage dependent on this choice until the user answers.

Accepted records form a per-node FIFO work queue, not an event archive or latest-state slot. No silent coalescing/eviction: each accepted record reaches applied, previewed or visible quarantine/operator disposition. A blocked head prevents newer hardware work for that node, while other nodes continue. Quarantine retains the record; audited disposition can unblock subsequent work. Completed payload retention is proposed seven days; compacted watermarks remain. Bound global/per-node quotas and reject before accepting when full.

## Protocol, ordering and freshness

Version the wire envelope separately from the collector schema. Proposed fields: protocol version, session, sequence, observation ID, canonical payload SHA-256, collection challenge and full snapshot (`schema_version`, node, observed_at, sections, errors). Persist server-derived cluster/NodeUID/PodUID/SAUID, acceptance time, node-order index, mapping/policy fingerprint, effective preview/apply policy and writer generation. Validate strict JSON, duplicate keys, types, bounded sections/items/strings/depth, supported schemas and selected/expected serial. Accept observations, never caller-authored NetBox operations.

An authenticated handshake durably binds one active collector to the live Pod by compare-and-swap, assigns a monotonically increasing node epoch and is idempotent by boot nonce. Competing live Pods are refused. Replace the active binding only after independently verifying its Pod deleted/deleting/terminated and revalidating that proof at handover. Retired PodUIDs cannot register again to fence a replacement. Process restart establishes a new session through that binding, not an epoch race. Old accepted work remains ordered before new work.

Sequence starts at one and advances contiguously. Identical session/sequence/ID/hash retry returns the original receipt; changed content under the same identity returns 409. Gaps, retired epochs and reused identities cannot create work. Persist epoch/sequence high-water marks, retired bindings and terminal deduplication metadata through pruning. Unknown compacted identities are refused rather than revived after expiry. Bound metadata to configured nodes and compacted epoch watermarks.

Arrival time must not rejuvenate an old observation. Proposed protocol issues a short-lived, single-use collection challenge **before collection**, binding it to session/next sequence and server issuance time. Collectors must collect anew for that challenge; requests without one are refused. Proposed upload deadline is 15 minutes from issuance; retries after durable acceptance return the existing receipt even after challenge expiry. An unaccepted expired attempt is definitively refused before recollection/new challenge; ambiguous acceptance is resolved first. Retain immutable challenge time and original observed_at; observed_at must be timezone-aware and within five minutes of the challenge/collection interval. This bounds honest-agent clock skew and delay; it cannot attest freshness against malicious trusted node root.

Authoritative order is epoch/sequence/server index, never caller wall time. Proposed replay age is 24 hours from challenge issuance, including pre-acceptance delay; excessive age quarantines, not deletes. Backward server clock jumps pause uncertain freshness; use monotonic elapsed time within a process and persisted time baselines across restart. Preserve original observation time as last_seen, never retry time. These finite bounds are proposed operational defaults, to verify against collection duration and outage requirements.

Return 202 only after complete payload, provenance, identity, policy and ordering commit durably. Receipt identifies hash/epoch/sequence and `pending`; queued does not mean applied. Status is authenticated and node-scoped: pending, applying, applied, previewed, quarantined. Crash after commit/before response resolves by identical retry/status. Malformed/schema/oversize requests are permanent 400/413/415/422 refusals; identity failures 401/403; conflicts 409; capacity 429 with Retry-After; unavailable authentication/storage 503. HTTP ambiguity requires identical-envelope retry, never a newly identified duplicate.

## Application and fencing

Replay is at-least-once with idempotent convergence, not atomic or exactly-once across NetBox. After uncertain remote writes, relookup ownership/identity before retrying creates. Mark applied only when the complete reconciliation succeeds. Preserve catalogue reuse, curated ownership, MAC non-reassignment, no deletes and unrelated lifecycle/placement fields.

Before every attempt, fetch current Node UID and authoritative mapping; validate durable lifecycle NodeUID when present, cluster/node owner, selected/expected serial, actual Device serial, mapping/policy fingerprint and writer generation. Repeat fresh GET/ETag/If-Match guards at mutations with bounded 412 retries. Node removal/recreation, changed mapping/serial/policy, stale generation or recovery uncertainty quarantines/supersedes old work visibly; it cannot overwrite newer authoritative state. Extend hardware observation metadata backward-compatibly with NodeUID, epoch/sequence/ID/generation. Do not erase existing Node UID history to admit a replacement.

Accepted work stores successful attestation provenance without its bearer token. Historical Pod replacement/token expiry alone does not revoke durable acceptance; replay rechecks current Node/mapping/NetBox guards rather than trying to re-review an expired token. Every new upload/status/session request still requires current authentication.

All companion NetBox mutation paths—hardware, lifecycle and placement—share one serialized writer scheduler. Use bounded work units and fair scheduling so a hardware backlog cannot starve lifecycle observation or placement; failed ingest startup must leave lifecycle observation operating. Per-node FIFO governs hardware records. This central serialization does not fence independent old direct writers.

Candidate queue storage is standard-library SQLite with one owner connection/thread, short serialized transactions, DELETE journal and synchronous=EXTRA, verified on startup. EXTRA adds directory synchronization for DELETE commits; durability still depends on filesystem/storage honoring synchronization ([SQLite synchronous](https://sqlite.org/pragma.html#pragma_synchronous)). Verify SQLite availability, exact pinned-image version/vendor patch status, integrity, crash behavior and storage support before accepting implementation; WAL is not required.

Use a retained PVC on a tested block/local filesystem, adequate journal/free-space reserve and an exclusive persistent OS lock. No NFS/RWX support. One replica/Recreate and supported ReadWriteOncePod strengthen ownership; RWO can allow multiple Pods on one node ([Kubernetes volume access modes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#access-modes)). Neither SQLite lock, Lease, generation nor RWOP universally fences an isolated old process's external NetBox requests. No automatic failover during ambiguous ownership: operator must fence the old host/process or NetBox network access and drain requests before replacement. No HA promise; PVC retention is not backup or backend-loss protection.

## Failure and operations contract

| Failure | Required behavior |
| --- | --- |
| NetBox unavailable/partial write | Durable pending, bounded backoff/jitter and guarded replay; admit until quota |
| Kubernetes unavailable | Reject new admissions; defer replay needing live identity; retain data |
| Companion unavailable | Retry one unaccepted observation while agent lives; apply selected agent durability variant; no direct fallback |
| Disk full/I/O/fsync error | No 202; stop admission, retain existing data, expose ingest unhealthy |
| Corruption/newer schema | Fail closed; never silently recreate empty queue; lifecycle observation remains available |
| Shutdown | Stop admission; finish/rollback local transaction; remote ambiguous work remains replayable |
| Restore/volume loss | Fence old writers, supported consistent backup/integrity checks, new generation/sessions; quarantine uncertain restored records and recollect |

Expose queue age, attempts, blocked reason, capacity and independent ingest/lifecycle health without raw inventory. Retained inventories and backups are sensitive: restricted operator access and storage/backup encryption are deployment prerequisites. Configure backup retention and secure disposal explicitly; the proposed seven-day completed-payload window does not authorize indefinite backup retention. Offline queue migrations require exclusive ownership and retained backup; old binaries refuse newer schemas. Restores compare queue watermarks with durable NetBox metadata; never blindly replay an older backup over newer state.

Mode transitions stop/drain previous hardware writers and revoke old agent NetBox keys. Issue a **new companion-only Secret name**; updating the old Secret could deliver a new credential to old Pods. Central agents mount no NetBox Secret or credential-bearing configuration. Rollback drains/quarantines the queue and stops central hardware before reviewed direct writers start. No overlapping writers; no automatic PVC purge on uninstall.

## Configuration intent and dry-run

These are proposed names/limits, **not valid 0.3 configuration or Helm schema**: `hardware_write_mode=direct|centralized` (direct default), ingest URL/audience/CA, companion TLS Secret, retained queue PVC, queue quotas, replay/upload age and independent `hardware.enabled`/`hardware.dry_run`. Validate incompatible combinations early. Central mode requires companion, HTTPS and durable queue. Current agent SCC volume types omit projected and emptyDir: add projected-token support and, only if selected, bounded emptyDir support exclusively for central mode. Preserve direct-mode SCC and RBAC output. Existing lifecycle and placement enables remain independent; top-level companion dry-run remains an overall write ceiling.

Direct and centralized **agent** dry-run remain offline local plans, opening no session. A live agent may submit to companion hardware dry-run: accepted records are permanently preview-only, never promoted automatically. Apply requires live agent and hardware writes enabled at acceptance and execution. Changed policy pauses/quarantines old live work for explicit disposition or recollection.

One internal ClusterIP HTTPS service, no public ingress. Proposed limits: 4 MiB uncompressed JSON, mandatory unambiguous Content-Length, no compression/chunking, 64 KiB headers, five-second TLS handshake and 10-second header/body deadlines, 30-second total admission deadline, 16 connections and bounded backlog. Enforce connection and TLS-handshake limits before expensive authentication, then per-node admission limits after verification. Start with 1,024 queued records/node and 1 GiB total payload budget, reserving journal/metadata/disk headroom; measure fixtures to derive supported nodes/outage horizon and resource requests. NetworkPolicy is defense in depth. TLS provisioning, rotation, bounded HTTP framing/parsing and overload handling are implementation prerequisites. Python explicitly warns that [`http.server` is not recommended for production](https://docs.python.org/3/library/http.server.html); a raw stdlib server is not an accepted production solution. Select and document the smallest suitable HTTP/TLS stack during implementation with dependency/maintenance evidence; this proposal silently selects no new dependency.

## Staged implementation and finite gates

1. Resolve the user durability choice; finalize protocol/storage allocation for that variant. Gate: exact before/after-acceptance guarantee, bounded loss and recovery cases recorded; no invented approval-by-silence.
2. Build protocol/store/state machine. Gate: crash before commit, after commit/before response, every mutation/before completion; same-ID changed-body, gaps/retired sessions, Pod handover, challenge expiry, compaction, capacity, corruption and restore tests.
3. Add attestation, bounded TLS transport and reused reconciler/scheduler. Gate: wrong audience/SAUID/PodUID/controller/node, missing/deleted Pod, API outages, token/certificate rotation and cross-node/status denial. Use a disposable real Kubernetes cluster for projected-token/TokenReview/controller/handover evidence; fakes alone are insufficient.
4. Add opt-in chart/schema/RBAC/PVC/Secret wiring and operations docs. Gate: default direct rendering/permissions/offline dry-run unchanged; central agents have no NetBox access; invalid/insecure/ephemeral configurations fail; retained-volume and nonroot/OpenShift constraints verified.
5. Integrate and review. Gate: real NetBox serial/owner/ETag/partial-write cases, serialized hardware/lifecycle/placement fairness, stale UID/policy/order tests, overload/slow-client limits, image SQLite patch record and declared storage crash/restore/fencing evidence. Then separately authorized release/deployment work can begin.

Planning provenance: user requirement `central-write-request-2026-12-02`; observed baseline above; independent component plan and reconciliation performed before writing this proposal. Proposed choices are not historical approvals. Readiness is `route` solely for the pending agent durability choice; implementation is not started by this document.
