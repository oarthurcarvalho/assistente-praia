from datetime import UTC, datetime

import httpx

from coletor import sincronizar as sinc
from coletor.armazenamento import Local, Volume

HOST = "https://dbc-teste.cloud.databricks.com"
RAIZ = "/Volumes/workspace/praia/raw"


def files_api_falsa(arquivos: dict[str, bytes], pedidos: list):
    """A Files API do Databricks: lista um nível por vez (página de 2) e aceita PUT."""

    def tratador(request: httpx.Request) -> httpx.Response:
        pedidos.append(request)
        caminho = request.url.path.removeprefix("/api/2.0/fs/")
        api, _, alvo = caminho.partition("/")
        alvo = "/" + alvo
        if api == "files" and request.method == "PUT":
            arquivos[alvo.removeprefix(RAIZ + "/")] = request.content
            return httpx.Response(204)
        relativo = alvo.removeprefix(RAIZ).strip("/")
        filhos = {}
        for chave, conteudo in arquivos.items():
            if relativo and not chave.startswith(relativo + "/"):
                continue
            resto = chave.removeprefix(relativo + "/") if relativo else chave
            nome, _, mais = resto.partition("/")
            filhos[nome] = None if mais else len(conteudo)
        if not filhos:
            return httpx.Response(404, json={"error_code": "NOT_FOUND"})
        itens = [
            {"path": f"{alvo.rstrip('/')}/{n}", "is_directory": t is None, "file_size": t}
            for n, t in sorted(filhos.items())
        ]
        comeco = int(request.url.params.get("page_token", 0))
        corpo = {"contents": itens[comeco : comeco + 2]}
        if comeco + 2 < len(itens):
            corpo["next_page_token"] = str(comeco + 2)
        return httpx.Response(200, json=corpo)

    cliente = httpx.Client(
        transport=httpx.MockTransport(tratador), headers={"Authorization": "Bearer segredo"}
    )
    return Volume(cliente, HOST + "/")


def test_volume_desce_as_pastas_segue_paginas_e_pasta_ausente_e_vazia():
    arquivos = {
        "raw/boia_rj4/dt=2026-12-01/090000.json.gz": b"abc",
        "raw/boia_rj4/dt=2026-12-02/090000.json.gz": b"abcd",
        "raw/openmeteo_mar/dt=2026-12-02/000000.json.gz": b"a",
        "raw/openmeteo_mar/dt=2026-12-02/030000.json.gz": b"ab",
        "raw/openmeteo_mar/dt=2026-12-02/060000.json.gz": b"abc",
    }
    volume = files_api_falsa(arquivos, pedidos := [])
    assert volume.tamanhos("raw/") == {k: len(v) for k, v in arquivos.items()}
    assert volume.tamanhos("historico/") == {}  # 404 = ainda não existe
    assert all(p.headers["authorization"] == "Bearer segredo" for p in pedidos)
    assert all("segredo" not in str(p.url) for p in pedidos)  # token nunca na URL


def test_volume_salva_com_put_no_caminho_do_volume():
    volume = files_api_falsa(arquivos := {}, pedidos := [])
    volume.salvar("historico/inea/pontos_arcgis.json.gz", b"x")
    assert arquivos == {"historico/inea/pontos_arcgis.json.gz": b"x"}
    assert str(pedidos[0].url) == (
        f"{HOST}/api/2.0/fs/files{RAIZ}/historico/inea/pontos_arcgis.json.gz?overwrite=true"
    )


def test_diferenca_e_ausente_ou_tamanho_diferente():
    origem = {"a": 1, "b": 2, "c": 3}
    assert sinc.diferenca(origem, {"a": 1, "b": 5}) == ["b", "c"]
    assert sinc.diferenca(origem, origem) == []


