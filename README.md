# QuantResearch

This repository builds research snapshots, shadow records and monthly research
records for one software-managed portfolio. It also supplies the intraday signal and
order-state engine used by the LongBridge adapter.

## Portfolio and responsibilities

The frozen core (V2) allocates funds monthly by rule. Intraday takes long or
short Nasdaq 100 exposure through leveraged ETFs and closes each evening.
Trend holds one trend-following fund. Intraday and trend each have a small
fixed allocation.

Each part has four lanes. Off disables it, shadow records decisions, paper
uses a broker practice account and live uses a real account. A deterministic
gate controls the lane. AI review is advisory.

QuantPlatformKit supplies shared contracts. QuantStrategies supplies
strategy rules. QuantRuntimeSettings provides settings and the web console.
Cloud schedulers run trading jobs through broker adapters. Operators monitor
the system in the console and Telegram. Older broker services still report
balances and positions for the daily digest with their strategy schedules paused.

## Quick start

Use Python 3.11 and Git access to the pinned dependencies. From the repository
root, activate a virtual environment and run

```bash
python -m pip install -e '.[test]' 'ruff==0.15.9' import-linter
python -m ruff check .
PYTHONPATH=src lint-imports
python -m pytest -q
```

Build a snapshot using only generated prices and holdings. The final command
validates the files and prints a copy plan without uploading anything.

```bash
profile=russell_top50_leader_rotation
sample=$(mktemp -d "${TMPDIR:-.}/snapshot.XXXXXXXX")
python scripts/write_sample_input_data.py --profile "$profile" --output-dir "$sample/in"
python scripts/build_russell_top50_leader_rotation_snapshot.py \
  --prices "$sample/in/prices.csv" --universe "$sample/in/universe.csv" \
  --output-dir "$sample/out"
python scripts/publish_snapshot_artifacts.py --profile "$profile" \
  --artifact-dir "$sample/out" --gcs-prefix 'gs://<bucket>/sample'
```

## Configuration and boundaries

- Keep credentials, raw inputs and operational records in protected storage.
  Read real market data only with explicit authorization for the source and purpose.
- Keep the frozen inputs in `config/` intact. A research mandate limits a
  study's scope. It grants no trading permission.
- Never place broker orders, switch lanes or change portfolio limits here.
  A successful build, a manifest or a shadow result cannot establish historical
  point-in-time coverage or authorize live use.

See the [documentation index](docs/README.md) for publication, health checks,
monthly records and research contracts.

## Contributing

Follow the [contribution guide](CONTRIBUTING.md) and [code of conduct](CODE_OF_CONDUCT.md).

## Security

Report vulnerabilities through the [security policy](SECURITY.md).

## License

[MIT](LICENSE)
