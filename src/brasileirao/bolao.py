"""Bolão da última rodada: palpites (Google Forms), placares ao vivo e ranking.

Pontuação por jogo (regras do grupo):
  placar exato .................................. 20
  acertou o empate, errou o placar .............. 12
  acertou o vencedor e os gols de um dos times .. 10
  acertou só o vencedor ......................... 8
  errou ......................................... 0

Configuração em data/bolao/config.json. Placares vêm do football-data.org
(inclui jogos em andamento) e podem ser corrigidos em
data/bolao/placares_manual.csv (o manual prevalece).
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime

import pandas as pd
import requests

from . import DADOS
from .fontes import footballdata_org
from .fontes._http import USER_AGENT
from .times import TimeDesconhecido, padronizar

PASTA = DADOS / "bolao"
CONFIG = PASTA / "config.json"
MANUAL = PASTA / "placares_manual.csv"
SAIDA = PASTA / "ranking.json"
EM_JOGO = {"IN_PLAY", "PAUSED", "LIVE"}


def pontos(palpite: tuple[int, int], real: tuple[int, int]) -> int:
    pa, pb = palpite
    ra, rb = real
    if (pa, pb) == (ra, rb):
        return 20
    sinal_p = (pa > pb) - (pa < pb)
    sinal_r = (ra > rb) - (ra < rb)
    if sinal_p != sinal_r:
        return 0
    if sinal_r == 0:
        return 12
    if pa == ra or pb == rb:
        return 10
    return 8


def chave(mandante: str, visitante: str) -> str:
    return f"{mandante}|{visitante}"


def config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def ler_palpites(conteudo: str, inicio: datetime,
                 descartar_ate: dict[str, str] | None = None) -> list[dict]:
    """CSV publicado da planilha do formulário: Carimbo de data/hora, Nome, Palpite.

    Vale o último envio de cada nome feito ANTES do início da rodada.
    """
    linhas = list(csv.reader(io.StringIO(conteudo)))
    if not linhas:
        return []
    por_nome: dict[str, dict] = {}
    for r in linhas[1:]:
        if len(r) < 3 or not r[1].strip():
            continue
        try:
            quando = datetime.strptime(r[0].strip(), "%d/%m/%Y %H:%M:%S")
        except ValueError:
            continue
        if quando >= inicio:
            continue
        try:
            bruto = json.loads(r[2])
            palp = {k: (int(v[0]), int(v[1])) for k, v in bruto.items()}
        except (ValueError, TypeError, KeyError, IndexError):
            continue
        nome = " ".join(r[1].split())
        k = nome.lower()
        limite = (descartar_ate or {}).get(k)
        if limite and quando <= datetime.fromisoformat(limite):
            continue  # palpite apagado a pedido (envios posteriores valem)
        anteriores = por_nome.get(k, {}).get("envios", [])
        envios = sorted([*anteriores, {"quando": quando.strftime("%d/%m %H:%M"), "palpites": palp}],
                        key=lambda e: e["quando"])
        if k not in por_nome or quando >= por_nome[k]["quando"]:
            por_nome[k] = {"nome": nome, "quando": quando, "palpites": palp}
        por_nome[k]["envios"] = envios
    return list(por_nome.values())


def placares(conteudo_api: bytes | None, rodada: int) -> dict[str, dict]:
    """Jogos da rodada com status e placar atual (ao vivo ou final)."""
    jogos: dict[str, dict] = {}
    if conteudo_api:
        for j in json.loads(conteudo_api)["matches"]:
            if j.get("matchday") != rodada:
                continue
            try:
                m = footballdata_org._nome(j["homeTeam"])
                v = footballdata_org._nome(j["awayTeam"])
            except TimeDesconhecido:
                continue
            ft = (j.get("score") or {}).get("fullTime") or {}
            st = j.get("status", "")
            tem = ft.get("home") is not None and (st in EM_JOGO or st == "FINISHED")
            jogos[chave(m, v)] = {
                "mandante": m, "visitante": v, "inicio": j.get("utcDate"),
                "status": "fim" if st == "FINISHED" else "ao_vivo" if st in EM_JOGO
                else "a_jogar",
                "placar": [ft["home"], ft["away"]] if tem else None,
            }
    if MANUAL.exists():
        for r in pd.read_csv(MANUAL).itertuples(index=False):
            m, v = padronizar(r.mandante), padronizar(r.visitante)
            j = jogos.setdefault(chave(m, v), {"mandante": m, "visitante": v, "inicio": None,
                                                 "placar": None, "status": "a_jogar"})
            manual = [int(r.gols_mandante), int(r.gols_visitante)]
            api = j.get("placar")
            # O manual adianta gols que a API ainda não mostrou; quando a API
            # alcançar (ou passar), ela volta a valer.
            if str(r.status) == "fim":
                j["manual_final"] = True  # placar final confirmado à mão: nenhuma fonte muda
            if api is None or sum(manual) > sum(api) or str(r.status) == "fim":
                j["placar"] = manual
                if str(r.status) == "fim" or j.get("status") != "fim":
                    j["status"] = str(r.status) if "status" in r._fields else "fim"
    return jogos


ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/bra.1/scoreboard?dates={data}"


def placares_espn(data_yyyymmdd: str) -> dict[str, dict]:
    """Placar ao vivo do placar público da ESPN (atualiza durante o jogo)."""
    r = requests.get(ESPN.format(data=data_yyyymmdd), timeout=30,
                     headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    out: dict[str, dict] = {}
    for ev in r.json().get("events", []):
        for comp in ev.get("competitions", []):
            lados = {c.get("homeAway"): c for c in comp.get("competitors", [])}
            if "home" not in lados or "away" not in lados:
                continue
            nomes = []
            for lado in ("home", "away"):
                tm = lados[lado].get("team", {})
                nome = None
                for campo in ("shortDisplayName", "displayName", "name", "location"):
                    try:
                        nome = padronizar(tm.get(campo) or "")
                        break
                    except TimeDesconhecido:
                        continue
                nomes.append(nome)
            if None in nomes:
                print("ESPN: clube não reconhecido:", [lados[x].get("team", {}).get("displayName")
                                                      for x in ("home", "away")])
                continue
            estado = (comp.get("status") or ev.get("status") or {}).get("type", {}).get("state")
            try:
                placar = [int(lados["home"].get("score")), int(lados["away"].get("score"))]
            except (TypeError, ValueError):
                placar = None
            out[chave(*nomes)] = {
                "placar": placar if estado in ("in", "post") else None,
                "status": "fim" if estado == "post" else "ao_vivo" if estado == "in" else "a_jogar",
            }
    return out


def _mesclar(jogos: dict[str, dict], extra: dict[str, dict]) -> None:
    """Fica com o placar mais adiantado entre as fontes; 'fim' de qualquer uma vale."""
    for k, e in extra.items():
        j = jogos.get(k)
        if j is None or e.get("placar") is None or j.get("manual_final"):
            continue
        if j.get("placar") is None or sum(e["placar"]) > sum(j["placar"]) or (
                e["status"] == "fim" and sum(e["placar"]) >= sum(j["placar"])):
            j["placar"] = e["placar"]
        if e["status"] == "fim" or j.get("status") == "a_jogar":
            j["status"] = e["status"]


def _classificacao_ao_vivo(temporada: int, jogos: dict[str, dict]) -> list[dict]:
    """Tabela com os jogos já encerrados + o placar parcial dos jogos em andamento."""
    from . import dados
    from .tabela import classificacao
    base = dados.carregar()
    t = base[base["temporada"] == temporada].copy()
    for j in jogos.values():
        if j.get("placar") is None:
            continue
        sel = (t["mandante"] == j["mandante"]) & (t["visitante"] == j["visitante"])
        t.loc[sel, "gols_mandante"] = j["placar"][0]
        t.loc[sel, "gols_visitante"] = j["placar"][1]
    tab = classificacao(t)
    return [{"pos": int(i), "time": r.time, "pts": int(r.pts), "j": int(r.j), "v": int(r.v),
             "sg": int(r.sg), "gp": int(r.gp)} for i, r in tab.iterrows()]


def ranking(palpites: list[dict], jogos: dict[str, dict]) -> list[dict]:
    tabela = []
    for p in palpites:
        total, exatos, detalhes = 0, 0, {}
        for k, palp in p["palpites"].items():
            j = jogos.get(k)
            pt = None
            if j and j.get("placar") is not None:
                pt = pontos(palp, tuple(j["placar"]))
                total += pt
                exatos += pt == 20
            detalhes[k] = {"palpite": list(palp), "pontos": pt}
        tabela.append({"nome": p["nome"], "pontos": total, "exatos": exatos,
                       "enviado": p["quando"].strftime("%d/%m %H:%M"), "jogos": detalhes,
                       "n_envios": len(p.get("envios", [1])),
                       "envios": [{"quando": e["quando"],
                                   "palpites": {k: list(v) for k, v in e["palpites"].items()}}
                                  for e in p.get("envios", [])] if len(p.get("envios", [])) > 1
                       else []})
    tabela.sort(key=lambda x: (-x["pontos"], x["nome"].lower()))
    # Empatados em pontos dividem a posição (regra do prêmio): 1, 1, 3...
    for i, t in enumerate(tabela, 1):
        t["posicao"] = tabela[i - 2]["posicao"] if i > 1 and t["pontos"] == tabela[i - 2]["pontos"] else i
    return tabela


def atualizar() -> dict:
    cfg = config()
    inicio = datetime.fromisoformat(cfg["inicio"])
    csv_txt = ""
    if cfg.get("csv_url"):
        r = requests.get(cfg["csv_url"], timeout=60, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        csv_txt = r.content.decode("utf-8")
    try:
        api = requests.get(footballdata_org.URL.format(ano=cfg["temporada"]), timeout=60,
                           headers={"X-Auth-Token": footballdata_org._token(),
                                    "User-Agent": USER_AGENT})
        api.raise_for_status()
        conteudo = api.content
    except Exception as e:  # noqa: BLE001 - sem API: segue com placares manuais
        print(f"Placares da API indisponíveis: {e}")
        conteudo = None
    jogos = placares(conteudo, cfg["rodada"])
    try:
        _mesclar(jogos, placares_espn(inicio.strftime("%Y%m%d")))
    except Exception as e:  # noqa: BLE001 - ESPN fora do ar: segue com as outras fontes
        print(f"ESPN indisponível: {e}")
    saida_class = _classificacao_ao_vivo(cfg["temporada"], jogos)
    saida = {
        "classificacao": saida_class,
        "atualizado_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "inicio": cfg["inicio"],
        "jogos": list(jogos.values()),
        "ranking": ranking(ler_palpites(csv_txt, inicio, cfg.get("descartar_ate")), jogos),
    }
    PASTA.mkdir(parents=True, exist_ok=True)
    SAIDA.write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")
    return saida
