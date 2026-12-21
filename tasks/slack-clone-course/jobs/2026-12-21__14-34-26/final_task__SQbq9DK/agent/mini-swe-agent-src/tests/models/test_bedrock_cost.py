"""Cost tracking for models litellm cannot price (a Bedrock inference-profile ARN): milestone 4 fix."""

import pytest
from litellm import ModelResponse, Usage

from minisweagent.models.litellm_model import LitellmModel
from minisweagent.models.litellm_textbased_model import LitellmTextbasedModel

ARN = "bedrock/converse/arn:aws:bedrock:us-east-1:000000000000:application-inference-profile/abcdefghijkl"
PRICES = {"input_cost_per_token": 2.2e-07, "output_cost_per_token": 1.32e-06}


def response(prompt=16691, completion=1652, cached=15810, write=879):
    r = ModelResponse(model=ARN.split("/", 2)[2], choices=[{"message": {"role": "assistant", "content": "x"}, "finish_reason": "stop", "index": 0}])
    r.usage = Usage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion,
                    prompt_tokens_details={"cached_tokens": cached, "text_tokens": prompt - cached - write, "cache_creation_tokens": write},
                    cache_creation_input_tokens=write, cache_read_input_tokens=cached)
    return r


@pytest.mark.parametrize("cls", [LitellmModel, LitellmTextbasedModel])
def test_unpriceable_model_is_priced_from_its_token_counts(cls):
    model = cls(model_name=ARN, cost_tracking="ignore_errors", **PRICES)
    cost = model._calculate_cost(response())["cost"]
    assert cost == pytest.approx(16691 * 2.2e-07 + 1652 * 1.32e-06)  # every prompt token at the input price


def test_without_prices_the_cost_stays_zero_or_raises_as_before():
    assert LitellmModel(model_name=ARN, cost_tracking="ignore_errors")._calculate_cost(response())["cost"] == 0.0
    with pytest.raises(RuntimeError):
        LitellmModel(model_name=ARN)._calculate_cost(response())


def test_usage_as_a_dict_and_missing_usage():
    assert LitellmModel._cost_from_usage({"usage": {"prompt_tokens": 1000, "completion_tokens": 100}}, PRICES) == pytest.approx(1000 * 2.2e-07 + 100 * 1.32e-06)
    assert LitellmModel._cost_from_usage({}, PRICES) == 0.0
    assert LitellmModel._cost_from_usage(response(), None) == 0.0
