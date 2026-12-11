"""Eval harness tests. The model is the scripted policy (no LLM); tool transport is real MCP."""
import asyncio

import mlflow
import pytest

from ledger_agent.evals.questions import QUESTIONS
from ledger_agent.evals.run import evaluate, log


@pytest.fixture(scope="module")
def results(data_dir):
    names = ["baseline", "wrong-tools-lifo", "wrong-tools-strict-as-of", "flaky-model-guard-on",
             "flaky-model-guard-off", "flaky-no-recover-guard-on"]
    return {n: asyncio.run(evaluate(str(data_dir), n)) for n in names}


def test_question_set_size():
    assert len(QUESTIONS) >= 30


def test_baseline_matches_independent_reference_on_every_question(results):
    m = results["baseline"]["metrics"]
    assert m["correct"] == m["n_questions"] == len(QUESTIONS) and m["guard_rejections"] == 0


def test_eval_catches_deliberately_wrong_tools_that_the_guard_cannot(results):
    for name in ("wrong-tools-lifo", "wrong-tools-strict-as-of"):
        m = results[name]["metrics"]
        assert m["exact_match_accuracy"] < results["baseline"]["metrics"]["exact_match_accuracy"]
        assert m["wrong_answers_shipped"] > 0 and m["guard_rejections"] == 0   # grounded but wrong


def test_guard_stops_every_fabricated_number(results):
    on, off = results["flaky-model-guard-on"]["metrics"], results["flaky-model-guard-off"]["metrics"]
    assert off["ungrounded_answers_shipped"] > 0 and off["exact_match_accuracy"] < 1
    assert on["ungrounded_answers_shipped"] == 0 and on["guard_rejections"] == off["ungrounded_answers_shipped"]
    assert on["exact_match_accuracy"] == 1.0


def test_non_recovering_model_abstains_instead_of_shipping_wrong_numbers(results):
    m = results["flaky-no-recover-guard-on"]["metrics"]
    assert m["abstentions"] > 0 and m["wrong_answers_shipped"] == 0 and m["ungrounded_answers_shipped"] == 0


def test_runs_are_logged_to_mlflow(results, tmp_path):
    uri = f"sqlite:///{tmp_path}/m.db"
    run_id = log(results["baseline"], uri)
    run = mlflow.MlflowClient(uri).get_run(run_id)
    assert run.data.metrics["exact_match_accuracy"] == 1.0
    assert run.data.params["tool_transport"] == "MCP stdio"
    assert mlflow.MlflowClient(uri).list_artifacts(run_id)
