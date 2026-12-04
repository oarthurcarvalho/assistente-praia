from datetime import date, timedelta

import httpx

from coletor.armazenamento import Local
from historico import observacoes as hist


def test_janelas_seguidas_e_a_ultima_curta():
    assert hist.janelas(date(2026, 1, 1), date(2026, 1, 17), timedelta(days=7)) == [
        (date(2026, 1, 1), date(2026, 1, 8)),
        (date(2026, 1, 8), date(2026, 1, 15)),
        (date(2026, 1, 15), date(2026, 1, 17)),
    ]


def test_planejar_pula_o_pronto_mas_refaz_a_ultima(tmp_path):
    armazem = Local(tmp_path)
    hoje = date(2025, 9, 20)  # IOC começa em 01/09: janelas 01, 08, 15
    for comeco in ("2025-09-01", "2025-09-15"):
        armazem.salvar(f"historico/ioc_niteroi/{comeco}.json.gz", b"x")
    assert [c for c, _ in hist.planejar(armazem, "ioc_niteroi", hoje)] == [
        date(2025, 9, 8), date(2025, 9, 15),
    ]  # fmt: skip


def test_baixar_janelas_usa_a_busca_da_coleta_e_segue_depois_de_falha(tmp_path, monkeypatch):
    monkeypatch.setattr("coletor.rede.time.sleep", lambda s: None)
    pedidos = []

    def tratador(request):
        pedidos.append(request.url.params)
        if request.url.params["timestart"].startswith("2025-09-08"):
            return httpx.Response(404)
        return httpx.Response(200, json=[{"slevel": 1.0, "stime": "2025-09-01 00:00:00"}])

    armazem, pausas = Local(tmp_path), []
    cortes = hist.janelas(date(2025, 9, 1), date(2025, 9, 20), timedelta(days=7))
    cliente = httpx.Client(transport=httpx.MockTransport(tratador))
    resultados = hist.baixar_janelas("ioc_niteroi", cortes, cliente, armazem, pausas.append)

    assert [r["status"] for r in resultados] == ["ok", "falha", "ok"]
    assert (pedidos[0]["timestart"], pedidos[0]["timestop"]) == (
        "2025-09-01T00:00",
        "2025-09-08T00:00",
    )
    assert pedidos[2]["timestop"] == "2025-09-20T00:00"  # a última janela é curta
    assert armazem.ler("historico/ioc_niteroi/2025-09-08.json.gz") is None
    assert len(pausas) == 3
