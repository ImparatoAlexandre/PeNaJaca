"""Funcoes comuns dos modelos de opcoes (Evolucao_stock, Evolucao_call_put, Evolucao_vol_call_put, Vol_momento, Completar_opcoes_*).

Sinais   carregar_operacoes: sinais de oper_abertas (dia_hist = 1) com opcoes de liquidez Alta / Muito alta, filtrados por
         ESTRATEGIA e ORDEM_MAX (cada modelo define os seus antes de chamar: base.ESTRATEGIA, base.ORDEM_MAX = ...).
Precos   carregar_precos (Stocks_Ind) e carregar_opcoes (Call_Put_dados); cadeia = opcoes do registo do dia (ou do mais
         recente ate DIAS_FALLBACK_CADEIA dias antes); preco_opcao = Black-Scholes (bs_opcao, ate 2026-11-17 no Evolucao_opc_collar) com a
         IV da recolha, sem IV usa o lastPrice; escolher_por_delta = contrato com delta mais proximo (ate DELTA_TOLERANCIA).
Prazo    dias_uteis do dia seguinte ate ao fim (inclusive, sem FERIADOS_NYSE desde 2026-12-16); venc_valido = vencimento aceite para as pernas (desde 2026-10-27:
         sexta-feira com >= 10 dias uteis; antes >= 8).
Trava    sinal de hoje: na 1.a rodada em que tem entrada, vencimento, strike, IV e valor das opcoes vao para
         TABELA_TRAVAS; as rodadas seguintes do dia (e dos dias seguintes) usam essa entrada, nao a cadeia
         recolhida depois. So vale enquanto a hora do sinal em oper_abertas for a mesma (reprocessado: escolhe de novo).
Antes    estas funcoes estavam no Evolucao_put_30.py (separado em Opcoes_base.py e Evolucao_stock.py em 2026-10-24).
"""
import math
from datetime import date, datetime, timedelta
from statistics import NormalDist

import numpy as np
import pandas as pd


DB_FILE = r"C:\BD\Stocks.duckdb"
SQLITE_FILE = r"C:\Metabase\data\visualizacao.sqlite"
TABELA_TRAVAS = "Entrada_opc_travada"  # entrada das opcoes (strike, IV, valor) dos sinais do dia, gravada na 1.a rodada

ESTRATEGIA = None    # None = ext + fase2; "ext" ou "fase2" para so uma estrategia (definido pelo modelo que chama)
ORDEM_MAX = 1        # so sinais com ordem_selecao_dia <= ORDEM_MAX (None = todos)
DIAS_UTEIS_MIN_VENC = 10        # sinais desde DATA_REGRA_VENC: vencimento a sexta-feira com >= 10 dias uteis
DIAS_UTEIS_MIN_VENC_ANTES = 8   # sinais anteriores: >= 8 dias uteis (regra ate 2026-10-26, mantem o historico)
DATA_REGRA_VENC = "20261027"
DELTA_TOLERANCIA = 0.10  # sem opcao com delta a menos disto do pretendido: sem_put / sem_call
DIAS_FALLBACK_CADEIA = 3
JUROS = 0.04

_N = NormalDist().cdf
VOL_MINIMA_BS = 0.01

# Feriados da bolsa de NY (pregao fechado o dia todo), 2026-12-15. Usados em dias_uteis e em e_dia_vencimento:
# quando a sexta e feriado (ex.: 25/12/2026, 01/01/2027, Sexta-feira Santa) as opcoes semanais vencem na quinta.
# ATUALIZAR no fim de cada ano (a lista acaba em 2028).
FERIADOS_NYSE = [
    "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19", "2025-07-04",
    "2025-09-01", "2025-11-27", "2025-12-25",
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07",
    "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
    "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19", "2028-07-04", "2028-09-04", "2028-11-23",
    "2028-12-25",
]
_FERIADOS = set(date.fromisoformat(d) for d in FERIADOS_NYSE)
_FERIADOS_NP = np.array(FERIADOS_NYSE, dtype="datetime64[D]")
# dias_uteis so desconta os feriados a partir deste dia (mantem o historico: com feriados, 18 operacoes antigas ficavam
# com vencimento abaixo do minimo de dias uteis e seriam reescolhidas, ex. etapa5 de 13/11 e 20/11)
DATA_REGRA_FERIADOS = "20261216"


