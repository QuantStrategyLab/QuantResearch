import json
from pathlib import Path
import re


def test_workflow_is_manual_main_only_with_one_sanitized_artifact():
    workflows = Path(".github/workflows")
    workflow = (workflows / "intraday-study.yml").read_text()
    trigger, rest = workflow.split("\npermissions:\n")
    assert re.findall(r"^  (\S+):", trigger, re.M) == ["workflow_dispatch"]
    assert "type: choice" in trigger and trigger.split("options:")[1].split() == ["-", "probe", "-", "study"]
    assert rest.split("\n\n")[0].strip() == "contents: read"
    assert workflow.count("permissions:") == 1 and "id-token" not in workflow
    assert "if: github.ref == 'refs/heads/main' && (inputs.mode == 'probe' || inputs.mode == 'study')" in workflow
    assert "environment: market-data-nonlive" in workflow and "timeout-minutes: 300" in workflow
    assert sorted(re.findall(r"secrets\.(\w+)", workflow)) == ["ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY"]
    assert "MODE: ${{ inputs.mode }}" in workflow
    assert re.findall(r"run: (.+)", workflow) == ['python scripts/run_intraday_study.py --mode "$MODE"']
    actions = re.findall(r"uses: (.+?@\w+)", workflow)
    assert actions == re.findall(r"uses: (.+?@\w+)", (workflows / "alpaca-sip-access-diagnostic.yml").read_text())
    assert len(actions) == 3 and all(re.fullmatch(r"actions/[a-z-]+@[a-f0-9]{40}", a) for a in actions)
    assert "if: always()\n        uses: actions/upload-artifact@" in workflow
    assert re.findall(r"path: (.+)", workflow) == ["intraday-summary.json"]
    assert "retention-days: 14" in workflow


def test_unattended_start_runs_the_study():
    # A coordinator start sends no inputs, so the default decides the mode.
    workflow = Path(".github/workflows/intraday-study.yml").read_text()
    allowed = json.loads(Path(".github/governance/autoland.json").read_text())
    assert re.findall(r"default: (.+)", workflow) == ["study"]
    assert allowed == {"ops_dispatch": ["intraday-study.yml"]}
