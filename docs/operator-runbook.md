# Snapshot operations

Use the [local example](../README.md#quick-start) for a synthetic build.
Cloud jobs require separate authorization for their data sources and any writes.
A manual run can read remote data even when publication is disabled.

## Follow a publication

1. [Update Source Input Data](../.github/workflows/update-source-input-data.yml)
   refreshes Russell holdings, prices, aliases and source metadata at 00:15 UTC
   on the first of each month. Check the source status and fallback streak in
   the job summary. The scheduled refresh publishes inputs. A manual refresh
   with `execute_publish` enabled also requests a Russell snapshot.
2. [Publish Snapshot Artifacts](../.github/workflows/publish-snapshot-artifacts.yml)
   runs Russell after a successful scheduled refresh. The monthly window
   check can skip publication. The weekday trigger at 22:30 UTC selects
   Global ETF and checks that the downloaded price history is nonempty.
3. Scheduled runs and manual publication check CI on `main`. Inspect
   `should_publish`, `publish_reason`, the destination and the validation
   output. An empty `gcs_prefix` skips cloud publication. Manual dispatch
   defaults to a plan with `execute_publish` disabled.
4. For an eligible build the workflow runs the profile's shadow cycle after
   the publication step. The snapshot artifact includes the shadow output
   and has 40-day retention. Global ETF market history has 30-day retention.

## Investigate stale data

[Snapshot Artifact Health](../.github/workflows/snapshot-artifact-health.yml)
checks both profiles at 13:30 UTC on weekdays. The default maximum lag is one
calendar month. Check the [manifest fields](artifact-contract.md#validation),
the last successful input refresh and the publication window. A skipped build
does not refresh the published snapshot.

## Review evidence

[Monthly Snapshot Review](../.github/workflows/monthly_review.yml) runs after
successful snapshot workflows or by manual dispatch. It selects snapshots
per profile. The optional `source_run_id` selects ancillary evidence and
`report_month` takes `YYYY-MM`. Check coverage before interpreting health,
decay and promotion results. The workflow builds a report bundle and posts
the review input to a GitHub issue. It cannot change a lane or release orders.

The [monthly forward records](intraday-market-data.md#monthly-records) run
independently of snapshot review.
