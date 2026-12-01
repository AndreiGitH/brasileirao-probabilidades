"""Monta a base única de jogos (data/processed/jogos.csv) a partir das fontes.

Prioridade dos placares por temporada:
  2003-2024  adaoduque (GitHub)
  2025       openfootball (GitHub)
  corrente   football-data.org (precisa de token); sem token, openfootball
Odds de fechamento: football-data.co.uk, juntadas por temporada+mandante+visitante.
Fontes que falham (rede, token) são avisadas e puladas, nunca inventadas.
"""

from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from . import DADOS
from .esquema import COLUNAS_ODDS, validar
from .fontes import footballdata_org, footballdata_uk, historico_github, openfootball

log = logging.getLogger(__name__)
ARQUIVO = DADOS / "processed" / "jogos.csv"
MANUAL = DADOS / "manual" / "resultados.csv"
CHAVE = ["temporada", "mandante", "visitante"]


def _tentar(nome: str, func, *args):
    try:
        return func(*args)
    except Exception as e:  # noqa: BLE001 - rede bloqueada, token ausente, formato mudou...
        log.warning("Fonte %s indisponível: %s", nome, e)
        return None


def _juntar_odds(jogos: pd.DataFrame, odds: pd.DataFrame | None) -> pd.DataFrame:
    if odds is None:
        return jogos
    o = odds[CHAVE + COLUNAS_ODDS + ["gols_mandante", "gols_visitante"]].rename(
        columns={"gols_mandante": "gm_odds", "gols_visitante": "gv_odds"})
    out = jogos.drop(columns=COLUNAS_ODDS).merge(o, on=CHAVE, how="left")
    # Confere os placares entre as duas fontes onde ambas têm o jogo encerrado.
    ambos = out["gols_mandante"].notna() & out["gm_odds"].notna()
    diverge = ambos & ((out["gols_mandante"] != out["gm_odds"])
                       | (out["gols_visitante"] != out["gv_odds"]))
    if diverge.any():
        log.warning("%d placares divergem entre as fontes:\n%s", int(diverge.sum()),
                    out.loc[diverge, CHAVE + ["gols_mandante", "gols_visitante",
                                              "gm_odds", "gv_odds"]].to_string())
    return out.drop(columns=["gm_odds", "gv_odds"])


def montar(temporada_atual: int | None = None) -> pd.DataFrame:
    temporada_atual = temporada_atual or date.today().year
    partes = []

    hist = _tentar("adaoduque", historico_github.coletar)
    if hist is not None:
        partes.append(hist[hist["temporada"] <= 2024])

    for ano in range(2025, temporada_atual):
        p = _tentar(f"openfootball {ano}", openfootball.coletar, ano)
        if p is not None:
            partes.append(p)

    atual = _tentar("football-data.org", footballdata_org.coletar, temporada_atual)
    if atual is None:
        log.warning("Usando openfootball para %d: pode estar rodadas atrasado.",
                    temporada_atual)
        atual = _tentar(f"openfootball {temporada_atual}", openfootball.coletar,
                        temporada_atual)
    if atual is not None:
        partes.append(atual)

    if not partes:
        raise RuntimeError("Nenhuma fonte de dados respondeu.")
    jogos = pd.concat(partes, ignore_index=True)
    jogos = _juntar_odds(jogos, _tentar("football-data.co.uk", footballdata_uk.coletar))
    jogos = aplicar_manuais(jogos)
    return jogos.sort_values(["temporada", "data", "mandante"]).reset_index(drop=True)


def _contagens(df: pd.DataFrame) -> pd.DataFrame:
    return df.groupby("temporada").agg(encerrados=("gols_mandante", "count"),
                                       odds_med=("odd_med_casa", "count"),
                                       odds_pin=("odd_pin_casa", "count"))


