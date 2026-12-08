import pytest

from app.config import Limits, ModelConfig
from tests.mock_llm import MockLLM


@pytest.fixture
def mock_llm():
    with MockLLM() as m:
        yield m


@pytest.fixture
def make_cfg(mock_llm):
    def make(api="openai", **over):
        args = dict(id="m1", api=api, base_url=mock_llm.url + ("/v1" if api == "openai" else ""),
                    api_key_env="", model="fake", price_input=1.0, price_output=2.0,
                    limits=Limits(timeout_s=2))
        args.update(over)
        return ModelConfig(**args)
    return make
