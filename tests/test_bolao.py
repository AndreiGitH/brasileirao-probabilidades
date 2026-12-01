from datetime import datetime

import pytest

from brasileirao import bolao


@pytest.mark.parametrize("palpite,real,esperado", [
    ((2, 1), (2, 1), 20),   # placar exato
    ((1, 1), (2, 2), 12),   # empate, placar errado
    ((0, 0), (0, 0), 20),   # empate exato
    ((2, 0), (2, 1), 10),   # vencedor + gols do mandante
    ((3, 1), (2, 1), 10),   # vencedor + gols do visitante
    ((3, 0), (2, 1), 8),    # só o vencedor
    ((1, 0), (0, 1), 0),    # errou
    ((1, 1), (1, 0), 0),    # apostou empate, teve vencedor
    ((2, 1), (1, 1), 0),    # apostou vencedor, deu empate
])
def test_pontos(palpite, real, esperado):
    assert bolao.pontos(palpite, real) == esperado


CSV = (
    "Carimbo de data/hora,Nome,Palpite\n"
    '01/12/2026 10:00:00,Ana,"{""Grêmio|Mirassol"": [1, 0]}"\n'
    '01/12/2026 12:00:00,ana ,"{""Grêmio|Mirassol"": [2, 2]}"\n'   # reenviou: vale o último
    '02/12/2026 21:35:00,Bia,"{""Grêmio|Mirassol"": [1, 0]}"\n'   # depois do início: ignora
    '01/12/2026 11:00:00,Caio,palpite-quebrado\n'
)


def test_ler_palpites_ultimo_envio_e_prazo():
    p = bolao.ler_palpites(CSV, datetime(2026, 12, 2, 21, 30))
    assert [x["nome"] for x in p] == ["ana"]
    assert p[0]["palpites"]["Grêmio|Mirassol"] == (2, 2)


def test_ranking_conta_so_jogos_com_placar():
    palp = [{"nome": "Ana", "quando": datetime(2026, 12, 1),
             "palpites": {"A|B": (1, 0), "C|D": (2, 2)}},
            {"nome": "Bia", "quando": datetime(2026, 12, 1),
             "palpites": {"A|B": (1, 0), "C|D": (0, 1)}}]
    jogos = {"A|B": {"placar": [1, 0]}, "C|D": {"placar": None}}
    r = bolao.ranking(palp, jogos)
    assert [x["pontos"] for x in r] == [20, 20]
    assert r[0]["jogos"]["C|D"]["pontos"] is None


def test_empatados_dividem_posicao():
    palp = [{"nome": n, "quando": datetime(2026, 12, 1), "palpites": {"A|B": pl}}
            for n, pl in [("Ana", (1, 0)), ("Bia", (1, 0)), ("Caio", (0, 1))]]
    r = bolao.ranking(palp, {"A|B": {"placar": [1, 0]}})
    assert [x["posicao"] for x in r] == [1, 1, 3]


def test_descartar_palpites_antigos_de_um_nome():
    p = bolao.ler_palpites(CSV, datetime(2026, 12, 2, 21, 30), {"ana": "2026-12-01T12:30:00"})
    assert p == []
