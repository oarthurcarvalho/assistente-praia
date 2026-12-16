"""Avisos de mau tempo da METAREA V: boletim da OMM (inglês) e página do CHM (português).

    ler_avisos("avisos_omm", texto)    # WWST02: só os avisos
    ler_avisos("boletim_omm", texto)   # FQST02: a PART ONE (avisos) do boletim
    ler_avisos("avisos_chm", html)     # página do CHM: a parte em português, com as áreas

Formatos medidos nos 58 brutos de 26/11 a 09/12/2026:
- WWST02 novo (dez/2026) quebra a linha na coluna ~69 no meio da palavra ("S" / "TARTING
  AT"); o antigo, e o FQST02, quebram em ~56 colunas entre palavras.
- A emissão vem em três formatos: "ISSUED AT 071600 UTC DEC 2026" (WWST02),
  "ISSUED AT 1500 MON 07/DEC/2026" ou "1400 - THU - 26/NOV/2026" (FQST02) e
  "EMITIDO ÀS 1300Z - TER - 08/DEZ/2026" (CHM).
- Início e fim vêm só como dia-hora-minuto ("080600Z"): o mês e o ano saem da emissão.
- O CHM repete cada aviso sob cada área que ele atinge (ÁREA CHARLIE = litoral do RJ) e
  depois tudo de novo em inglês. O mapa da página desenha a maioria dos avisos; todo aviso
  do mapa tem de estar no texto (em 05/12 09:23 o mapa tinha 7 e o texto, nenhum).
"""

import html
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from coletor.parsers import ErroDeParse

Fonte = Literal["avisos_omm", "boletim_omm", "avisos_chm"]
Tipo = Literal["ressaca", "vento", "mar_grosso", "outro"]


FORCA_MINIMA_AVISO = 6


class Aviso(BaseModel):
    """Um aviso, com todas as horas em UTC."""

    model_config = ConfigDict(frozen=True)

    fonte: Fonte
    numero: int = Field(gt=0)
    ano: int = Field(ge=2000, le=2100)
    tipo: Tipo
    titulo: str = Field(min_length=3)  # como veio: "VERY ROUGH SEA WARNING"
    area: str = Field(min_length=3)  # o texto da área, com as coordenadas
    areas_metarea: tuple[str, ...] = ()  # só o CHM informa: ("ALFA", "CHARLIE")
    emitido_em: AwareDatetime
    inicio: AwareDatetime
    fim: AwareDatetime
    ondas_min_m: float | None = Field(default=None, ge=0, le=20)
    ondas_max_m: float | None = Field(default=None, ge=0, le=20)
    vento_forca_min: int | None = Field(default=None, ge=0, le=12)  # escala Beaufort
    vento_forca_max: int | None = Field(default=None, ge=0, le=12)
    rajada_forca: int | None = Field(default=None, ge=0, le=12)
    substitui: str | None = None  # "812/2026"

    @model_validator(mode="after")
    def coerente(self):
        for campo in ("emitido_em", "inicio", "fim"):
            if getattr(self, campo).utcoffset() != timedelta(0):
                raise ValueError(f"{campo} fora de UTC")
        if self.fim <= self.inicio:
            raise ValueError("fim não é depois do início")
        if self.ondas_min_m is not None and self.ondas_max_m < self.ondas_min_m:
            raise ValueError("ondas: máximo menor que o mínimo")
        # Aviso de mar sem altura de onda, ou de vento sem força, é campo que o regex perdeu.
        if self.tipo in ("ressaca", "mar_grosso") and self.ondas_max_m is None:
            raise ValueError(f"aviso de {self.tipo} sem altura de onda")
        if self.tipo == "vento" and (self.vento_forca_max or 0) < FORCA_MINIMA_AVISO:
            # Aviso de vento começa em força 7 (vento forte); abaixo de 6, o regex pegou
            # outro número.
            raise ValueError(f"aviso de vento com força {self.vento_forca_max}")
        return self


