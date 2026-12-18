from agent_orchestrator.pipeline import Orchestrator


def test_stage_machine_success_and_failure():
    def ok(ctx):
        ctx.data["x"] = 1

    def boom(ctx):
        raise RuntimeError("stage exploded")

    orch = Orchestrator(stages=[("a", ok), ("b", ok)])
    ctx = orch.execute("run-t1", "prj-t", {"kind": "test"})
    assert ctx.run.result == "success"
    assert [s.status for s in ctx.run.stages] == ["ok", "ok"]
    assert ctx.run.totals["cost_usd"] == 0.0

    orch2 = Orchestrator(stages=[("a", ok), ("b", boom), ("c", ok)])
    ctx2 = orch2.execute("run-t2", "prj-t", {"kind": "test"})
    assert ctx2.run.result == "failed"
    assert len(ctx2.run.stages) == 2  # stopped at failure