def e_dia_vencimento(d: date) -> bool:
    """Dia de vencimento das opcoes semanais: sexta-feira util, ou quinta-feira quando a sexta seguinte e feriado."""
    if isinstance(d, datetime):  # pd.Timestamp / datetime: compara como data
        d = d.date()
    if d.weekday() == 4:
        return d not in _FERIADOS
    return d.weekday() == 3 and (d + timedelta(days=1)) in _FERIADOS and d not in _FERIADOS


def bs_opcao(spot, strike, data_evolucao, vencimento, vol, tipo):
    """Preco Black-Scholes (mesma formula de "BS precificacao.xlsx"): juro JUROS, prazo em dias uteis / 252, no dia do
    vencimento o valor intrinseco. Ate 2026-11-17 estava no Evolucao_opc_collar.py (copiada sem mudancas)."""
    if spot is None or strike is None or vol is None or vol < VOL_MINIMA_BS or not data_evolucao or vencimento is None:
        return None
    if vol > 5:  # algumas linhas inseridas manualmente gravam a IV em % (80.0 em vez de 0.80)
        vol = vol / 100
    dia = datetime.strptime(str(data_evolucao), "%Y%m%d").date()
    venc = vencimento if isinstance(vencimento, date) else datetime.strptime(str(vencimento)[:10], "%Y-%m-%d").date()
    du = dias_uteis(dia, venc)
    is_call = str(tipo).upper() == "CALL"
    if du <= 0:
        return max(spot - strike, 0.0) if is_call else max(strike - spot, 0.0)

    t = du / 252
    juros_ln = math.log(1 + JUROS)
    d1 = (math.log(spot / strike) + ((vol ** 2) / 2 + juros_ln) * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    desconto = (1 + JUROS) ** t
    if is_call:
        return spot * _N(d1) - strike * _N(d2) / desconto
    return strike * _N(-d2) / desconto - spot * _N(-d1)


def para_data(valor) -> date:
    if isinstance(valor, date):
        return valor
    return datetime.strptime(str(valor).replace("-", "")[:8], "%Y%m%d").date()


def ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


def dias_uteis(inicio: date, fim: date) -> int:
    # dias uteis do dia seguinte a inicio ate fim (inclusive); sem FERIADOS_NYSE quando inicio >= DATA_REGRA_FERIADOS
    feriados = _FERIADOS_NP if ymd(inicio) >= DATA_REGRA_FERIADOS else []
    return int(np.busday_count(inicio + timedelta(days=1), fim + timedelta(days=1), holidays=feriados))


def venc_valido(dia, venc) -> bool:
    """Vencimento aceite para as pernas de um sinal do dia: desde DATA_REGRA_VENC dia de vencimento semanal (sexta, ou
    quinta antes de sexta feriado: e_dia_vencimento) com >= DIAS_UTEIS_MIN_VENC dias uteis; antes >= DIAS_UTEIS_MIN_VENC_ANTES
    dias uteis (qualquer dia da semana)."""
    d0 = para_data(dia)
    if ymd(d0) >= DATA_REGRA_VENC:
        return e_dia_vencimento(venc) and dias_uteis(d0, venc) >= DIAS_UTEIS_MIN_VENC
    return dias_uteis(d0, venc) >= DIAS_UTEIS_MIN_VENC_ANTES


def delta_bs(spot, strike, du, vol, tipo):
    if vol is None or vol != vol or vol <= 0 or du <= 0:
        return None
    if vol > 5:
        vol = vol / 100
    t = du / 252
    d1 = (math.log(spot / strike) + (vol * vol / 2 + math.log(1 + JUROS)) * t) / (vol * math.sqrt(t))
    return _N(d1) if tipo == "CALL" else _N(d1) - 1


def filtro_liquidez_desde(con, alias="l", col_data="op.data_operacao"):
    """Ticker promovido pelo Liquidez_opc: so os sinais a partir do dia da promocao (liquidez_desde)."""
    cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'Stocks_OPC_liquidez'").fetchall()}
    if "liquidez_desde" not in cols:
        return ""
    return f"AND ({alias}.liquidez_desde IS NULL OR CAST({col_data} AS VARCHAR) >= {alias}.liquidez_desde)"


def carregar_operacoes(con):
    filtro_estrategia = f"AND lower(trim(op.estrategia)) = '{ESTRATEGIA}'" if ESTRATEGIA else ""
    filtro_desde = filtro_liquidez_desde(con)
    filtro_ordem = f"HAVING MIN(TRY_CAST(op.ordem_selecao_dia AS INTEGER)) <= {int(ORDEM_MAX)}" if ORDEM_MAX else ""
    return con.execute(
        f"""
        SELECT
            CAST(op.data_operacao AS VARCHAR) AS dataoperacao,
            trim(op.ticker) AS ticker,
            MIN(op.hora) AS hora,
            string_agg(DISTINCT lower(trim(op.estrategia)), '+' ORDER BY lower(trim(op.estrategia))) AS estrategia,
            MIN(TRY_CAST(op.ordem_selecao_dia AS INTEGER)) AS ordem_selecao_dia,
            MIN(TRY_CAST(op.rank_mm50_dia AS INTEGER)) AS rank_mm50_dia,
            MAX(TRY_CAST(op."dist_MM50%" AS DOUBLE)) AS dist_mm50,
            MAX(TRY_CAST(op.close AS DOUBLE)) AS close_oper
        FROM oper_abertas AS op
        INNER JOIN Stocks_OPC_liquidez AS l
            ON trim(l.ticker) = trim(op.ticker)
        WHERE TRY_CAST(op.dia_hist AS INTEGER) = 1
          AND l.liquidez_classificacao IN ('Alta', 'Muito alta')
          {filtro_desde}
          {filtro_estrategia}
        GROUP BY 1, 2
        {filtro_ordem}
        ORDER BY 1, 3, 2
        """
    ).fetchdf()


def carregar_precos(con, tickers, desde):
    lista = ",".join("'" + t.replace("'", "''") + "'" for t in tickers)
    df = con.execute(
        f"""
        SELECT trim(ticker) AS ticker, CAST(data AS VARCHAR) AS d,
               TRY_CAST(Open AS DOUBLE) AS o, TRY_CAST(Max AS DOUBLE) AS h, TRY_CAST(Min AS DOUBLE) AS l,
               TRY_CAST(close AS DOUBLE) AS c
        FROM Stocks_Ind
        WHERE trim(ticker) IN ({lista}) AND CAST(data AS VARCHAR) >= '{desde}'
        ORDER BY 1, 2
        """
    ).fetchdf()
    return {t: g.set_index("d") for t, g in df.groupby("ticker")}


# Indicadores do sinal (colunas das etapas 1 a 4; antes so no Evolucao_etapa3.py, movidos em 2026-11-11)
INDICADORES = ["liquidez", "MOM20", "dist_MM50%", "VR10", "vol_hist20", "MIN %", "MAX %", "maior_mov %",
               "mov_esperado_D5", "vol10_40", "vol20_40", "Z60_vol20"]  # ultimas 4 desde 2026-12-15 (Stocks_Ind, dia do sinal)
JANELA_VOL = 20  # vol_hist20: vol realizada anualizada (%) dos 20 retornos diarios ate ao dia do sinal
DIAS_MOV = 7     # MIN % / MAX %: menor Min e maior Max do D1 ao D7 face ao close do sinal

# Colunas de volatilidade da Stocks_Ind (2026-12-15), gravadas pelo Atualizar_Stocks_Ind e pelo Preencher_vol_Stocks_Ind.
# volN = mesma conta do vol_hist20 em indicadores(): desvio (ddof=1) dos N ultimos retornos diarios em log x raiz(252) x 100.
# Z60_vol20 = (vol20 - media da vol20 nos 60 pregoes) / desvio da vol20 nos 60 pregoes (|Z| < 0.5 = fase calma).
# vol10_40 / vol20_40 = razao das vols (> 1: vol curta acima da longa); cruz_* = 1 no dia em que a razao passa de <= 1 para > 1.
# mov_esperado_D5 = movimento tipico (%) em 5 pregoes pela vol20: vol20 / raiz(252) x raiz(5).
COLUNAS_VOL = ["vol10", "vol20", "vol40", "Z60_vol20", "vol10_40", "vol20_40", "cruz_vol10_40", "cruz_vol20_40",
               "mov_esperado_D5"]
HISTORICO_MIN_VOL = 80  # pregoes para o Z60_vol20 sair (20 retornos da vol20 + 60 da media / desvio)


def colunas_vol(close):
    """Colunas COLUNAS_VOL de uma serie de closes de um ativo, ordenada por data (indice preservado)."""
    close = pd.to_numeric(close, errors="coerce")
    ret = np.log(close.where(close > 0)).diff()
    out = pd.DataFrame(index=close.index)
    for n in (10, 20, 40):
        out[f"vol{n}"] = ret.rolling(n, min_periods=n).std(ddof=1) * math.sqrt(252) * 100
    media = out["vol20"].rolling(60, min_periods=60).mean()
    desvio = out["vol20"].rolling(60, min_periods=60).std(ddof=1)
    out["Z60_vol20"] = ((out["vol20"] - media) / desvio).replace([np.inf, -np.inf], np.nan)
    for curta in (10, 20):
        razao = (out[f"vol{curta}"] / out["vol40"]).replace([np.inf, -np.inf], np.nan)
        anterior = razao.shift(1)
        cruz = ((razao > 1) & (anterior <= 1)).astype(float)
        out[f"vol{curta}_40"] = razao
        out[f"cruz_vol{curta}_40"] = cruz.where(razao.notna() & anterior.notna())
    out["mov_esperado_D5"] = out["vol20"] / math.sqrt(252) * math.sqrt(5)
    arred = {c: 3 for c in ("vol10_40", "vol20_40")}
    return out[COLUNAS_VOL].round({c: arred.get(c, 2) for c in COLUNAS_VOL})


def carregar_indicadores(con, tickers, desde):
    inicio = (pd.Timestamp(desde) - pd.Timedelta(days=60)).strftime("%Y%m%d")
    px = con.execute(
        """
        SELECT CAST(data AS VARCHAR) AS d, trim(ticker) AS ticker, TRY_CAST(close AS DOUBLE) AS c,
               TRY_CAST(Max AS DOUBLE) AS h, TRY_CAST(Min AS DOUBLE) AS l,
               TRY_CAST(MOM20 AS DOUBLE) AS mom20, TRY_CAST("dist_MM50%" AS DOUBLE) AS dmm50, TRY_CAST(VR10 AS DOUBLE) AS vr10,
               TRY_CAST(mov_esperado_D5 AS DOUBLE) AS mov_esp, TRY_CAST(vol10_40 AS DOUBLE) AS r10,
               TRY_CAST(vol20_40 AS DOUBLE) AS r20, TRY_CAST(Z60_vol20 AS DOUBLE) AS z60
        FROM Stocks_Ind
        WHERE CAST(data AS VARCHAR) >= ? AND trim(ticker) IN (SELECT unnest(?))
        """, [inicio, list(tickers)]).fetchdf()
    return {t: g.drop_duplicates("d", keep="last").set_index("d").sort_index() for t, g in px.groupby("ticker")}


def indicadores(op, p):
    """MOM20, dist_MM50%, VR10, mov_esperado_D5, vol10_40, vol20_40 e Z60_vol20 da Stocks_Ind no dia do sinal; vol_hist20;
    MIN % / MAX % do D1 ao D7; maior_mov % = maior |MIN|, |MAX|."""
    vazio = dict.fromkeys(INDICADORES[1:], np.nan)
    if p is None or op.dataoperacao not in p.index or not op.close_oper == op.close_oper:
        return vazio
    s = p.loc[op.dataoperacao]
    hist = p.c[p.index <= op.dataoperacao].tail(JANELA_VOL + 1)
    vol = float(np.log(hist).diff().std() * np.sqrt(252) * 100) if len(hist) > JANELA_VOL else np.nan
    fut = p[p.index > op.dataoperacao].iloc[:DIAS_MOV]
    c0 = float(op.close_oper)
    mn = (fut.l.min() / c0 - 1) * 100 if len(fut) else np.nan
    mx = (fut.h.max() / c0 - 1) * 100 if len(fut) else np.nan
    return {"MOM20": s.mom20, "dist_MM50%": s.dmm50, "VR10": s.vr10, "vol_hist20": vol, "MIN %": mn, "MAX %": mx,
            "maior_mov %": max(abs(mn), abs(mx)) if len(fut) else np.nan,
            "mov_esperado_D5": s.mov_esp, "vol10_40": s.r10, "vol20_40": s.r20, "Z60_vol20": s.z60}


def calcular_indicadores(con, ops):
    """INDICADORES (sem arredondar) para cada linha de ops (dataoperacao, ticker, close_oper), no mesmo indice;
    liquidez = classificacao atual da Stocks_OPC_liquidez."""
    if ops.empty:
        return pd.DataFrame(columns=INDICADORES, index=ops.index)
    ind_px = carregar_indicadores(con, ops.ticker.unique(), ops.dataoperacao.min())
    ind = pd.DataFrame([indicadores(op, ind_px.get(op.ticker)) for op in ops.itertuples()], index=ops.index)
    liq = con.execute("SELECT trim(ticker) AS t, any_value(liquidez_classificacao) AS l FROM Stocks_OPC_liquidez GROUP BY 1").fetchdf()
    ind.insert(0, "liquidez", ops.ticker.map(liq.set_index("t").l))
    return ind


def juntar_indicadores(con, df):
    """Acrescenta a df as colunas INDICADORES (arredondadas a 2 casas)."""
    ind = calcular_indicadores(con, df)
    for col in INDICADORES:
        df[col] = ind[col].values if col == "liquidez" else pd.to_numeric(ind[col], errors="coerce").round(2).values
    return df


def carregar_opcoes(con, tickers, desde):
    lista = ",".join("'" + t.upper().replace("'", "''") + "'" for t in tickers)
    df = con.execute(
        f"""
        SELECT upper(trim(ticker)) AS ticker, upper(trim(tipo)) AS tipo, CAST(DataRegistro AS VARCHAR) AS dr,
               CAST(dataStrike AS DATE) AS venc, TRY_CAST(strike AS DOUBLE) AS strike,
               MAX(TRY_CAST(lastPrice AS DOUBLE)) AS lp, MAX(TRY_CAST(bid AS DOUBLE)) AS bid,
               MAX(TRY_CAST(ask AS DOUBLE)) AS ask, MAX(TRY_CAST(impliedVolatility AS DOUBLE)) AS iv
        FROM Call_Put_dados
        WHERE upper(trim(ticker)) IN ({lista}) AND CAST(DataRegistro AS VARCHAR) >= '{desde}'
        GROUP BY ALL
        """
    ).fetchdf()
    df["venc"] = pd.to_datetime(df.venc).dt.date
    return {t: g for t, g in df.groupby("ticker")}


def cadeia(opc_t, tipo, dia, venc=None):
    """Opcoes do registo do dia (ou do mais recente ate DIAS_FALLBACK_CADEIA dias antes)."""
    lim = ymd(para_data(dia) - timedelta(days=DIAS_FALLBACK_CADEIA))
    c = opc_t[(opc_t.tipo == tipo) & (opc_t.dr <= dia) & (opc_t.dr >= lim) & (opc_t.lp > 0)]
    if venc is not None:
        c = c[c.venc == venc]
    if c.empty:
        return c
    return c[c.dr == c.dr.max()]


def escolher_por_delta(c, spot, du, alvo_delta, tipo):
    if c.empty:
        return None
    c = c.assign(delta=[delta_bs(spot, k, du, v, tipo) for k, v in zip(c.strike, c.iv)]).dropna(subset=["delta"])
    if c.empty:
        return None
    melhor = c.iloc[(c.delta - alvo_delta).abs().argsort().iloc[0]]
    return melhor if abs(melhor.delta - alvo_delta) <= DELTA_TOLERANCIA else None


def escolher_put_por_distancia(c, spot, du, distancia):
    """Put com o maior strike <= spot * (1 - distancia)."""
    c = c[c.strike <= spot * (1 - distancia)]
    if c.empty:
        return None
    melhor = c.sort_values("strike").iloc[-1].copy()
    melhor["delta"] = delta_bs(spot, melhor.strike, du, melhor.iv, "PUT")
    return melhor


def preco_opcao(opc_t, tipo, venc, strike, dia, spot, iv_fallback):
    c = cadeia(opc_t, tipo, dia, venc)
    linha = c[c.strike == strike] if not c.empty else c
    iv = linha.iv.iloc[0] if not linha.empty else None
    if iv is None or iv != iv or iv <= 0:
        iv = iv_fallback
    v = bs_opcao(spot, strike, dia, venc, iv, tipo)
    if v is None and not linha.empty:
        v = float(linha.lp.iloc[0])
    return v


def carregar_travas(con, modelo):
    """Entradas travadas do modelo: {(dataoperacao, ticker, hora): linha}. A hora tem de bater com a do sinal em oper_abertas."""
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABELA_TRAVAS} (
            modelo VARCHAR, dataoperacao VARCHAR, ticker VARCHAR, hora VARCHAR, close_oper DOUBLE,
            venc_call DATE, strike_call DOUBLE, iv_call DOUBLE, valor_call DOUBLE, bid_call DOUBLE, ask_call DOUBLE,
            venc_put DATE, strike_put DOUBLE, iv_put DOUBLE, valor_put DOUBLE, bid_put DOUBLE, ask_put DOUBLE,
            gravado_em VARCHAR
        )
        """
    )
    df = con.execute(f"SELECT * FROM {TABELA_TRAVAS} WHERE modelo = ?", [modelo]).fetchdf()
    for col in ["venc_call", "venc_put"]:
        df[col] = pd.to_datetime(df[col]).dt.date
    df = df.astype(object).where(df.notna(), None)
    return {(r["dataoperacao"], r["ticker"], r["hora"]): r for r in df.to_dict("records")}


def gravar_travas(con, modelo, linhas):
    """Grava (ou substitui) as entradas dos sinais de hoje que ainda nao estavam travadas."""
    if not linhas:
        return 0
    df = pd.DataFrame(linhas).assign(modelo=modelo, gravado_em=datetime.now().strftime("%Y-%m-%d %H:%M"))
    cols = [r[1] for r in con.execute(f"PRAGMA table_info('{TABELA_TRAVAS}')").fetchall()]
    con.register("df_travas", df.reindex(columns=cols))
    con.execute(
        f"""
        DELETE FROM {TABELA_TRAVAS}
        WHERE (modelo, dataoperacao, ticker) IN (SELECT (modelo, dataoperacao, ticker) FROM df_travas)
        """
    )
    con.execute(f"INSERT INTO {TABELA_TRAVAS} BY NAME SELECT * FROM df_travas")
    con.unregister("df_travas")
    return len(df)


def avaliar_com_travas(con, modelo, ops, avaliar_fn, px, opc):
    """Avalia cada sinal; os sinais de hoje gravam a entrada na 1.a rodada e as rodadas seguintes reutilizam-na."""
    travas = carregar_travas(con, modelo)
    hoje = ymd(date.today())
    linhas, novas = [], []
    for op in ops.itertuples():
        trava = travas.get((op.dataoperacao, op.ticker, op.hora))
        r = avaliar_fn(op, px.get(op.ticker), opc.get(op.ticker.upper()), trava)
        e = r.pop("_entrada", None)
        if e is not None and trava is None and op.dataoperacao == hoje and op.hora:
            novas.append(dict(e, dataoperacao=op.dataoperacao, ticker=op.ticker, hora=op.hora, close_oper=op.close_oper))
        linhas.append(r)
    gravadas = gravar_travas(con, modelo, novas)
    if gravadas:
        print(f"{modelo}: {gravadas} entradas travadas ({', '.join(n['ticker'] for n in novas)})")
    return pd.DataFrame(linhas)
