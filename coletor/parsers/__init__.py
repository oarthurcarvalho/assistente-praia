"""Parsers do bruto: o texto guardado vira dado com contrato (pydantic).

O parse roda depois de gravar o bruto: erro de parse vira falha da fonte no log, nunca
perda de dado. O parse oficial (silver) continua no Databricks na parte A; aqui ele vigia
a coleta.
"""


class ErroDeParse(ValueError):
    """O bruto não virou o que devia: layout novo, campo sumido ou contrato quebrado."""