MESES = {
    "JAN": 1, "FEB": 2, "FEV": 2, "MAR": 3, "APR": 4, "ABR": 4,
    "MAY": 5, "MAI": 5, "JUN": 6, "JUL": 7, "AUG": 8, "AGO": 8, "SEP": 9, "SET": 9,
    "OCT": 10, "OUT": 10, "NOV": 11, "DEC": 12, "DEZ": 12,
}  # fmt: skip


def tipo_do_titulo(titulo: str) -> Tipo:
    t = titulo.upper()
    if "SURF" in t or "RESSACA" in t:
        return "ressaca"
    if " SEA " in f" {t} " or "MAR " in t:
        return "mar_grosso"
    if "GALE" in t or "STORM" in t or "VENTO" in t:
        return "vento"
    return "outro"


def dia_hora(ddhhmm: str, referencia: datetime) -> datetime:
    """ "080600" -> o dia 8 às 06:00 UTC mais perto da emissão.

    A mensagem só traz o dia: emitido em 30/11, "011800" é 1º de dezembro.
    """
    dia, hora, minuto = int(ddhhmm[:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])
    extra = timedelta(days=1) if hora == 24 else timedelta(0)  # "102400" = 11 às 00:00
    candidatos = []
    for desvio in (-1, 0, 1):
        mes = referencia.month + desvio
        ano = referencia.year + (mes - 1) // 12
        mes = (mes - 1) % 12 + 1
        try:
            candidatos.append(datetime(ano, mes, dia, hora % 24, minuto, tzinfo=UTC) + extra)
        except ValueError:  # 31 de novembro
            continue
    return min(candidatos, key=lambda c: abs(c - referencia))


def juntar_linhas(texto: str) -> str:
    """Uma linha só, com um espaço onde havia quebra.

    A quebra no meio da palavra ("STA" / "RTING AT") vira "STA RTING AT": quem resolve são
    as palavras-chave tolerantes (_k). Emendar sem espaço pela largura da linha não serve:
    a coluna da quebra varia de 66 a 69 (e um acento corrompido muda a conta).
    """
    return " ".join(ln.strip() for ln in texto.splitlines() if ln.strip())


def consertar_acentos(texto: str) -> str:
    """A OMM às vezes manda UTF-8 lido como Latin-1 ("CHUÃ\x8d" em vez de "CHUÍ")."""
    if "Ã" not in texto:
        return texto
    try:
        return texto.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return texto  # misturado: deixa como veio, o acento só aparece na área


def linhas_html(pagina: str) -> list[str]:
    """Texto visível da página, uma linha por bloco, sem script, estilo, SVG e comentário."""
    sem_codigo = re.sub(r"(?is)<(script|style|svg)\b.*?</\1>", " ", pagina)
    sem_codigo = re.sub(r"(?s)<!--.*?-->", " ", sem_codigo)
    texto = html.unescape(re.sub(r"<[^>]+>", "\n", sem_codigo))
    linhas = (" ".join(linha.split()) for linha in texto.splitlines())
    return [linha for linha in linhas if linha]


# --- os dois idiomas: mesmas perguntas, regex diferentes -------------------------------


def _k(frase: str) -> str:
    """Palavra-chave que aceita espaço no meio: "STARTING AT" casa com "STA RTING AT"."""
    return r"\s*".join(re.escape(letra) for letra in frase.replace(" ", ""))


def _n(digitos: int) -> str:
    """N dígitos que podem ter sido quebrados: "0806 00" conta como "080600"."""
    return rf"(\d(?:\s?\d){{{digitos - 1}}})"


def _sem_espaco(texto: str) -> str:
    return re.sub(r"\s", "", texto)