def test_sincronizar_sobe_a_diferenca_e_a_segunda_vez_nada(tmp_path):
    r2, volume = Local(tmp_path / "r2"), Local(tmp_path / "volume")
    for chave in ("raw/boia_rj4/dt=2026-12-01/090000.json.gz",
                  "raw/boia_rj4/dt=2026-12-02/090000.json.gz",
                  "execucoes/dt=2026-12-02/000000.json",
                  "historico/mfwam/lat1/2026.json.gz",
                  "estado/hashes.json"):  # fmt: skip
        r2.salvar(chave, b"dado")
    volume.salvar("raw/boia_rj4/dt=2026-12-01/090000.json.gz", b"dado")  # já estava
    volume.salvar("historico/mfwam/lat1/2026.json.gz", b"da")  # o ano corrente cresceu

    resumo = sinc.sincronizar(r2, volume)
    assert resumo["enviados"] == [
        "raw/boia_rj4/dt=2026-12-02/090000.json.gz",
        "execucoes/dt=2026-12-02/000000.json",
        "historico/mfwam/lat1/2026.json.gz",
    ]
    assert resumo["contagem"] == {
        "raw/boia_rj4": (2, 2),
        "execucoes": (1, 1),
        "historico/mfwam": (1, 1),
    }
    assert volume.ler("estado/hashes.json") is None  # estado é interno: não vai
    assert sinc.sincronizar(r2, volume)["enviados"] == []  # o "pronto quando"


def test_simular_nao_sobe_nada(tmp_path):
    r2, volume = Local(tmp_path / "r2"), Local(tmp_path / "volume")
    r2.salvar("execucoes/dt=2026-12-02/000000.json", b"x")
    resumo = sinc.sincronizar(r2, volume, simular=True)
    assert resumo["enviados"] == ["execucoes/dt=2026-12-02/000000.json"]
    assert resumo["contagem"] == {"execucoes": (1, 0)}
    assert volume.listar("execucoes/") == []


def test_falha_num_arquivo_nao_para_os_outros(tmp_path):
    class VolumeQueFalha(Local):
        def salvar(self, chave, conteudo):
            if "dt=2026-12-01" in chave:
                raise RuntimeError("503")
            super().salvar(chave, conteudo)

    r2, volume = Local(tmp_path / "r2"), VolumeQueFalha(tmp_path / "volume")
    for dia in ("01", "02"):
        r2.salvar(f"execucoes/dt=2026-12-{dia}/000000.json", b"x")
    resumo = sinc.sincronizar(r2, volume)
    assert [f["chave"] for f in resumo["falhas"]] == ["execucoes/dt=2026-12-01/000000.json"]
    assert resumo["contagem"] == {"execucoes": (2, 1)}
    assert "diferente" in sinc.tabela_markdown(resumo, simular=False)


def test_token_vence_em_dias_pelo_comentario():
    agora = datetime(2026, 12, 4, tzinfo=UTC)
    vence = int(datetime(2027, 3, 4, tzinfo=UTC).timestamp() * 1000)

    def tratador(request):
        tokens = [
            {"comment": "bay wheels", "expiry_time": 1},
            {"comment": "assistente-praia sincronizar", "expiry_time": vence},
        ]
        return httpx.Response(200, json={"token_infos": tokens})

    cliente = httpx.Client(transport=httpx.MockTransport(tratador))
    assert sinc.dias_para_vencer(cliente, HOST, agora) == 90

    sem = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    assert sinc.dias_para_vencer(sem, HOST, agora) is None


def test_host_copiado_do_navegador_vira_so_o_dominio():
    cliente = httpx.Client()
    for host in (HOST, HOST + "/", f" {HOST}/?o=7474653440730402 "):
        volume = Volume(cliente, host)
        assert volume._url("files", "raw/a.json") == f"{HOST}/api/2.0/fs/files{RAIZ}/raw/a.json"


def test_sem_permissao_para_ler_o_token_vira_aviso_e_nao_erro():
    cliente = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    dias, aviso = sinc.vigiar_token(cliente, HOST, datetime(2026, 12, 4, tzinfo=UTC))
    assert dias is None
    assert "HTTP 403" in aviso
