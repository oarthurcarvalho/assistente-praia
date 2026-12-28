import pytest

# O coletor muda de comportamento dentro do Actions: lê o evento do disparo, escreve no
# Step Summary e no GITHUB_OUTPUT, emite ::warning. No CI essas variáveis existem (o evento
# é "push" ou "pull_request"), na máquina local não. Sem limpar, o mesmo teste passa aqui e
# falha lá, e ainda escreve no Step Summary de verdade. Teste que precisa delas usa setenv.
VARIAVEIS_DO_ACTIONS = [
    "GITHUB_ACTIONS",
    "GITHUB_EVENT_NAME",
    "GITHUB_RUN_ID",
    "GITHUB_OUTPUT",
    "GITHUB_STEP_SUMMARY",
]


@pytest.fixture(autouse=True)
def fora_do_actions(monkeypatch):
    for nome in VARIAVEIS_DO_ACTIONS:
        monkeypatch.delenv(nome, raising=False)