INGLES = {
    "numero": _k("WARNING NR") + r"\s*" + _n(3) + r"\s*/\s*" + _n(4),
    "emitido": (
        # WWST02: 071600 UTC DEC 2026 (às vezes sem o UTC)
        _k("ISSUED AT") + rf"\s*(?P<d>\d\s?\d)(?P<hm>\d(?:\s?\d){{3}})\s*(?:{_k('UTC')})?"
        r"\s*(?P<mes>[A-Z]\s?[A-Z]\s?[A-Z])\s*(?P<ano>\d(?:\s?\d){3})"
        # FQST02: 1500 MON 07/DEC/2026, 1400 - THU - 26/NOV/2026, 1200Z - SAT - 12/DEC/2026
        # e 1700 FRI 11DEC2026 (sem as barras, visto em 12/12)
        r"|" + _k("ISSUED AT") + r"\s*(?P<hm2>\d(?:\s?\d){3})Z?\s*-?\s*[A-Z]{3}\s*-?\s*"
        r"(?P<d2>\d\s?\d)\s?/?\s?(?P<mes2>[A-Z]{3})\s?/?\s?(?P<ano2>\d{4})"
    ),
    "inicio": _k("STARTING AT") + r"\s*" + _n(6),
    "fim": _k("VALID UNTIL") + r"\s*" + _n(6),
    "ondas": _k("WAVES") + rf"(.*?)(?:{_k('VALID UNTIL')}|{_k('WIND')}|$)",
    "vento": _k("WIND") + rf"(.*?)(?:{_k('VALID UNTIL')}|{_k('WAVES')}|$)",
    "forca": rf"(?:{_k('FORCE')}\s*)?(\d{{1,2}})(?:\s*/\s*(\d{{1,2}}))?(?!\d|\.\d)",
    "rajada": _k("GUSTS") + rf"\s*(?:{_k('FORCE')}\s*)?(\d{{1,2}})",
    "substitui": _k("REPLACES THE WARNING NR") + r"\s*(\d+\s*/\s*\d{4})",
    "lixo_titulo": _k("MINUTA OF AVISO"),
}
# Começo de aviso, mas não a referência a outro ("REPLACES THE WARNING NR 812/2026").
INICIO_EN = r"(?<!THE )(?<!THE)" + INGLES["numero"]

PORTUGUES = {
    "numero": r"AVISO\s*NR\s*(\d+)\s*/\s*(\d{4})",
    "emitido": (
        # 1300Z - SÁB - 05/DEZ/2026 ou, às vezes, como no inglês: 271500 UTC NOV 2026
        r"EMITIDO\s*ÀS\s*(?P<hm2>\d{4})Z?\s*-?\s*[A-ZÀ-Ü]{3}\s*-?\s*"
        r"(?P<d2>\d{2})/(?P<mes2>[A-Z]{3})/(?P<ano2>\d{4})"
        r"|EMITIDO\s*ÀS\s*(?P<d>\d{2})(?P<hm>\d{4})\s*(?:UTC)?\s*(?P<mes>[A-Z]{3})\s*(?P<ano>\d{4})"
    ),
    "inicio": r"A\s*PARTIR\s*DE\s*(\d{6})",
    "fim": r"VÁLIDO\s*ATÉ\s*(\d{6})",
    "ondas": r"ONDAS\b(.*?)(?:VÁLIDO\s*ATÉ|VENTO\b|$)",
    "vento": r"VENTO\b(.*?)(?:VÁLIDO\s*ATÉ|ONDAS\b|$)",
    "forca": r"(?:FORÇA\s*)?(\d{1,2})(?:\s*/\s*(\d{1,2}))?(?!\d|\.\d)",
    "rajada": r"RAJADAS\s*(?:FORÇA\s*)?(\d{1,2})",
    "substitui": r"SUBSTITUI\s*O\s*AVISO\s*NR\s*(\d+\s*/\s*\d{4})",
    "lixo_titulo": r"$^",
}
ALTURA = re.compile(r"(\d{1,2}\s?\.\s?\d)(?:\s*/\s*(\d{1,2}\s?\.\s?\d))?")


def _emissao(m: re.Match) -> datetime:
    g = {k: _sem_espaco(v) for k, v in m.groupdict().items() if v}
    dia = int(g.get("d") or g["d2"])
    hm = g.get("hm") or g["hm2"]
    mes = MESES[g.get("mes") or g["mes2"]]
    ano = int(g.get("ano") or g["ano2"])
    return datetime(ano, mes, dia, int(hm[:2]), int(hm[2:]), tzinfo=UTC)


