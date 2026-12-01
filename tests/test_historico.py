import gzip
import json
from datetime import date

import httpx
import pytest

from coletor.armazenamento import Local
from historico import openmeteo as hist

PRAIAS = [
    {"chave": "arpoador", "lat": -22.995, "lon": -43.192},
    {"chave": "ipanema", "lat": -22.995, "lon": -43.205},
    {"chave": "recreio", "lat": -23.035, "lon": -43.465},
]
CELULA = hist.Celula(-23.042, -43.208, ("arpoador", "ipanema"), (-22.995, -43.192))


def api_falsa(pedidos: list, falhar_ano: int | None = None):
    """Open-Meteo de mentira: várias praias -> lista com a célula; uma -> série horária."""

    def tratador(request: httpx.Request) -> httpx.Response:
        pedidos.append(request.url)
        p = request.url.params
        if "," in p["latitude"]:  # descoberta de células: 1 ponto por praia
            celulas = [(-23.042, -43.208), (-23.042, -43.208), (-23.042, -43.458)]
            return httpx.Response(200, json=[{"latitude": a, "longitude": b} for a, b in celulas])
        if falhar_ano and p["start_date"].startswith(str(falhar_ano)):
            return httpx.Response(400, json={"error": True, "reason": "data inválida"})
        inicio, fim = date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"])
        horas = ((fim - inicio).days + 1) * 24
        hourly = {
            "time": [f"h{i}" for i in range(horas)],
            "wave_height": [None] * 3 + [1.0] * (horas - 3),
        }
        return httpx.Response(200, json={"latitude": -23.042, "hourly": hourly})

    return httpx.Client(transport=httpx.MockTransport(tratador))


@pytest.mark.parametrize(
    ("variaveis", "inicio", "fim", "esperado"),
    [(9, date(2022, 1, 1), date(2022, 12, 31), 365 / 14),  # 1 ano ≈ 26 chamadas
     (15, date(2022, 1, 1), date(2022, 1, 28), 1.5 * 2),   # 15 variáveis x 4 semanas
     (3, date(2022, 1, 1), date(2022, 1, 1), 1.0)],        # o mínimo é 1
)  # fmt: skip
def test_peso_conta_variaveis_e_semanas(variaveis, inicio, fim, esperado):
    assert hist.peso(1, variaveis, inicio, fim) == pytest.approx(esperado)
    assert hist.peso(2, variaveis, inicio, fim) == pytest.approx(2 * esperado)


def test_anos_cortam_o_primeiro_e_o_ultimo():
    assert hist.anos(date(2021, 10, 1), date(2023, 3, 5)) == [
        (2021, date(2021, 10, 1), date(2021, 12, 31)),
        (2022, date(2022, 1, 1), date(2022, 12, 31)),
        (2023, date(2023, 1, 1), date(2023, 3, 5)),
    ]


def test_praias_vizinhas_viram_uma_celula():
    pedidos = []
    celulas = hist.descobrir_celulas("mfwam", PRAIAS, api_falsa(pedidos))
    assert [(c.nome, c.praias) for c in celulas] == [
        ("lat-23.042_lon-43.458", ("recreio",)),
        ("lat-23.042_lon-43.208", ("arpoador", "ipanema")),
    ]
    assert celulas[1].pedido == (-22.995, -43.192)  # pede pela 1ª praia: mesma célula da coleta
    assert len(pedidos) == 1


def test_planejar_pula_ano_pronto_mas_refaz_o_corrente(tmp_path):
    armazem = Local(tmp_path)
    for ano in (2021, 2022):
        armazem.salvar(hist.chave_historico("mfwam", CELULA, ano), b"x")
    armazem.salvar(hist.chave_historico("mfwam", CELULA, 2023), b"x")  # o ano corrente
    tarefas = hist.planejar(armazem, "mfwam", [CELULA], fim=date(2023, 11, 30))
    assert [t["ano"] for t in tarefas] == [2023]
    assert tarefas[0]["fim"] == date(2023, 11, 30)
    assert tarefas[0]["chave"] == "historico/openmeteo/mfwam/lat-23.042_lon-43.208/2023.json.gz"


def test_baixar_tudo_segue_depois_de_uma_falha_e_respeita_o_ritmo(tmp_path, monkeypatch):
    monkeypatch.setattr("coletor.rede.time.sleep", lambda s: None)
    armazem, pedidos, esperas = Local(tmp_path), [], []
    tarefas = hist.planejar(armazem, "mfwam", [CELULA], fim=date(2023, 6, 30))
    resultados = hist.baixar_tudo(
        tarefas, api_falsa(pedidos, falhar_ano=2022), armazem, esperas.append
    )

    assert [(r["ano"], r["status"]) for r in resultados] == [
        (2021, "ok"), (2022, "falha"), (2023, "ok"),
    ]  # fmt: skip
    assert armazem.ler(tarefas[1]["chave"]) is None  # a falha não grava: a próxima tenta de novo
    assert esperas[1] == pytest.approx(365 / 14 / hist.PESO_POR_MINUTO * 60)  # ~6 s por ano

    envelope = json.loads(gzip.decompress(armazem.ler(tarefas[0]["chave"])))
    assert envelope["celula"]["praias"] == ["arpoador", "ipanema"]
    assert (envelope["inicio"], envelope["fim"]) == ("2021-10-01", "2021-12-31")
    assert pedidos[0].params["models"] == "meteofrance_wave"
    assert pedidos[0].params["latitude"] == "-22.995"


def test_conferir_soma_horas_com_dado_e_lista_anos_faltando(tmp_path):
    armazem = Local(tmp_path)
    tarefas = hist.planejar(armazem, "mfwam", [CELULA], fim=date(2022, 12, 31))
    hist.baixar_tudo(tarefas[:1], api_falsa([]), armazem, lambda s: None)  # só 2021
    (linha,) = hist.conferir(armazem, "mfwam", [CELULA], fim=date(2022, 12, 31))
    assert linha["horas"] == 92 * 24 - 3  # out–dez/2021 menos as 3 primeiras horas nulas
    assert linha["anos_faltando"] == [2022]
