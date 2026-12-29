"""Structural pins for the release topology (plan_RELEASE W3, gap G-C).

The W3 claims that are easiest to lose are the ones nothing executes on a normal
PR: *publish never rebuilds*, *the aggregate never forgets an edge*, and *the
macOS smoke cells are partial on purpose*. A tag build happens rarely and cannot
be dry-run here, so those properties are pinned by reading the workflow YAML
instead of by hoping a reviewer notices.

These are deliberately structural, not stylistic: they assert the shape the plan
requires and say why, so a future workstream that adds a job (W5's
``release-evidence``) is told to wire its edge rather than discovering months
later that the required check was green while a lane never ran.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import release_evidence  # noqa: E402  PERMANENT(tools/ is not an importable package; the sys.path line above must run first)

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
RELEASE_GATE = WORKFLOWS / "release-gate.yml"
PUBLISH = WORKFLOWS / "publish.yml"
TEST_CALLER = WORKFLOWS / "test.yml"

AGGREGATE = "release-gate"
BUILD_COMMANDS = ("uv build", "python -m build", "hatchling build", "pip wheel")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _jobs(path: Path) -> dict:
    return _load(path)["jobs"]


def _all_run_steps(job: dict) -> list[str]:
    return [step["run"] for step in job.get("steps", []) if "run" in step]


@pytest.fixture(scope="module")
def gate_jobs() -> dict:
    return _jobs(RELEASE_GATE)


# ---------------------------------------------------------------------------
# Build once.
# ---------------------------------------------------------------------------
def test_exactly_one_job_builds_the_distribution(gate_jobs):
    """`uv build` may appear in build-dist and nowhere else in the gate."""
    builders = {
        name
        for name, job in gate_jobs.items()
        if any(cmd in run for run in _all_run_steps(job) for cmd in BUILD_COMMANDS)
    }
    assert builders == {"build-dist"}, (
        f"the distribution must be built exactly once, in build-dist; "
        f"these jobs build: {sorted(builders)}"
    )


def test_publish_never_builds_and_never_downloads_from_pypi():
    """The publish job uploads the gated files; it does not make new ones."""
    for name, job in _jobs(PUBLISH).items():
        for run in _all_run_steps(job):
            for cmd in BUILD_COMMANDS:
                assert cmd not in run, (
                    f"publish.yml job {name!r} runs {cmd!r} — publishing must "
                    f"upload the artifact the gate tested, never a rebuild"
                )
            assert "pip install stealth-chrome-devtools-mcp" not in run, (
                f"publish.yml job {name!r} re-downloads the package from PyPI"
            )


def test_publish_calls_the_reusable_gate_rather_than_reimplementing_it():
    jobs = _jobs(PUBLISH)
    assert "gate" in jobs, "publish.yml must qualify the tag through the gate"
    assert jobs["gate"]["uses"].endswith("release-gate.yml"), (
        "publish.yml must CALL the one reusable gate, not duplicate job semantics"
    )
    # The tag SHA and the tag itself are both handed to the gate, so the gate
    # tests the commit it will publish and fails on a tag/version disagreement.
    assert set(jobs["gate"]["with"]) == {"ref", "release_tag"}


def test_publish_requires_the_green_gate_and_downloads_that_runs_artifact():
    publish = _jobs(PUBLISH)["publish"]
    needs = publish["needs"]
    needs = [needs] if isinstance(needs, str) else needs
    assert "gate" in needs, (
        "publish must need the gate: a failed, skipped, or cancelled cell has to "
        "prevent PyPI and the GitHub release"
    )
    downloads = [
        step
        for step in publish["steps"]
        if "download-artifact" in str(step.get("uses", ""))
        or "/artifact/download@" in str(step.get("uses", ""))
    ]
    assert len(downloads) == 1, "publish must download the one gated dist artifact"
    assert downloads[0]["with"]["name"] == "dist"
    # …and re-check it before uploading anything.
    assert any("package_verify.py verify" in run for run in _all_run_steps(publish)), (
        "publish must re-verify the downloaded artifact before uploading it"
    )


# ---------------------------------------------------------------------------
# A bounded share of the shared runner pool (T-6909).
# ---------------------------------------------------------------------------
MAX_PARALLEL = {"unit-tests": 3}
DEFAULT_MAX_PARALLEL = 2
SECOND_WAVE = ("integration", "transport", "offline-stealth", "install-smoke")


def test_the_gate_takes_a_bounded_share_of_the_runner_pool(gate_jobs):
    """Every matrix is capped and staged, so one run cannot hold the org's pool.

    One run once held 15 of the 28 shared runners. Each matrix therefore declares
    `max-parallel` (3 for unit-tests, 2 elsewhere) and the second wave waits for
    the first, so the peak stays near 9. The cells themselves are pinned by the
    evidence ledger; this pins only the cap and the staging.
    """
    matrices = {n: j for n, j in gate_jobs.items() if "matrix" in j.get("strategy", {})}
    assert matrices, "release-gate.yml declares no matrix jobs"
    caps = {n: j["strategy"].get("max-parallel") for n, j in matrices.items()}
    expected = {n: MAX_PARALLEL.get(n, DEFAULT_MAX_PARALLEL) for n in matrices}
    assert caps == expected, f"max-parallel per matrix is {caps}, want {expected}"
    for name in SECOND_WAVE:
        needs = gate_jobs[name].get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        assert {"unit-tests", "coverage"} <= set(needs), (
            f"{name} must wait for unit-tests and coverage, needs {needs}"
        )
    smoke_needs = gate_jobs["install-smoke"]["needs"]
    assert "build-dist" in smoke_needs, "install-smoke downloads build-dist's artifact"
    assert gate_jobs["unit-tests"]["needs"] == "plan", "unit-tests is first-wave"
    # coverage waits for unit-tests: three macOS jobs queued at once lose one to the
    # single macOS arm64 runner (cancelled unacquired on five v2.1.82 runs).
    assert gate_jobs["coverage"]["needs"] == ["plan", "unit-tests"]


def test_a_pull_request_runs_a_strict_subset_and_every_other_event_the_full_ledger():
    """T-6910: the PR tier is a named subset of REQUIRED_CELLS; tag and main owe all.

    The plan job and the aggregate both call `tier_for_event`, so the cells a run
    executes and the cells the ledger demands cannot drift apart. An event the
    tier table does not name (a tag push, workflow_dispatch, an unknown future
    event) must fail closed to FULL.
    """
    full = set(release_evidence.REQUIRED_KEYS)
    pr = set(release_evidence.keys_for_tier(release_evidence.PR_TIER))
    assert pr < full, "the PR tier must be a strict subset of REQUIRED_CELLS"
    assert {k for k in pr if "Windows" in k or "macOS" in k} == set()
    assert "install-smoke/sdist-Linux-X64" not in pr
    for event in ("push", "workflow_dispatch", "release", "merge_group", "", "x"):
        tier = release_evidence.tier_for_event(event)
        assert set(release_evidence.keys_for_tier(tier)) == full, event
    assert release_evidence.tier_for_event("pull_request") == release_evidence.PR_TIER
    # What the plan runs is exactly what the tier owes plus its advisory cells
    # (T-8242), with no cross-product extras.
    for tier, owed in (("pr", pr), ("full", full)):
        ran = _expand_plan(release_evidence.plan_matrices(tier))
        advisory = set(release_evidence.advisory_keys_for_tier(tier))
        assert advisory.isdisjoint(owed), tier
        assert ran == {k for k in owed | advisory if "/default" not in k}, tier
    assert set(release_evidence.advisory_keys_for_tier("pr")) == {
        "unit-tests/Windows-X64-py3.11"
    }


# ---------------------------------------------------------------------------
# The aggregate never forgets an edge.
# ---------------------------------------------------------------------------
def test_aggregate_directly_needs_every_other_job(gate_jobs):
    """The one public required check must depend on every lane in the file.

    A lane that exists but is not in `needs` is invisible to the required check:
    it can fail while `release-gate` reports green. Adding a job to this
    workflow therefore MUST add its edge here (W5's `release-evidence` next).
    """
    expected = set(gate_jobs) - {AGGREGATE}
    actual = set(gate_jobs[AGGREGATE]["needs"])
    assert actual == expected, (
        f"release-gate is missing edges for {sorted(expected - actual)} and has "
        f"stale edges for {sorted(actual - expected)}"
    )


def test_aggregate_checks_the_result_of_every_edge(gate_jobs):
    """Listing a job in `needs` is not enough — its result must be asserted."""
    script = "\n".join(_all_run_steps(gate_jobs[AGGREGATE]))
    for edge in gate_jobs[AGGREGATE]["needs"]:
        assert f"needs.{edge}.result" in script, (
            f"the aggregate lists {edge!r} in needs but never checks its result"
        )


def test_aggregate_runs_even_when_a_dependency_fails(gate_jobs):
    """Without always(), a failed dependency SKIPS the aggregate instead of
    failing it — and a skipped required check does not block merge."""
    assert gate_jobs[AGGREGATE]["if"] == "always()"


def test_w3_edges_are_present(gate_jobs):
    for job in ("build-dist", "package-verify", "install-smoke"):
        assert job in gate_jobs, f"W3 edge {job!r} is missing from the gate"


# ---------------------------------------------------------------------------
# The declared macOS gap stays declared.
# ---------------------------------------------------------------------------
def test_install_smoke_covers_both_artifacts_on_all_three_cells(gate_jobs):
    matrix = release_evidence.plan_matrices("full")["install-smoke"]
    assert set(matrix["kind"]) == {"wheel", "sdist"}
    labels = {f"{c['runner_os']}/{c['runner_arch']}" for c in matrix["cell"]}
    assert labels == {"Linux/X64", "Windows/X64", "macOS/ARM64"}


def test_macos_smoke_is_partial_and_the_others_are_full(gate_jobs):
    """F-773: macOS cells run `handshake` (no navigation) and MUST say so.

    If F-773 closes, flip these cells to `full` and update this pin. If someone
    quietly flips them to `full` while F-773 is open, the cells will simply hang
    — this pin is what makes the intent explicit either way.
    """
    stages = {
        f"{c['runner_os']}/{c['runner_arch']}": c["stages"]
        for c in release_evidence.plan_matrices("full")["install-smoke"]["cell"]
    }
    assert stages == {
        "Linux/X64": "full",
        "Windows/X64": "full",
        "macOS/ARM64": "handshake",
    }


def test_partial_cells_are_labelled_in_the_check_name(gate_jobs):
    """A reduced cell must be readable as reduced from the check list alone."""
    name = gate_jobs["install-smoke"]["name"]
    assert "NO-NAVIGATION partial" in name


def test_the_gap_declaration_job_exists_and_is_required(gate_jobs):
    assert "known-gaps" in gate_jobs, (
        "gap declarations have ONE home; it must be a job so a reviewer reads it "
        "in the check list rather than in a YAML comment"
    )
    assert "known-gaps" in gate_jobs[AGGREGATE]["needs"]
    script = "\n".join(_all_run_steps(gate_jobs["known-gaps"]))
    for lane in ("transport", "install-smoke"):
        assert lane in script, f"known-gaps does not mention the {lane!r} gap"


ADVISORY_FLAG = "${{ matrix.advisory == true }}"


def test_no_gate_job_hides_failure(gate_jobs):
    """continue-on-error anywhere would let a red lane report green.

    The one exception (T-8242) is `unit-tests`, and only as the plan-driven flag:
    the plan marks the advisory PR cell `advisory`, nothing else carries it, and
    the full tier flags no cell, so every cell a tag runs is still blocking.
    """
    for name, job in gate_jobs.items():
        allowed = ADVISORY_FLAG if name == "unit-tests" else None
        assert job.get("continue-on-error") == allowed, (
            f"job {name!r} sets continue-on-error — a required gate may not "
            f"absorb a failure"
        )
        for step in job.get("steps", []):
            assert not step.get("continue-on-error"), (
                f"job {name!r} has a continue-on-error step: {step.get('name')}"
            )


def test_pr_caller_runs_the_same_reusable_gate():
    """Every PR gets the full gate — no dispatch-only or path-filtered substitute."""
    caller = _load(TEST_CALLER)
    assert caller["jobs"]["release-gate"]["uses"].endswith("release-gate.yml")
    # `on:` parses as the boolean True in YAML 1.1; accept either spelling.
    triggers = caller.get("on", caller.get(True))
    assert "pull_request" in triggers
    assert "paths" not in triggers["pull_request"], (
        "path filtering may not omit packaging-relevant changes"
    )


# ---------------------------------------------------------------------------
# W5: the evidence ledger is wired to the real jobs, not to a parallel list.
# ---------------------------------------------------------------------------
def test_only_pull_request_runs_are_ever_cancelled():
    """Superseded PR runs cancel; main/dev pushes, tags and dispatches never do,
    and a pending non-PR run is never replaced either.

    The group lives in the CALLER (test.yml): a `concurrency` inside the called
    release-gate.yml would evaluate in publish.yml's/canary.yml's context too.
    """
    caller = _load(TEST_CALLER)
    conc = caller["concurrency"]
    assert conc["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    # non-PR runs key on their own run_id: a shared ref key would let a newer
    # queued run drop a PENDING one (e.g. the middle of two quick main pushes).
    assert conc["group"].endswith(
        "github.event.pull_request.number || github.run_id }}"
    )
    assert "github.ref" not in conc["group"]
    assert "concurrency" not in _load(RELEASE_GATE)
    assert all("concurrency" not in j for j in _jobs(RELEASE_GATE).values())
    # publish (tags) must stay out of the cancelling group entirely.
    assert "concurrency" not in _load(PUBLISH)
    assert "pull_request" not in _load(PUBLISH)[True]


def test_publish_creates_and_finalizes_the_sentry_release_after_pypi():
    """T-8944: the Sentry release is made by a job of its own after the upload,
    re-runnable alone, with the token from a secret through env, a client name
    Cloudflare admits, bounded requests, and both answers checked."""
    jobs = _jobs(PUBLISH)
    job = jobs["sentry-release"]
    assert job["needs"] == "publish"
    assert job["permissions"] == {"contents": "read"}, "no publishing permission"
    assert "environment" not in job and int(job["timeout-minutes"]) <= 10
    assert not any(
        "sentry" in s.get("run", "").lower() for s in jobs["publish"]["steps"]
    ), "re-running the Sentry step must not repeat the PyPI upload"
    (step,) = job["steps"]
    assert step["env"]["SENTRY_AUTH_TOKEN"] == "${{ secrets.SENTRY_AUTH_TOKEN }}"
    run = step["run"]
    assert "${{" not in run, "the token and version reach the shell via env only"
    assert run.startswith("set -euo pipefail\n")
    assert "-A 'sentry-cli/" in run
    assert "--connect-timeout" in run and "--max-time" in run
    assert '"projects":["%s"]' in run and '"ref":"%s"' in run
    assert 'case "$created" in 200|201|208)' in run
    assert "/releases/${VERSION}/" in run and "dateReleased" in run
    assert '[ "$released" = 200 ] || fail' in run
    assert 'cat "$body"' in run, "a refused request prints Sentry's answer"


UNTRUSTED = re.compile(
    r"inputs\.|github\.(ref|head_ref|base_ref|event\.|actor)(?!_name\b)|github\.ref_name"
)
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
ALL_WORKFLOWS = sorted(WORKFLOWS.glob("*.yml"))


def _untrusted_in_run_blocks(doc: dict) -> list[str]:
    """Every attacker-influenced `${{ }}` expression found inside a `run:` body."""
    return [
        f"{name}: {expr.strip()}"
        for name, job in (doc.get("jobs") or {}).items()
        for run in _all_run_steps(job)
        for expr in EXPRESSION.findall(run)
        if UNTRUSTED.search(expr)
    ]


def test_untrusted_expressions_never_reach_a_run_script():
    """T-5588: in EVERY workflow, no `inputs.*`/ref/head_ref/event.*/actor expression
    (searched over the whole expression body) appears inside a `run:` block."""
    assert ALL_WORKFLOWS, "no workflows found"
    for path in ALL_WORKFLOWS:
        assert _untrusted_in_run_blocks(_load(path)) == [], path.name


def test_the_untrusted_expression_scan_catches_a_mutated_workflow():
    mutated = {"jobs": {"j": {"steps": [{"run": 'echo "${{ inputs.release_tag }}"'}]}}}
    assert _untrusted_in_run_blocks(mutated)
    # whole-expression search: the value is not at the start of the body
    late = {
        "jobs": {
            "j": {
                "steps": [
                    {
                        "run": "echo ${{ format('{0}', github.event.head_commit.message) }}"
                    }
                ]
            }
        }
    }
    assert _untrusted_in_run_blocks(late)
    ok = {"jobs": {"j": {"steps": [{"run": 'echo "${{ github.event_name }}"'}]}}}
    assert _untrusted_in_run_blocks(ok) == []


def test_release_tag_reaches_the_shell_through_env():
    steps = _jobs(RELEASE_GATE)["build-dist"]["steps"]
    step = next(s for s in steps if "assert-version" in s.get("run", ""))
    assert step["env"]["RELEASE_TAG"] == "${{ inputs.release_tag }}"
    assert '"$RELEASE_TAG"' in step["run"]


def test_the_pr_caller_grants_least_privilege_not_write_all():
    """T-5586: the caller grants exactly what release-gate.yml caps itself at."""
    granted = _jobs(TEST_CALLER)["release-gate"]["permissions"]
    assert granted == {"contents": "read", "id-token": "write"}
    assert granted == _load(RELEASE_GATE)["permissions"]


def test_w5_evidence_edge_is_present_and_required(gate_jobs):
    assert "release-evidence" in gate_jobs, (
        "W5's ledger job is missing; the aggregate would be green with no "
        "acceptance evidence behind it"
    )
    assert "release-evidence" in gate_jobs[AGGREGATE]["needs"]
    assert gate_jobs["release-evidence"]["if"] == "always()", (
        "without always(), a failed edge SKIPS the ledger instead of failing it"
    )


def test_the_ledger_job_needs_every_evidence_producing_job(gate_jobs):
    """It must validate every lane it aggregates — not a hand-picked subset."""
    producers = {
        name
        for name, job in gate_jobs.items()
        if name not in {AGGREGATE, "release-evidence", "plan"}
    }
    assert set(gate_jobs["release-evidence"]["needs"]) == producers


def test_the_ledger_does_not_replace_a_single_direct_edge(gate_jobs):
    """§2.5: `release-gate` needs the aggregate AND every child it validates."""
    gate_needs = set(gate_jobs[AGGREGATE]["needs"])
    for child in gate_jobs["release-evidence"]["needs"]:
        assert child in gate_needs, (
            f"{child!r} is only reachable through release-evidence; the gate must "
            f"keep its own direct edge so the ledger can never soften a red job"
        )


PLAN_OUTPUTS = {
    "unit-tests": "unit_tests",
    "coverage": "coverage",
    "integration": "integration",
    "transport": "transport",
    "offline-stealth": "offline_stealth",
    "install-smoke": "install_smoke",
}


def _expand_plan(plan: dict) -> set[str]:
    """The ledger keys a plan's matrices produce, named as the emit steps name them."""
    keys = set()
    for job, matrix in plan.items():
        if job == "install-smoke":
            keys |= {
                f"install-smoke/{kind}-{c['runner_os']}-{c['runner_arch']}"
                for kind in matrix["kind"]
                for c in matrix["cell"]
            }
            continue
        for c in matrix["include"]:
            suffix = f"-py{c['python-version']}" if "python-version" in c else ""
            keys.add(f"{job}/{c['runner_os']}-{c['runner_arch']}{suffix}")
    return keys


def test_every_declared_required_cell_emits_its_record(gate_jobs):
    """The ledger's required cells and the workflow's matrix cells are ONE set.

    A cell that runs but emits nothing would make the aggregate fail (missing
    child); a declared cell the workflow no longer has would too. This pins the
    two together so the failure surfaces here, in a unit test, instead of in CI.
    """
    emitting_jobs = {
        name
        for name, job in gate_jobs.items()
        for step in job.get("steps", [])
        if "release_evidence.py emit" in step.get("run", "")
    }
    declared_jobs = {spec.job for spec in release_evidence.REQUIRED_CELLS}
    assert emitting_jobs == declared_jobs, (
        f"jobs that emit but are not declared: {sorted(emitting_jobs - declared_jobs)}; "
        f"declared but never emit: {sorted(declared_jobs - emitting_jobs)}"
    )

    # The workflow holds no cell list: every matrix job reads the plan job's output,
    # which asks the ledger (T-6910). So the cells are the plan's, expanded the way
    # the emit steps name them, and the plan must reproduce the ledger exactly.
    for job, key in PLAN_OUTPUTS.items():
        assert gate_jobs[job]["strategy"]["matrix"] == (
            f"${{{{ fromJSON(needs.plan.outputs.{key}) }}}}"
        ), f"{job} must read its matrix from the plan job"
    yaml_cells = _expand_plan(release_evidence.plan_matrices("full")) | {
        f"{job}/default"
        for job in ("quality", "known-gaps", "build-dist", "package-verify")
    }
    assert yaml_cells == set(release_evidence.REQUIRED_KEYS), (
        f"workflow cells not in the ledger: "
        f"{sorted(yaml_cells - set(release_evidence.REQUIRED_KEYS))}; "
        f"ledger cells not in the workflow: "
        f"{sorted(set(release_evidence.REQUIRED_KEYS) - yaml_cells)}"
    )


def test_the_not_integration_suite_runs_once_per_os_and_python_cell(gate_jobs):
    """T-6149: `-m "not integration"` is never run twice on one (OS, python) cell.

    `unit-tests` and `coverage` used to both run the whole suite on py3.12 on
    every OS. `coverage` is now THE py3.12 run (with the coverage floor), so the
    two jobs' cells must be disjoint, and no other job may run the suite.
    """
    cells: dict[tuple[str, str], list[str]] = {}
    for name, job in gate_jobs.items():
        script = "\n".join(_all_run_steps(job))
        if 'pytest -m "not integration"' not in script:
            continue
        py_pinned = release_evidence.plan_matrices("full")[name]["include"]
        for c in py_pinned:
            py = c.get("python-version") or "3.12"
            cells.setdefault((c["runner_os"], py), []).append(name)
    doubled = {k: v for k, v in cells.items() if len(v) > 1}
    assert not doubled, f"the not-integration suite runs twice on: {doubled}"
    assert {n for v in cells.values() for n in v} == {"unit-tests", "coverage"}
    for os_ in ("Linux", "Windows", "macOS"):
        assert cells[(os_, "3.12")] == ["coverage"], (
            f"{os_} py3.12 must be run by the coverage job (floor + xml artifact)"
        )
    cov = "\n".join(_all_run_steps(gate_jobs["coverage"]))
    assert "--cov-fail-under=" in cov and "--cov-report=xml:coverage.xml" in cov


def _pytest_step(job: dict) -> str:
    (script,) = [s for s in _all_run_steps(job) if "pytest" in s]
    return " ".join(script.split())


def test_a_transport_node_runs_in_one_job_per_cell(gate_jobs):
    """Every `transport` node is also `integration`-marked, so `-m integration`
    ran each of them a second time on the Linux and Windows integration cells,
    after the `transport` job had run them there: about 10 of the 57 minutes of
    the Windows cell, against its 60-minute cap, and a second chance for any
    flake to send the whole gate round again. `integration` deselects
    `transport` on every OS; the `transport` job is where those nodes run.
    """
    integration = _pytest_step(gate_jobs["integration"])
    assert '-m "integration and not transport' in integration, integration
    assert "${{" not in integration.split(" -m ", 1)[1].split(" -v ", 1)[0]
    transport = _pytest_step(gate_jobs["transport"])
    assert "-m transport" in transport, transport
    # Same hang diagnostics as the integration cell now that these nodes run here only.
    assert "--timeout=300 -o faulthandler_timeout=330" in transport, transport
    # Nothing is lost: every cell the transport job skips is one where the
    # integration job deselected transport before this change too (macOS, F-773).
    for tier in (release_evidence.PR_TIER, release_evidence.FULL_TIER):
        plan = release_evidence.plan_matrices(tier)
        ran = {c["runner_os"] for c in plan["integration"]["include"]}
        kept = {c["runner_os"] for c in plan["transport"]["include"]}
        assert ran - kept <= {"macOS"}, (tier, ran, kept)


def test_the_integration_lane_runs_no_stealth_and_no_live_test(gate_jobs):
    """`tests/test_stealth.py` marks its whole module `stealth` AND `integration`,
    so `-m integration` ran every offline stealth probe a second time on each cell
    (the `offline-stealth` job runs them), and selected its `online` live-detector
    test, which pyproject's marker says is "excluded from every default run and
    the release gate" (Codex review). The integration lane deselects both; the
    `offline-stealth` job runs on every cell the integration job runs on.
    """
    integration = _pytest_step(gate_jobs["integration"])
    expr = '-m "integration and not transport and not stealth and not online"'
    assert expr in integration, integration
    for tier in (release_evidence.PR_TIER, release_evidence.FULL_TIER):
        plan = release_evidence.plan_matrices(tier)
        ran = {c["runner_os"] for c in plan["integration"]["include"]}
        kept = {c["runner_os"] for c in plan["offline-stealth"]["include"]}
        assert ran <= kept, (tier, ran, kept)
    assert '-m "stealth and not online"' in _pytest_step(gate_jobs["offline-stealth"])


def test_the_pre_push_lane_is_bounded_like_the_unit_cell(gate_jobs):
    """The pre-push hook runs the unit cell's suite under the unit cell's bounds.

    It ran plain pytest, so a test that stalls mid-run (the 21-minute pre-push
    hang in conftest's sse_starlette note) held the push with no test named,
    where CI ends it at 600 s naming the node. (The contract drift check needs
    no line of its own: `tests/test_release_contract.py` runs it in this lane,
    with a diff.) `--timeout` is pytest-timeout's, from the `test` extra, so the
    hook's setup hint names the extras.
    """
    hook = (Path(__file__).resolve().parent.parent / ".husky" / "pre-push").read_text(
        encoding="utf-8"
    )
    (unit,) = [s for s in _all_run_steps(gate_jobs["unit-tests"]) if "pytest" in s]
    unit = " ".join(unit.split())
    for flag in (
        '-m "not integration"',
        "--timeout=600",
        "-o faulthandler_timeout=630",
    ):
        assert flag in unit, (flag, unit)
        assert flag in hook, (flag, hook)
    assert "uv sync --extra test --extra dev" in hook


def test_every_emitting_job_uploads_what_it_emitted(gate_jobs):
    for name, job in gate_jobs.items():
        steps = job.get("steps", [])
        if not any("release_evidence.py emit" in s.get("run", "") for s in steps):
            continue
        uploads = [
            s
            for s in steps
            if (
                str(s.get("uses", "")).startswith("actions/upload-artifact")
                or str(s.get("uses", "")).startswith("DevinoSolutions/artifact/upload")
            )
            and s.get("with", {}).get("path") == "release-evidence"
        ]
        assert uploads, f"job {name!r} emits a record but never uploads it"
        assert uploads[0]["with"]["if-no-files-found"] == "error", (
            f"job {name!r} would upload nothing silently"
        )


def test_the_contract_drift_check_runs_in_the_gate(gate_jobs):
    script = "\n".join(_all_run_steps(gate_jobs["quality"]))
    assert "gen_release_contract.py --check" in script, (
        "a generated contract that nothing re-renders is a stale promise"
    )


def test_pytest_lanes_write_the_junit_the_ledger_hashes(gate_jobs):
    for job in (
        "unit-tests",
        "coverage",
        "integration",
        "transport",
        "offline-stealth",
    ):
        script = "\n".join(_all_run_steps(gate_jobs[job]))
        assert "--junitxml=junit.xml" in script, (
            f"{job!r} records pytest evidence but produces no JUnit report to hash"
        )
        assert "junit_family=xunit1" in script, (
            f"{job!r} would write a report with no `file` attribute, so its node "
            f"ids could only be guessed — the ledger rejects guesses"
        )


# ---------------------------------------------------------------------------
# W6: the scheduled canary observes; it never gates and never reaches outward.
#
# Every property below is one the plan states in prose and nothing else would
# enforce. The dangerous direction of drift is uniform — a canary slowly
# acquiring gate authority, or a notification step, or a duplicated copy of the
# gate's job bodies — so each is pinned rather than trusted to a comment.
# ---------------------------------------------------------------------------
CANARY = WORKFLOWS / "canary.yml"

#: Anything that mutates state outside the run or notifies a human/service. The
#: plan's words: "no issue, PR-comment, webhook, email, chat, third-party upload,
#: or write-token step".
OUTWARD_TOKENS = (
    "gh issue",
    "gh pr",
    "gh release",
    "github-script",
    "create-or-update-comment",
    "create-issue",
    "softprops/action-gh-release",
    "slack",
    "discord",
    "webhook",
    "mailto",
    "curl -X POST",
    "curl --request POST",
    "pypi",
    "codecov",
    "git push",
)


@pytest.fixture(scope="module")
def canary_jobs() -> dict:
    return _jobs(CANARY)


def test_the_canary_is_scheduled_and_manually_dispatchable():
    doc = _load(CANARY)
    # `on:` parses as the boolean True in YAML 1.1; accept either spelling.
    triggers = doc.get("on", doc.get(True))
    assert "schedule" in triggers, "a canary with no schedule observes nothing"
    assert "workflow_dispatch" in triggers, (
        "a human must be able to run the observation on demand"
    )
    assert "pull_request" not in triggers and "push" not in triggers, (
        "the canary must not run on PRs or pushes — that is how an informational "
        "lane silently becomes a de-facto gate"
    )


def test_the_canary_reuses_the_gate_instead_of_restating_it(canary_jobs):
    """W1/W4 semantics live in release-gate.yml only — never a second copy."""
    callers = {
        name
        for name, job in canary_jobs.items()
        if str(job.get("uses", "")).endswith("release-gate.yml")
    }
    assert callers, (
        "the canary's deterministic half must CALL the reusable gate; a local "
        "re-implementation of W1/W4 would be a second source of truth"
    )
    for name, job in canary_jobs.items():
        script = "\n".join(_all_run_steps(job))
        for selector in ("-m transport", '-m "transport', "stealth and not online"):
            assert selector not in script, (
                f"canary job {name!r} re-selects a GATING lane ({selector!r}) in "
                f"its own steps; those bodies belong to release-gate.yml alone"
            )


def test_the_canary_has_no_write_permission_anywhere():
    doc = _load(CANARY)
    # `id-token: write` is not a repository write scope: it only lets the job
    # mint an OIDC token, which DevinoSolutions/artifact exchanges for
    # short-lived credentials on the self-hosted artifact store.
    assert doc["permissions"] == {"contents": "read", "id-token": "write"}, (
        "the canary is read-only by construction, not by convention"
    )
    for name, job in doc["jobs"].items():
        perms = job.get("permissions")
        if perms is None:
            continue
        assert "write" not in str(
            {k: v for k, v in dict(perms).items() if k != "id-token"}
        ), f"canary job {name!r} requests write permission: {perms}"


def test_the_canary_never_reaches_outside_the_run():
    text = CANARY.read_text(encoding="utf-8").lower()
    # The header comment names these tokens to say they are absent; strip comment
    # lines so the prose describing the rule cannot fail the rule.
    body = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    for token in OUTWARD_TOKENS:
        assert token not in body, (
            f"canary.yml contains {token!r} — W6 forbids external mutation and "
            f"notification of every kind, including a well-meant alert"
        )


def test_the_live_half_cannot_fail_the_run(canary_jobs):
    live = [
        (name, job)
        for name, job in canary_jobs.items()
        if "online" in "\n".join(_all_run_steps(job))
    ]
    assert live, "no job observes the live corpus — the informational half is missing"
    for name, job in live:
        assert job.get("continue-on-error") is True, (
            f"canary job {name!r} observes live pages without continue-on-error; "
            f"a vendor result change would then gate"
        )
        script = "\n".join(_all_run_steps(job))
        assert "exit 0" in script, (
            f"canary job {name!r} must capture the live exit code rather than "
            f"propagate it — continue-on-error alone leaves the cell red-looking"
        )
        assert "INFORMATIONAL" in script, (
            f"canary job {name!r} must LABEL its live result informational in the "
            f"log; an unlabelled result gets cited as evidence"
        )


def test_the_deterministic_half_is_not_marked_non_gating(canary_jobs):
    """Local fixture failures must stay red — that half is the honest signal."""
    for name, job in canary_jobs.items():
        if str(job.get("uses", "")).endswith("release-gate.yml"):
            assert not job.get("continue-on-error"), (
                f"canary job {name!r} calls the deterministic gate but absorbs its "
                f"failure; plan_RELEASE 2.6 requires local failures to be red"
            )


# ---------------------------------------------------------------------------
# F-819: every resolved identity is a frozen identity.
# ---------------------------------------------------------------------------
def test_every_chrome_identity_resolution_freezes_the_updater_first():
    """An unfrozen `resolve_chrome.py` reads an identity the runner may replace.

    GitHub's macOS images let Keystone upgrade Chrome Stable mid-run, so a job
    that resolves the identity and later launches the browser can compare two
    different binaries (PR #64: CDP said 151.x, the artifact said 150.x). The
    flag is what makes the reading durable for the rest of the job, so a job
    that resolves without it is resolving something it cannot rely on.
    """
    for path in (RELEASE_GATE, CANARY):
        for name, job in _jobs(path).items():
            for run in _all_run_steps(job):
                if "resolve_chrome.py" not in run:
                    continue
                assert "--freeze-updater" in run, (
                    f"{path.name} job {name!r} resolves the Chrome identity "
                    f"without freezing the updater first: {run.strip()!r}"
                )


def test_the_canary_is_not_wired_into_the_gate(gate_jobs):
    """Nothing in the required check may depend on an observation lane."""
    for name, job in gate_jobs.items():
        assert "canary" not in str(job.get("uses", "")), (
            f"gate job {name!r} calls the canary; an informational lane must "
            f"never sit inside the required check"
        )
        assert "canary" not in str(job.get("needs", "")), (
            f"gate job {name!r} needs the canary"
        )


# ---------------------------------------------------------------------------
# One way to name an action: a full commit SHA (F-971).
# ---------------------------------------------------------------------------
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def _third_party_uses(path: Path) -> list[str]:
    """Every `uses:` ref in a workflow that is not a local `./` action."""
    refs: list[str] = []
    for job in _jobs(path).values():
        if "uses" in job:
            refs.append(job["uses"])
        refs.extend(step["uses"] for step in job.get("steps", []) if "uses" in step)
    return [ref for ref in refs if not ref.startswith("./")]


def test_every_third_party_action_is_pinned_to_a_full_sha():
    """A floating tag is a second way to name an action, and it hides a stale fix.

    `DevinoSolutions/artifact@v1` stayed on a commit with no retries and no
    fallback for the `mc` binary after v1.2.1 fixed both, so every upload step
    failed when dl.min.io began answering 410 (F-971). Pinning by SHA makes the
    version a reviewed change instead of whatever the tag points at today.
    """
    floating = {
        f"{path.name}: {ref}"
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for ref in _third_party_uses(path)
        if not _FULL_SHA.match(ref.partition("@")[2])
    }
    assert not floating, (
        f"these actions are not pinned to a 40-hex commit SHA: {sorted(floating)}"
    )


def test_canary_runs_never_cancel_each_other_and_publish_has_no_group():
    """T-9271: two scheduled runs share one group and nothing is cancelled; a
    manual dispatch gets a group of its own (its run id), so it cannot queue behind
    or replace the schedule. The group is in the caller, never in release-gate.yml
    or publish.yml (a tag publish must never be cancelled or queued)."""
    conc = _load(CANARY)["concurrency"]
    assert conc["cancel-in-progress"] is False
    assert conc["group"] == (
        "canary-${{ github.event_name == 'schedule' && 'schedule' || github.run_id }}"
        "-${{ github.ref }}"
    )
    assert "concurrency" not in _load(PUBLISH)
    assert "concurrency" not in _load(RELEASE_GATE)