def regressoes(nova: pd.DataFrame, atual: pd.DataFrame) -> list[str]:
    """Temporadas em que a base nova tem MENOS jogos encerrados ou odds que a atual."""
    a, n = _contagens(atual), _contagens(nova).reindex(_contagens(atual).index, fill_value=0)
    pior = (n < a).any(axis=1)
    def fmt(linha):
        return ", ".join(f"{k}={int(v)}" for k, v in linha.items())
    return [f"{t}: nova ({fmt(n.loc[t])}) < atual ({fmt(a.loc[t])})" for t in a.index[pior]]


def salvar(jogos: pd.DataFrame, forcar: bool = False) -> bool:
    """Grava a base. Recusa se ela perder informação em relação à atual.

    Protege contra rodar `atualizar` numa máquina sem token/rede, que trocaria
    dados completos por fontes atrasadas. Devolve True se gravou.
    """
    if ARQUIVO.exists() and not forcar:
        problemas = regressoes(jogos, carregar())
        if problemas:
            log.warning("Base NÃO gravada: a nova perderia dados (use --forcar se for "
                        "intencional):\n  %s", "\n  ".join(problemas))
            return False
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    jogos.to_csv(ARQUIVO, index=False, date_format="%Y-%m-%d")
    return True


def carregar() -> pd.DataFrame:
    df = pd.read_csv(ARQUIVO, parse_dates=["data"])
    for c in ("rodada", "gols_mandante", "gols_visitante"):
        df[c] = df[c].astype("Int64")
    return df


def relatorio(jogos: pd.DataFrame) -> str:
    linhas = ["temporada  jogos  encerrados  com_odds  fonte"]
    for t, g in jogos.groupby("temporada"):
        linhas.append(f"{t:>9}  {len(g):>5}  {int(g['gols_mandante'].notna().sum()):>10}"
                      f"  {int(g['odd_pin_casa'].notna().sum()):>8}  {g['fonte'].iloc[0]}")
    problemas = validar(jogos)
    linhas.append("Problemas: " + ("; ".join(problemas) if problemas else "nenhum"))
    return "\n".join(linhas)


def aplicar_manuais(jogos: pd.DataFrame, arquivo=MANUAL) -> pd.DataFrame:
    """Preenche placares informados à mão (data/manual/resultados.csv).

    Só vale enquanto a fonte ainda não tem o placar. Quando a fonte trouxer o
    resultado, ela prevalece; se divergir do manual, avisa.
    """
    if not arquivo.exists():
        return jogos
    from .times import padronizar
    man = pd.read_csv(arquivo)
    out = jogos.copy()
    for r in man.itertuples(index=False):
        m, v = padronizar(r.mandante), padronizar(r.visitante)
        sel = (out["temporada"] == r.temporada) & (out["mandante"] == m) & (out["visitante"] == v)
        if not sel.any():
            log.warning("Resultado manual sem jogo correspondente: %s x %s", m, v)
            continue
        i = out.index[sel][0]
        if pd.isna(out.at[i, "gols_mandante"]):
            out.loc[i, ["gols_mandante", "gols_visitante"]] = [int(r.gols_mandante),
                                                               int(r.gols_visitante)]
            log.info("Resultado manual aplicado: %s %d x %d %s", m, r.gols_mandante,
                     r.gols_visitante, v)
        elif (out.at[i, "gols_mandante"], out.at[i, "gols_visitante"]) != (
                r.gols_mandante, r.gols_visitante):
            log.warning("Fonte e manual divergem em %s x %s: fonte %s x %s, manual %s x %s",
                        m, v, out.at[i, "gols_mandante"], out.at[i, "gols_visitante"],
                        r.gols_mandante, r.gols_visitante)
    return out


CARTOES = DADOS / "manual" / "cartoes.csv"


def carregar_cartoes(temporada: int) -> dict[str, dict]:
    """Cartões por clube (data/manual/cartoes.csv), usados no desempate."""
    if not CARTOES.exists():
        return {}
    from .times import padronizar
    df = pd.read_csv(CARTOES)
    df = df[df["temporada"] == temporada]
    return {padronizar(r.time): {"amarelos": int(r.amarelos), "vermelhos": int(r.vermelhos),
                                 "jogos": int(r.jogos)} for r in df.itertuples(index=False)}
