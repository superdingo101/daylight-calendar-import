# Home Assistant test environments

The development and mutation environment is HA 2026.12.3 using its exact
official pytest-homeassistant release. `requirements_test.txt` is the
stable entry point for development and every mutation workflow. Compatibility
CI also tests HA 2026.7.4, 2026.9.4 and 2026.11.0 with separately resolved locks.

Install into a fresh Python 3.14 environment:

```bash
python -m pip install -r requirements_test.txt
python -m pip check
python -m pytest -q tests/framework_preflight.py
```

For a compatibility environment, replace the first requirements argument with
`requirements/ha-<version>.txt`. Never install multiple profiles in one venv.

The `.in` profiles share common test and integration dependencies. Each
`.txt` locks the full Linux x86-64 Python 3.14.8 dependency graph.
Regenerate the lock for a changed input using uv 0.13.15 (keep the other profiles
unchanged unless shared inputs change):

```bash
for profile in requirements/ha-*.in; do
  uv pip compile --python-version 3.14.8 \
    --python-platform x86_64-manylinux_2_28 \
    --output-file "${profile%.in}.txt" "$profile"
done
```

When updating Home Assistant, match the official framework release and HA's
component manifest dependencies. The official framework still patches
`habluetooth.util.recover_adapter`, removed in habluetooth 10. Its
`bluetooth` extra explicitly supplies the compatible dependency set, rather
than pinning an arbitrary older version globally. HA versions predating the
official package use the matching legacy framework release and the exact
Bluetooth dependency declared by that HA release’s Bluetooth manifest. The
preflight verifies that installed habluetooth matches that manifest on every
profile, then runs the HA fixtures. No production Bluetooth behavior is changed.

`tests/ha_compat.py` selects the installed framework; the official
framework uses isolated real serialized storage through the shared conftest.
The preflight explicitly exercises the HA autouse fixtures, config entries
and storage before starting mutation work. Changes to dependencies require
comprehensive clean mutation validation, not a bounded score.

The pinned mutmut 3.8.0 statistics collector still reads pytest's removed
private `_nodeid` attribute on pytest 9.2. The test-only hook in
`tests/mutation_compat.py` supplies a missing alias from the public `nodeid`
only while that collector is registered. This is the equivalent of the
upstream 3.8.1 runner correction without adopting that release's changed
mutation generator. It does not change test selection, mutant generation,
verdicts, or thresholds. The mandatory preflight also runs a tiny cold
mutation project using this hook, verifies exact sync/async test attribution,
and requires every sample mutant to be killed. Remove the bridge when a
separately validated mutmut engine upgrade makes it unnecessary.
