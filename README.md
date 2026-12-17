# Appeal Engine

Multi-agent system that finds over-assessed commercial properties in Connecticut, proves the
case, and hands ready-to-work leads to the CRM. Blueprint: see the project's
"Appeal Engine: multi-agent system blueprint" doc.

**Rule 1: code does the math, agents do the judgment.** **Rule 2: every lead carries its evidence.**
**Rule 3: nothing is sent to an owner without a human.**

## Agents (Phase 0 status)

| Agent | Module | Status |
| --- | --- | --- |
| Dispatcher | `engine/dispatcher.py` | built |
| Town Scout | `config/towns.yaml` (agent in Phase 1) | config for 7 towns |
| Harvester | `engine/agents/harvester.py` | built; field names verified live Dec 17 2026 |
| Sale Validator | `engine/agents/sale_validator.py` | built; Claude review behind `--llm` |
| Valuation Analyst | `engine/agents/valuation_analyst.py` | built: sale, ratio study, comps, income |
| Underwriter | `engine/agents/underwriter.py` | built |
| Coach | `engine/agents/coach.py` | mid-cycle cut stats built |
| Skeptic, Owner Intel, Distress Scout, Compliance Gate, Outreach Drafter, CRM Sync, Case Builder | | Phase 1-3 |

## Run

```bash
pip install -r requirements.txt
python -m pytest -q                       # scorecard vs the Dec 16 first run
python -m engine.dispatcher --towns Bridgeport Stamford
python -m engine.scorecard data/out/leads-<run>.csv
```

On GitHub: Actions > "Appeal Engine run" > Run workflow. Outputs are attached to the run as an artifact.

## Known gaps

- `config/income.yaml` rent and cap-rate ranges are unsourced placeholders; the income method
  runs at low confidence and never sets value when a sale or comps exist.
- OPM sales lag (coverage ended 9/30/25 at the last pull). The parcel layer's own latest sale
  fills the gap but carries no non-use code, so those sales are marked unverified.
- Greenwich is not in the statewide parcel layer.