def ler_bloco(bloco: str, fonte: str, idioma: dict, areas: tuple[str, ...] = ()) -> Aviso:
    """Um aviso a partir do seu texto em uma linha. Campo que falta vira ErroDeParse."""

    def achar(chave: str) -> re.Match:
        m = re.search(idioma[chave], bloco)
        if m is None:
            raise ErroDeParse(f"{chave} não encontrado em: {bloco[:120]!r}")
        return m

    numero, emitido, fim = (achar(c) for c in ("numero", "emitido", "fim"))
    emitido_em = _emissao(emitido)
    titulo = re.sub(idioma["lixo_titulo"], "", bloco[numero.end() : emitido.start()]).strip()
    # Sem "STARTING AT"/"A PARTIR DE", o aviso vale desde a emissão (visto em 02/12).
    inicio = re.search(idioma["inicio"], bloco)
    inicio_em = dia_hora(_sem_espaco(inicio.group(1)), emitido_em) if inicio else emitido_em
    # A área vai até o início, ou até as ondas/vento quando não há início.
    depois_da_area = [
        m.start()
        for chave in ("inicio", "ondas", "vento", "fim")
        if (m := re.search(idioma[chave], bloco[emitido.end() :]))
    ]
    area = bloco[emitido.end() : emitido.end() + min(depois_da_area)].strip(" .")

    # Ondas, vento e rajada só depois da emissão: o título "AVISO DE VENTO FORTE" tem
    # "VENTO", e a força saía do "1300Z" da emissão (pego na conferência entre fontes).
    corpo = bloco[emitido.end() :]
    campos = {}
    if ondas := re.search(idioma["ondas"], corpo):
        alturas = [
            (float(_sem_espaco(a)), float(_sem_espaco(b or a)))
            for a, b in ALTURA.findall(ondas.group(1))
        ]
        if alturas:
            campos["ondas_min_m"] = min(a for a, _ in alturas)
            campos["ondas_max_m"] = max(b for _, b in alturas)
    if (vento := re.search(idioma["vento"], corpo)) and (
        forca := re.search(idioma["forca"], vento.group(1))
    ):
        campos["vento_forca_min"] = int(forca.group(1))
        campos["vento_forca_max"] = int(forca.group(2) or forca.group(1))
    if rajada := re.search(idioma["rajada"], corpo):
        campos["rajada_forca"] = int(rajada.group(1))
    if substitui := re.search(idioma["substitui"], bloco):
        campos["substitui"] = re.sub(r"\s", "", substitui.group(1))

    try:
        return Aviso(
            fonte=fonte,
            numero=int(_sem_espaco(numero.group(1))),
            ano=int(_sem_espaco(numero.group(2))),
            tipo=tipo_do_titulo(titulo),
            titulo=titulo,
            area=area,
            areas_metarea=areas,
            emitido_em=emitido_em,
            inicio=inicio_em,
            fim=dia_hora(_sem_espaco(fim.group(1)), emitido_em),
            **campos,
        )
    except ValidationError as erro:
        raise ErroDeParse(f"aviso {numero.group(1)}: {erro.errors()[0]['msg']}") from erro


def _blocos(texto: str, inicio_do_bloco: str) -> list[str]:
    """Corta o texto em um pedaço por aviso, cada um começando no "WARNING NR"/"AVISO NR"."""
    cortes = [m.start() for m in re.finditer(inicio_do_bloco, texto)]
    if not cortes:
        return []
    return [texto[a:b] for a, b in zip(cortes, cortes[1:] + [len(texto)], strict=True)]


def _sem_aviso_declarado(texto: str) -> bool:
    return re.search(r"\bNIL\b", texto) is not None


