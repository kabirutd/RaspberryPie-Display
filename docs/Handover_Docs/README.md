# TV Display and piSignage handover

> Based on the local repository and dated release records. See the [evidence register](evidence-and-open-questions.md) for the inspected revision and verification limits. Current live state is **[NOT VERIFIED]**.

Start with [the main runbook](12_TV_Display_PiSignage_API_Runbook.md). These instructions describe future operator actions. None were executed during this documentation scan.

| Module | What it answers |
|---|---|
| [Architecture and orchestration](architecture-and-orchestration.md) | Entry points, child pipelines, exact batch handoff and failure alerts |
| [Parameters and environment mappings](parameters-and-environment-mappings.md) | Complete source parameter inventory, defaults, mappings and identity dependencies |
| [Export and freshness](export-and-freshness.md) | Report selection, API contracts, manifests, date checks, overrides and retries |
| [piSignage deployment](pisignage-api-and-deployment.md) | Authentication, endpoints, checkpoints, targeting and cleanup |
| [Player and hardware](player-and-hardware.md) | Playback, offline cache, TV_OFF and unverified device settings |
| [Operations and troubleshooting](operations-and-troubleshooting.md) | Manual runs, changes, recovery and escalation |
| [Evidence and open questions](evidence-and-open-questions.md) | Source hashes, historical evidence, gaps and verification checklist |

The public guide uses placeholders for accounts, addresses, deployment identifiers and target names. Resolve them using the approved environment configuration before any operation.
