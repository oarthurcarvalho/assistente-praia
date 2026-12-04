"""Onde o bruto mora: no R2 (produção) ou em disco (testes e ensaio local), mesma chave.

Layout (seção 6.2 do plano):
    raw/<fonte>/dt=AAAA-MM-DD/HHMMSS.<extensao>    bruto imutável, sempre .gz
    execucoes/dt=AAAA-MM-DD/HHMMSS.json             1 log por execução
    historico/...                                   cargas históricas (uma vez)
    estado/hashes.json                              último hash de cada página

Três lugares com a mesma interface (salvar, ler, tamanhos, listar): Local, R2 e Volume.
O R2 é a fonte da verdade; o Volume do Databricks é a cópia para processar.
"""

import gzip
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import boto3
import httpx
from botocore.exceptions import ClientError

from coletor.rede import USER_AGENT, baixar

RAIZ_LOCAL = Path("dados")
RAIZ_VOLUME = "/Volumes/workspace/praia/raw"


def chave_bruto(fonte: str, coletado_em: datetime, extensao: str = "json.gz") -> str:
    """Partição por dia em UTC (dt=) e nome pela hora da coleta, nunca a hora do cron."""
    return f"raw/{fonte}/dt={coletado_em:%Y-%m-%d}/{coletado_em:%H%M%S}.{extensao}"


def json_gz(dados: dict) -> bytes:
    return gzip.compress(json.dumps(dados, ensure_ascii=False).encode("utf-8"))


class Local:
    """Pasta no disco (dados/, fora do git). O runner apaga tudo no fim: só para ensaio."""

    def __init__(self, raiz: Path = RAIZ_LOCAL):
        self.raiz = Path(raiz)

    def salvar(self, chave: str, conteudo: bytes) -> None:
        caminho = self.raiz / chave
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_bytes(conteudo)

    def ler(self, chave: str) -> bytes | None:
        caminho = self.raiz / chave
        return caminho.read_bytes() if caminho.exists() else None

    def tamanhos(self, prefixo: str) -> dict[str, int]:
        """Chave -> bytes de tudo que está na pasta `prefixo`."""
        pasta = self.raiz / prefixo
        if not pasta.is_dir():
            return {}
        arquivos = (c for c in pasta.rglob("*") if c.is_file())
        return {str(c.relative_to(self.raiz)): c.stat().st_size for c in arquivos}

    def listar(self, prefixo: str) -> list[str]:
        """Chaves que começam com `prefixo`, em ordem (o nome é a hora: ordem = tempo)."""
        return sorted(self.tamanhos(prefixo))


class R2:
    """Bucket no Cloudflare R2, pela API do S3. O token só enxerga o praia-raw."""

    def __init__(self, cliente, bucket: str):
        self.cliente = cliente
        self.bucket = bucket

    def salvar(self, chave: str, conteudo: bytes) -> None:
        self.cliente.put_object(Bucket=self.bucket, Key=chave, Body=conteudo)

    def ler(self, chave: str) -> bytes | None:
        try:
            objeto = self.cliente.get_object(Bucket=self.bucket, Key=chave)
        except ClientError as erro:
            if erro.response["Error"]["Code"] in ("404", "NoSuchKey"):
                return None  # 1ª execução: ainda não há estado
            raise  # sem permissão, bucket errado...: isso é falha, não "vazio"
        return objeto["Body"].read()

    def tamanhos(self, prefixo: str) -> dict[str, int]:
        """Chave -> bytes. A API devolve no máximo 1.000 por página: segue o token."""
        achados, token = {}, None
        while True:
            extra = {"ContinuationToken": token} if token else {}
            pagina = self.cliente.list_objects_v2(Bucket=self.bucket, Prefix=prefixo, **extra)
            achados |= {objeto["Key"]: objeto["Size"] for objeto in pagina.get("Contents", [])}
            if not pagina.get("IsTruncated"):
                return achados
            token = pagina["NextContinuationToken"]

    def listar(self, prefixo: str) -> list[str]:
        return sorted(self.tamanhos(prefixo))


