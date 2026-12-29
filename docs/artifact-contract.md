# Snapshot artifacts

The [profile registry](../src/us_equity_snapshot_pipelines/contracts.py) defines
file names and contract versions. The scheduled profiles are
`global_etf_rotation` and `russell_top50_leader_rotation`.
The package also registers `new_r1000_residual_strength_20` for local builds.

## Files

For a profile named `<profile>`, the publisher expects four files in one directory.

- `<profile>_feature_snapshot_latest.csv` contains the feature rows.
- `<profile>_feature_snapshot_latest.csv.manifest.json` identifies the snapshot and its source.
- `<profile>_ranking_latest.csv` contains the ranking.
- `release_status_summary.json` records the release checks.

Both scheduled profiles require a manifest at runtime. Their contract version
is `<profile>.feature_snapshot.v1`.

## Validation

The [publisher](../src/us_equity_snapshot_pipelines/publish.py) checks the
snapshot against the manifest's `row_count`, `snapshot_sha256` and
`snapshot_as_of`. It requires at least one row by default. If supplied,
`price_as_of` must cover the snapshot date. When the source used a fallback,
the default maximum `source_input_fallback_streak` is one.

The [health check](../scripts/check_snapshot_artifact_health.py) reads only
the manifest. It requires `manifest_type`, `contract_version`, `strategy_profile`,
`snapshot_as_of`, `snapshot_sha256` and a positive `row_count`. It checks
month lag and any price date. It cannot verify file contents or historical
point-in-time availability.

## Publication

`useq publish-snapshot-artifacts` prints a plan by default. Execution requires
`--execute` and one of these modes.

- With `--candidate-prefix`, the publisher copies the files to the candidate
  location first and then to the profile prefix. The workflow uses this mode.
- With `--generation-id` and `--expected-pointer-generation`, the publisher
  creates immutable files under `generations/<id>/` and conditionally updates
  `current_generation.json`. A generation mismatch prevents the pointer update.