# O boletim em inglês às vezes vem com os títulos das partes em português (11/12).
INICIO_PARTE_UM = (
    rf"(?:{_k('PART ONE')}\s*-?\s*{_k('WARNINGS')}"
    rf"|{_k('PARTE UM')}\s*-?\s*{_k('AVISOS DE MAU TEMPO')})"
)
INICIO_PARTE_DOIS = rf"(?:{_k('PART TWO')}|{_k('PARTE DOIS')})"


def ler_omm(fonte: str, texto: str) -> list[Aviso]:
    corrido = juntar_linhas(consertar_acentos(texto))
    if fonte == "boletim_omm":
        parte = re.search(INICIO_PARTE_UM + "(.*?)" + INICIO_PARTE_DOIS, corrido)
        if parte is None:
            raise ErroDeParse("boletim sem PART ONE - WARNINGS: o layout mudou?")
        corrido = parte.group(1)
    blocos = _blocos(corrido, INICIO_EN)
    if not blocos and not _sem_aviso_declarado(corrido):
        raise ErroDeParse("nenhum WARNING NR e nenhum NIL: o layout mudou?")
    for bloco in blocos:
        # 11/12: o aviso 854 veio sem a linha "WARNING NR" e grudou no 853. Sem esta
        # conferência, o 853 sairia certo e o 854 sumiria sem erro nenhum.
        if len(re.findall(_k("ISSUED AT"), bloco)) > 1:
            numero = re.match(INGLES["numero"], bloco).group(1)
            raise ErroDeParse(f"dois avisos no bloco do {numero}: falta um WARNING NR na origem")
    return [ler_bloco(b, fonte, INGLES) for b in blocos]


AREA_PT = re.compile(r"ÁREA [A-ZÀ-Ü ]{3,25}")
AREA_EN = re.compile(r"[A-Z ]{3,25} AREA")
TITULO_CHM = "METAREA V - AVISOS DE MAU TEMPO"


def ler_chm(pagina: str) -> list[Aviso]:
    """A parte em português da página, um aviso por número, com as áreas que ele atinge."""
    linhas = linhas_html(pagina)
    if TITULO_CHM not in linhas:
        raise ErroDeParse(f"página do CHM sem {TITULO_CHM!r}: o layout mudou?")
    inicio = linhas.index(TITULO_CHM)
    blocos: dict[int, list[str]] = {}  # número -> linhas do aviso (a 1ª vez que aparece)
    areas: dict[int, list[str]] = {}
    area, atual = None, None
    for linha in linhas[inicio + 1 :]:
        if AREA_EN.fullmatch(linha) or linha.startswith("WARNING NR") or linha == "Compartilhe:":
            break  # começou a versão em inglês, ou acabou a lista
        if AREA_PT.fullmatch(linha) and " ENTRE " not in linha:
            area, atual = linha.removeprefix("ÁREA "), None
            continue
        if m := re.match(PORTUGUES["numero"], linha):
            numero = int(m.group(1))
            atual = numero if numero not in blocos else None  # repetido: só soma a área
            blocos.setdefault(numero, [])
            if area and area not in areas.setdefault(numero, []):
                areas[numero].append(area)
        if atual is not None:
            blocos[atual].append(linha)
    avisos = [
        ler_bloco(" ".join(ls), "avisos_chm", PORTUGUES, tuple(areas.get(n, ())))
        for n, ls in blocos.items()
    ]
    no_mapa = set(map(int, re.findall(r"aviso-(\d+)-gatilho", pagina)))
    faltam = no_mapa - {a.numero for a in avisos}
    if faltam:
        raise ErroDeParse(f"avisos no mapa e fora do texto: {sorted(faltam)}")
    return avisos


def ler_avisos(fonte: str, bruto: str) -> list[Aviso]:
    """Bruto -> avisos. Levanta ErroDeParse se o bruto não for o que se espera da fonte."""
    if fonte == "avisos_chm":
        return ler_chm(bruto)
    if fonte in ("avisos_omm", "boletim_omm"):
        return ler_omm(fonte, bruto)
    raise ValueError(f"fonte sem parser de avisos: {fonte!r}")
