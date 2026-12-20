"""Concurrency of the Repository Checks workflow.

A new push to a pull request, or the closing of that pull request, cancels
the pull request's earlier run. A merge_group, push, schedule or
workflow_dispatch run is never cancelled by any event, never queued behind
another run, and never replaced as a pending run.

GitHub cancels an in-progress run only when the NEW run in the same
concurrency group has `cancel-in-progress` true, and it replaces a pending run
whenever a new run joins the same group. So the checks below evaluate the real
`concurrency` and job `if` expressions for many event contexts, with a small
evaluator of the GitHub expression subset the workflow uses, and the mutant
test proves that each check can fail.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/repository-checks.yml"
PR_ACTIONS = ("opened", "synchronize", "reopened", "closed")
HEAVY_JOBS = ("workflow-toolchain", "validate")
SHA = "a" * 40


# A small evaluator for the GitHub expression subset the workflow uses -------

_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>\d+)|(?P<op>==|!=|&&|\|\||!|\(|\)|,)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z_][A-Za-z0-9_\-]*)*))"
)


def _tokens(text: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        assert match and match.end() > pos, f"cannot parse expression at: {text[pos:]!r}"
        pos = match.end()
        kind = match.lastgroup
        out.append((kind, match.group(kind)))
    return out


def _truthy(value: object) -> bool:
    return value not in (None, False, 0, "")


def _number(value: object) -> float:
    if value is None or value is False:
        return 0.0
    if value is True:
        return 1.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip() or "0")
    except ValueError:
        return float("nan")


def _equal(left: object, right: object) -> bool:
    # GitHub: strings compare without case; values of different types are
    # coerced to numbers first (so `true == 'true'` is false: 1 == NaN).
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if type(left) is type(right):
        return left == right
    return _number(left) == _number(right)


class _Parser:
    def __init__(self, text: str, context: dict, status: dict) -> None:
        self.tokens = _tokens(text)
        self.pos = 0
        self.context = context
        self.status = status

    def peek(self) -> str | None:
        return self.tokens[self.pos][1] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def parse(self) -> object:
        value = self.or_()
        assert self.pos == len(self.tokens), f"trailing tokens: {self.tokens[self.pos:]}"
        return value

    def or_(self) -> object:
        value = self.and_()
        while self.peek() == "||":
            self.take()
            right = self.and_()
            value = value if _truthy(value) else right
        return value

    def and_(self) -> object:
        value = self.compare()
        while self.peek() == "&&":
            self.take()
            right = self.compare()
            value = right if _truthy(value) else value
        return value

    def compare(self) -> object:
        # `!` binds tighter than `==` and `!=`, as in GitHub's operator table.
        value = self.unary()
        if self.peek() in ("==", "!="):
            op = self.take()[1]
            right = self.unary()
            same = _equal(value, right)
            return same if op == "==" else not same
        return value

    def unary(self) -> object:
        if self.peek() == "!":
            self.take()
            return not _truthy(self.unary())
        return self.primary()

    def primary(self) -> object:
        kind, text = self.take()
        if text == "(":
            value = self.or_()
            assert self.take()[1] == ")"
            return value
        if kind == "str":
            return text[1:-1].replace("''", "'")
        if kind == "num":
            return int(text)
        assert kind == "name", text
        if self.peek() == "(":
            self.take()
            args = []
            while self.peek() != ")":
                args.append(self.or_())
                if self.peek() == ",":
                    self.take()
            self.take()
            return self.call(text, args)
        if text in ("true", "false"):
            return text == "true"
        if text == "null":
            return None
        value: object = self.context
        for part in text.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def call(self, name: str, args: list) -> object:
        if name == "format":
            template, *values = args
            return re.sub(
                r"\{(\d+)\}",
                lambda m: "" if values[int(m.group(1))] is None else str(values[int(m.group(1))]),
                template,
            )
        if name in ("success", "always", "cancelled", "failure"):
            return self.status[name]
        raise AssertionError(f"unsupported function {name}")


def evaluate(value: object, context: dict, status: dict | None = None) -> object:
    """Evaluate a workflow value: `${{ expr }}`, a bare `if` expression, or a literal."""
    status = status or {"success": True, "always": True, "cancelled": False, "failure": False}
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r"\s*\$\{\{(.*)\}\}\s*", value, re.DOTALL)
    return _Parser(match.group(1) if match else value, context, status).parse()


def test_the_evaluator_follows_github_operators() -> None:
    context = {"github": {"event_name": "push", "event": {}}}
    cases = {
        "github.event_name == 'PUSH'": True,
        "!github.event_name == false": True,  # (!'push') == false
        "!(github.event_name == 'push')": False,
        "true == 'true'": False,
        "github.missing == null": True,
        "github.event.action != 'closed'": True,
        "github.event_name == 'pull_request' && 'a' || 'b'": "b",
        "format('x-{0}-{1}', github.missing, 7)": "x--7",
    }
    for expression, expected in cases.items():
        assert evaluate(expression, context) == expected, expression


# Event contexts --------------------------------------------------------------


def pull_request(number: int | None, action: str, run_id: int) -> dict:
    return {
        "github": {
            "event_name": "pull_request",
            "event": {"action": action, "pull_request": {"number": number}},
            "run_id": run_id,
            "sha": SHA,
            "ref": f"refs/pull/{number}/merge",
            "head_ref": "feature",
        },
        "needs": {"validate": {"result": "failure"}},
    }


def other(event_name: str, run_id: int) -> dict:
    action = {"merge_group": "checks_requested"}.get(event_name)
    event = {"action": action} if action else {}
    ref = "refs/heads/gh-readonly-queue/main/pr-1" if event_name == "merge_group" else "refs/heads/main"
    return {
        "github": {
            "event_name": event_name,
            "event": event,
            "run_id": run_id,
            "sha": SHA,
            "ref": ref,
            "head_ref": "",
        },
        "needs": {"validate": {"result": "failure"}},
    }


PROTECTED_EVENTS = ("merge_group", "push", "schedule", "workflow_dispatch")
# Run ids are unique, like GitHub's. Some equal a pull request number (1, 2, 7)
# on purpose, so a key that drops its event prefix is caught.
PROTECTED_RUNS = [
    other(event, run_id)
    for event, run_ids in zip(PROTECTED_EVENTS, ((1, 2), (7, 3), (4, 5), (6, 8)))
    for run_id in run_ids
]
PR_RUNS = [
    pull_request(number, action, 1000 + index)
    for index, (number, action) in enumerate(itertools.product((1, 2, 7), PR_ACTIONS))
] + [
    # If a payload ever lacked the number, the run must still not touch a
    # protected run (it would only share the group of other such runs).
    pull_request(None, action, 2000 + index)
    for index, action in enumerate(PR_ACTIONS)
]


# Workflow model --------------------------------------------------------------


def load(text: str | None = None) -> dict:
    return yaml.safe_load(WORKFLOW.read_text() if text is None else text)


def triggers(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as True.
    return workflow.get("on", workflow.get(True))


def group(workflow: dict, context: dict) -> str:
    if "concurrency" not in workflow:
        # No group: the run is alone, like a group of its own.
        return f"no-group-{id(context)}"
    value = evaluate(workflow["concurrency"]["group"], context)
    assert isinstance(value, str) and value, value
    return value


def cancel_in_progress(workflow: dict, context: dict) -> bool:
    if "concurrency" not in workflow:
        return False
    return _truthy(evaluate(workflow["concurrency"]["cancel-in-progress"], context))


def cancels(workflow: dict, new: dict, old: dict) -> bool:
    """True when starting `new` cancels the in-progress run `old`."""
    return cancel_in_progress(workflow, new) and group(workflow, new) == group(workflow, old)


def shares_group(workflow: dict, new: dict, old: dict) -> bool:
    """A shared group queues `new` behind `old`, or replaces `old` while it is pending."""
    return group(workflow, new) == group(workflow, old)


def job_runs(workflow: dict, job: str, context: dict) -> bool:
    condition = workflow["jobs"][job].get("if")
    return True if condition is None else _truthy(evaluate(condition, context))


def different(a: dict, b: dict) -> bool:
    return a is not b


# Checks (each one is also run against mutants) ---------------------------------


def check_merge_group_run_is_not_cancellable_by_a_pull_request_event(workflow: dict) -> None:
    # Known-bad first: before this change it held only because there was no
    # concurrency at all; a key or condition mutant must fail here.
    for old in (run for run in PROTECTED_RUNS if run["github"]["event_name"] == "merge_group"):
        for new in PR_RUNS:
            assert not cancels(workflow, new, old), (new["github"], old["github"])
            assert not shares_group(workflow, new, old), (new["github"], old["github"])


def check_push_and_schedule_runs_are_not_cancellable(workflow: dict) -> None:
    for old in PROTECTED_RUNS:
        for new in PR_RUNS + PROTECTED_RUNS:
            if different(new, old):
                assert not cancels(workflow, new, old), (new["github"], old["github"])
                assert not shares_group(workflow, new, old), (new["github"], old["github"])


def check_protected_runs_never_cancel(workflow: dict) -> None:
    for run in PROTECTED_RUNS:
        assert cancel_in_progress(workflow, run) is False, run["github"]


def check_a_pull_request_run_cancels_the_earlier_run_of_the_same_pull_request(workflow: dict) -> None:
    for number in (1, 2, 7):
        for old_action, new_action in itertools.product(PR_ACTIONS, PR_ACTIONS):
            old = pull_request(number, old_action, 11)
            new = pull_request(number, new_action, 12)
            assert cancels(workflow, new, old), (new_action, old_action, number)


def check_pull_requests_do_not_cancel_each_other(workflow: dict) -> None:
    for new, old in itertools.product(PR_RUNS, PR_RUNS):
        if new["github"]["event"]["pull_request"]["number"] != old["github"]["event"]["pull_request"]["number"]:
            assert not cancels(workflow, new, old), (new["github"], old["github"])


def check_a_closed_run_skips_every_job(workflow: dict) -> None:
    for number in (1, 2, 7):
        context = pull_request(number, "closed", 5)
        for job in workflow["jobs"]:
            assert not job_runs(workflow, job, context), job
        # Each heavy job states the skip itself, not only through `needs`.
        for job in HEAVY_JOBS:
            assert "closed" in str(workflow["jobs"][job].get("if", "")), job


def check_every_other_run_validates(workflow: dict) -> None:
    for context in PROTECTED_RUNS + [run for run in PR_RUNS if run["github"]["event"]["action"] != "closed"]:
        for job in HEAVY_JOBS:
            assert job_runs(workflow, job, context), (job, context["github"])


def check_triggers(workflow: dict) -> None:
    on = triggers(workflow)
    assert on["pull_request"] == {
        "branches": ["main"],
        "types": ["opened", "synchronize", "reopened", "closed"],
    }
    assert on["push"] == {"branches": ["main"]}
    assert on["merge_group"] == {"types": ["checks_requested"]}
    assert "schedule" in on and "workflow_dispatch" in on


def check_concurrency_lives_only_at_workflow_level(workflow: dict) -> None:
    assert set(workflow["concurrency"]) == {"group", "cancel-in-progress"}
    for name, job in workflow["jobs"].items():
        assert "concurrency" not in job, name


CHECKS = [value for name, value in sorted(globals().items()) if name.startswith("check_")]


def failures(text: str) -> list[str]:
    try:
        workflow = load(text)
    except yaml.YAMLError as error:
        return [f"yaml: {error}"]
    found = []
    for check in CHECKS:
        try:
            check(workflow)
        except (AssertionError, KeyError, TypeError) as error:
            found.append(f"{check.__name__}: {error!r}"[:200])
    return found


# Tests -------------------------------------------------------------------------


def test_a_merge_group_run_is_not_cancellable_by_a_pull_request_event() -> None:
    check_merge_group_run_is_not_cancellable_by_a_pull_request_event(load())


def test_push_schedule_and_dispatch_runs_are_never_cancelled_or_queued() -> None:
    check_push_and_schedule_runs_are_not_cancellable(load())
    check_protected_runs_never_cancel(load())


def test_a_push_or_close_cancels_the_same_pull_requests_earlier_run_only() -> None:
    check_a_pull_request_run_cancels_the_earlier_run_of_the_same_pull_request(load())
    check_pull_requests_do_not_cancel_each_other(load())


def test_a_closed_pull_request_starts_nothing_heavy() -> None:
    check_a_closed_run_skips_every_job(load())
    check_every_other_run_validates(load())


def test_triggers_and_placement() -> None:
    check_triggers(load())
    check_concurrency_lives_only_at_workflow_level(load())


def test_the_real_workflow_passes_every_check() -> None:
    assert failures(WORKFLOW.read_text()) == []


GROUP_EXPR = (
    "github.event_name == 'pull_request' && format('repository-checks-pr-{0}', "
    "github.event.pull_request.number) || format('repository-checks-run-{0}', github.run_id)"
)
CANCEL_LINE = "cancel-in-progress: ${{ github.event_name == 'pull_request' }}"
SKIP_EXPR = "github.event_name != 'pull_request' || github.event.action != 'closed'"
MUTANTS = {
    # cancel-in-progress (the event condition of the new run)
    "cancel always": (CANCEL_LINE, "cancel-in-progress: true"),
    "cancel inverted": (CANCEL_LINE, "cancel-in-progress: ${{ github.event_name != 'pull_request' }}"),
    "cancel merge groups too": (
        CANCEL_LINE,
        "cancel-in-progress: ${{ github.event_name == 'pull_request' || github.event_name == 'merge_group' }}",
    ),
    "cancel pull_request_target": (
        CANCEL_LINE,
        "cancel-in-progress: ${{ github.event_name == 'pull_request_target' }}",
    ),
    "cancel never": (CANCEL_LINE, "cancel-in-progress: false"),
    # group key
    "group event inverted": (
        "github.event_name == 'pull_request' && format(",
        "github.event_name != 'merge_group' && format(",
    ),
    "group event pull_request_target": (
        "github.event_name == 'pull_request' && format(",
        "github.event_name == 'pull_request_target' && format(",
    ),
    "group run key is the sha": ("github.run_id) }}", "github.sha) }}"),
    "group run key is the ref": ("github.run_id) }}", "github.ref) }}"),
    "group run key constant": (
        "format('repository-checks-run-{0}', github.run_id)",
        "'repository-checks-run'",
    ),
    "group run prefix equals pr prefix": (
        "format('repository-checks-run-{0}', github.run_id)",
        "format('repository-checks-pr-{0}', github.run_id)",
    ),
    "group pr key is the run id": ("github.event.pull_request.number)", "github.run_id)"),
    "group pr key is the sha": ("github.event.pull_request.number)", "github.sha)"),
    "group pr key missing": (
        "format('repository-checks-pr-{0}', github.event.pull_request.number)",
        "'repository-checks-pr'",
    ),
    "group pr key is the ref": ("github.event.pull_request.number)", "github.head_ref)"),
    "group one for all": (GROUP_EXPR, "'repository-checks'"),
    # closed handling
    "closed type dropped": (
        "types: [opened, synchronize, reopened, closed]",
        "types: [opened, synchronize, reopened]",
    ),
    "default types dropped": ("types: [opened, synchronize, reopened, closed]", "types: [closed]"),
    "skip inverted": (SKIP_EXPR, "github.event_name != 'pull_request' || github.event.action == 'closed'"),
    "skip and for or": (SKIP_EXPR, "github.event_name != 'pull_request' && github.event.action != 'closed'"),
    "skip wrong action": (SKIP_EXPR, "github.event_name != 'pull_request' || github.event.action != 'close'"),
    "skip only by event": (SKIP_EXPR, "github.event_name != 'pull_request'"),
}


def apply(text: str, old: str, new: str, every: bool) -> str:
    assert old in text, f"mutant anchor not found: {old!r}"
    return text.replace(old, new) if every else text.replace(old, new, 1)


def test_every_mutant_is_killed() -> None:
    text = WORKFLOW.read_text()
    survivors = []
    for name, (old, new) in MUTANTS.items():
        if failures(apply(text, old, new, every=True)) == []:
            survivors.append(name)
    # The skip of each heavy job must be its own: drop one `if` at a time.
    for job in HEAVY_JOBS:
        line = f"    if: ${{{{ {SKIP_EXPR} }}}}\n"
        start = text.index(f"\n  {job}:\n")
        at = text.index(line, start)
        if failures(text[:at] + text[at + len(line):]) == []:
            survivors.append(f"{job} skip removed")
    # Dropping the concurrency block must fail too.
    block = text.index("\nconcurrency:\n")
    end = text.index("\njobs:\n")
    if failures(text[:block] + "\n" + text[end:]) == []:
        survivors.append("concurrency removed")
    assert survivors == [], survivors


if __name__ == "__main__":
    for name, test in sorted(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