class Volume:
    """Volume do Unity Catalog, pela Files API do Databricks (o mesmo PUT da Bay Wheels).

    O token só entra no cabeçalho do cliente; nunca na URL nem em log.
    """

    def __init__(self, cliente: httpx.Client, host: str, raiz: str = RAIZ_VOLUME):
        self.cliente = cliente
        # Só https://host: a URL copiada do navegador traz "/?o=<id do workspace>", que
        # entra no meio do caminho da API e faz o Databricks mandar para o login (303).
        partes = urlsplit(host.strip())
        self.host = f"{partes.scheme}://{partes.netloc}"
        self.raiz = raiz

    def _url(self, api: str, chave: str) -> str:
        return f"{self.host}/api/2.0/fs/{api}{self.raiz}/{chave}".rstrip("/")

    def salvar(self, chave: str, conteudo: bytes) -> None:
        """PUT do arquivo inteiro; as pastas do caminho são criadas pelo próprio Databricks."""
        resposta = self.cliente.put(
            self._url("files", chave),
            params={"overwrite": "true"},
            content=conteudo,
            headers={"Content-Type": "application/octet-stream"},
        )
        resposta.raise_for_status()

    def ler(self, chave: str) -> bytes | None:
        try:
            return baixar(self._url("files", chave), self.cliente).content
        except httpx.HTTPStatusError as erro:
            if erro.response.status_code == 404:
                return None
            raise

    def tamanhos(self, prefixo: str) -> dict[str, int]:
        """Chave -> bytes, descendo pasta por pasta: a API lista um nível de cada vez.

        Custo: 1 pedido por pasta (raw/<fonte>/dt=.../ cresce 10 por dia). Em dezembro
        são centenas; em abril, ~1.400, ainda poucos minutos. Pasta que não existe = vazia.
        """
        achados, pastas = {}, [prefixo.rstrip("/")]
        while pastas:
            pasta, pagina = pastas.pop(), None
            while True:
                params = {"page_token": pagina} if pagina else None
                try:
                    corpo = baixar(self._url("directories", pasta), self.cliente, params).json()
                except httpx.HTTPStatusError as erro:
                    if erro.response.status_code == 404:
                        break
                    raise
                for item in corpo.get("contents", []):
                    chave = item["path"].removeprefix(f"{self.raiz}/")
                    if item["is_directory"]:
                        pastas.append(chave)
                    else:
                        achados[chave] = item["file_size"]
                pagina = corpo.get("next_page_token")
                if not pagina:
                    break
        return achados

    def listar(self, prefixo: str) -> list[str]:
        return sorted(self.tamanhos(prefixo))


def r2_do_ambiente() -> R2:
    """Chaves vindas do ambiente: Secrets/Variables no Actions, .env no PC."""
    cliente = boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",  # o R2 não tem região; o boto3 exige uma
    )
    return R2(cliente, os.environ["R2_BUCKET"])


def volume_do_ambiente() -> Volume:
    """Host e token vindos do ambiente: Variable/Secret no Actions, .env no PC."""
    cliente = httpx.Client(
        headers={
            "Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}",
            "User-Agent": USER_AGENT,
        },
        timeout=60,
    )
    return Volume(cliente, os.environ["DATABRICKS_HOST"])


# Estado entre execuções. Lido no começo e gravado no fim de cada execução; o
# concurrency do workflow garante que duas execuções não disputem o mesmo arquivo.
def ler_estado(armazem, chave: str) -> dict:
    conteudo = armazem.ler(chave)
    return json.loads(conteudo) if conteudo is not None else {}


def salvar_estado(armazem, chave: str, dados: dict) -> None:
    texto = json.dumps(dados, ensure_ascii=False, indent=2, sort_keys=True)
    armazem.salvar(chave, texto.encode("utf-8"))
