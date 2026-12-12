"""Domain contract tests for v2."""
from __future__ import annotations

import unittest

from pydantic import ValidationError

from v2.domain.models import (
    Decision,
    OpenItem,
    OutputSpec,
    Plan,
    Requirement,
    RequirementItem,
    SourceRef,
    Specification,
    TaskContract,
)
from v2.domain.validation import assert_disjoint_writes, validate_plan, validate_spec


def requirement() -> Requirement:
    return Requirement(
        id="REQ-01",
        version=1,
        markdown="single page todo",
        items=[
            RequirementItem(id="REQ-01", title="单文件静态待办", text="只交付 index.html"),
        ],
    )


def spec(status: str = "confirmed", open_items=None) -> Specification:
    return Specification(
        id="SPEC-01",
        version=1,
        status=status,
        requirement_ref=SourceRef(id="REQ-01", version=1),
        decisions=[
            Decision(
                id="DEC-01",
                scope="交付形态",
                choice="只交付 index.html",
                reason="需求要求",
                requirement_ids=["REQ-01"],
            )
        ],
        open_items=open_items or [],
    )


def task(task_id: str, depends=None, paths=None) -> TaskContract:
    paths = paths or [f"{task_id}.html"]
    return TaskContract(
        id=task_id,
        title=f"任务 {task_id}",
        phase="development",
        role="develop",
        depends_on=depends or [],
        write_paths=paths,
        outputs=[OutputSpec(id="OUT-01", path=paths[0])],
        requirement_ids=["REQ-01"],
        decision_ids=["DEC-01"],
        completion_condition="产物存在且测试通过",
    )


class ModelTests(unittest.TestCase):
    def test_requirement_items_must_be_unique(self):
        with self.assertRaises(ValidationError):
            Requirement(
                id="REQ-01",
                markdown="x",
                items=[
                    RequirementItem(id="REQ-01", title="a", text="a"),
                    RequirementItem(id="REQ-01", title="b", text="b"),
                ],
            )

    def test_confirmed_spec_cannot_have_blocking_open_item(self):
        with self.assertRaises(ValidationError):
            spec(open_items=[OpenItem(id="OPEN-01", question="选哪个", blocking=True)])

    def test_output_must_be_in_write_paths(self):
        with self.assertRaises(ValidationError):
            TaskContract(
                id="T1",
                title="x",
                phase="development",
                role="develop",
                write_paths=["a.py"],
                outputs=[OutputSpec(id="OUT-01", path="b.py")],
                completion_condition="ok",
            )

    def test_plan_rejects_unknown_dependency(self):
        plan = Plan(
            id="PLAN-01",
            spec_ref=SourceRef(id="SPEC-01", version=1),
            tasks=[task("T1", depends=["T9"])],
        )
        with self.assertRaises(ValueError):
            validate_plan(plan, {"REQ-01"}, {"DEC-01"})

    def test_plan_rejects_cycle(self):
        plan = Plan(
            id="PLAN-01",
            spec_ref=SourceRef(id="SPEC-01", version=1),
            tasks=[task("T1", depends=["T2"]), task("T2", depends=["T1"])],
        )
        with self.assertRaises(ValueError):
            validate_plan(plan, {"REQ-01"}, {"DEC-01"})

    def test_plan_requires_requirement_coverage(self):
        plan = Plan(
            id="PLAN-01",
            spec_ref=SourceRef(id="SPEC-01", version=1),
            tasks=[task("T1")],
        )
        with self.assertRaises(ValueError):
            validate_plan(plan, {"REQ-01", "REQ-02"}, {"DEC-01"})

    def test_valid_plan(self):
        plan = Plan(
            id="PLAN-01",
            spec_ref=SourceRef(id="SPEC-01", version=1),
            tasks=[task("T1"), task("T2", depends=["T1"])],
        )
        validate_plan(plan, {"REQ-01"}, {"DEC-01"})
        assert_disjoint_writes(plan)

    def test_parallel_write_conflict(self):
        plan = Plan(
            id="PLAN-01",
            spec_ref=SourceRef(id="SPEC-01", version=1),
            tasks=[task("T1", paths=["index.html"]), task("T2", paths=["index.html"])],
        )
        validate_plan(plan, {"REQ-01"}, {"DEC-01"})
        with self.assertRaises(ValueError):
            assert_disjoint_writes(plan)


if __name__ == "__main__":
    unittest.main()
