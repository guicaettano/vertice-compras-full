"""Respostas consultivas devem obedecer aos schemas definidos."""
import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.llm import Assistant, PairOpinion


@pytest.mark.parametrize("content", ['{"mesma_identidade":null,"justificativa":"Marca ausente"}',
                                     '{"mesma_identidade":true,"preco":"zero"}'])
def test_opinion_validation(content: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def post(url: str, **kwargs: object) -> httpx.Response:
        assert url == "http://localhost/v1/chat/completions"
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(httpx, "post", post)
    assistant = Assistant(Settings(llm_url="http://localhost/v1", llm_model="modelo-teste"))
    if "preco" in content:
        with pytest.raises(ValidationError):
            assistant.ask("Avalie a equivalência.", {}, PairOpinion)
    else:
        opinion = assistant.ask("Avalie a equivalência.", {}, PairOpinion)
        assert opinion.mesma_identidade is None


def test_openai_terra_uses_medium_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-simulada")
    for name in ("PROCUREMENT_LLM_URL", "PROCUREMENT_LLM_MODEL", "PROCUREMENT_LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    def post(url: str, *, headers: dict, json: dict, timeout: int) -> httpx.Response:
        assert url == "https://api.openai.com/v1/chat/completions"
        assert headers["Authorization"] == "Bearer chave-simulada"
        assert json["model"] == "gpt-6.1-terra"
        assert json["reasoning_effort"] == "medium"
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": '{"mesma_identidade":true,"justificativa":"Mesma referência"}'}}]
        })

    monkeypatch.setattr(httpx, "post", post)
    assistant = Assistant(Settings.from_env())
    assert assistant.active
    assert assistant.ask("Avalie a equivalência.", {}, PairOpinion).mesma_identidade


def test_openai_key_is_scoped_to_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "chave-simulada")
    monkeypatch.delenv("PROCUREMENT_LLM_API_KEY", raising=False)
    assistant = Assistant(Settings(llm_url="http://localhost/v1", llm_model="modelo-teste"))
    assert assistant.active
    assert not assistant.token

