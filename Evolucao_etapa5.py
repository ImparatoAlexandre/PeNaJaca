"""Etapa 5 (na view: modelo etapa5). Compra de call e put (delta 0.30 / -0.30) como a Etapa 1, nos tickers da view Variacoes_liq.

Sinais   view Variacoes_liq (Variacoes_liq.sql): liquidez Alta / Muito alta, amp_med20 >= 8, amp_med5 >= amp_med20, |dist_MM50%| > 25
         (historico mai/25-nov/26: ~87% tocam +-11% intradiario nos 5 pregoes seguintes).
Trava    o sinal fica gravado em TABELA_SINAIS na 1.a rodada em que aparece (com o close desse momento e a hora): se a Stocks_Ind
         do dia mudar e o ticker sair da view, o sinal continua. A entrada das opcoes (strikes, IV, valores) fica em
         Entrada_opc_travada (modelo etapa5), como nas outras etapas.
Regra    todos os sinais entram na tabela, tambem os de um ticker com operacao ainda aberta (2026-11-24; antes os sinais
         seguintes do mesmo ticker so contavam a partir do dia de saida).
Filtro   (2026-11-24) so entra com IV media do par (call + put) / 2 < vol_hist20 do ativo (opcao mais barata que o movimento
         realizado). Os outros ficam na tabela com status 'iv_acima_vol20' (fora da view) e nao bloqueiam o ticker.
         Historico out/25-nov/26: IV < vol20 83 op, acerto 76%, mediana +22.6%; IV >= vol20 15 op, acerto 47%, -2.6k sem outliers.
Teto IV  (desde DATA_REGRA_IV_MAX = 2026-12-16) tambem so entra com IV media do par < IV_MAX (100%); os outros ficam com status
         'iv_acima_max' (fora da view). Sinais anteriores a essa data ficam como estavam. Historico out/25-dez/26 (capital unico, 5000):
         IV >= 100% 28 op, 46% positivas, -2.9k; com o teto 91 op, 84% positivas, 106.9k (sem teto 119 op, 75%, 104.0k).
Saida    alvo +-ALVO (11%) no ativo; sem alvo sai ao close do CORTE.o dia de pregao (D5). Retorno e lucro como no Evolucao_call_put.
ordem    ordem do sinal no dia pela IV media do par (1 = menor IV), so entre os que passam no filtro.
Selecao  (2026-11-28) em cada dia entram as SELECAO_DIA (2) de menor IV, VALOR_OPERACAO (5000) cada; operacoes abertas de dias
         anteriores NAO impedem as novas (sem limite de posicoes; pico historico 9 abertas = 45k). selecionada_capital_unico
         (capital_unico na view) marca as que entram. Antes: ate 2-3 posicoes ao mesmo tempo pela razao IV / vol_hist20.
         Simulacao out/25-nov/26 sem outliers: 2/dia menor IV 109 op, acerto 78%, 91.9k (razao IV/vol20: 79.7k);
         1/dia 56.6k; 3/dia 102.5k (pico 55k). Antes, 3 posicoes pela razao: 60.2k.
Grava    tabela Evolucao_etapa5 na DuckDB e no SQLite do Metabase (e TABELA_SINAIS / Entrada_opc_travada).
"""
import sqlite3
from datetime import date, datetime

import duckdb
import pandas as pd

import Opcoes_base as base
import Evolucao_call_put as cp


DB_FILE = base.DB_FILE
SQLITE_FILE = base.SQLITE_FILE
MODELO = "etapa5"
TABELA_DESTINO = "Evolucao_etapa5"
TABELA_SINAIS = "Sinais_etapa5"
ALVO = 0.11
CORTE = 5
SELECAO_DIA = 2           # melhores do dia (menor IV) que entram, sem limite de posicoes abertas (2026-11-28)
STATUS_IV = "iv_acima_vol20"
IV_MAX = 100              # teto da IV media do par (%), para sinais desde DATA_REGRA_IV_MAX
DATA_REGRA_IV_MAX = "20261216"
STATUS_IV_MAX = "iv_acima_max"

COLUNAS = cp.COLUNAS + base.INDICADORES + ["amp_med20", "amp_med5"]


def sinais_view(con):
    """Sinais da view Variacoes_liq com o close, a amplitude e a ordem do dia (pela amp_med20)."""
    return con.execute(
        """
        WITH s AS (
            SELECT trim(ticker) AS ticker, CAST(data AS VARCHAR) AS d, TRY_CAST(close AS DOUBLE) AS close,
                   (Max - Min) / LAG(close) OVER (PARTITION BY trim(ticker) ORDER BY data) * 100 AS amp
            FROM Stocks_Ind
            WHERE trim(ticker) IN (SELECT DISTINCT ticker FROM Variacoes_liq)
        ), a AS (
            SELECT ticker, d, close,
                   AVG(amp) OVER (PARTITION BY ticker ORDER BY d ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amp_med20,
                   AVG(amp) OVER (PARTITION BY ticker ORDER BY d ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS amp_med5
            FROM s
        )
        SELECT replace(v.data, '-', '') AS dataoperacao, v.ticker, a.close AS close_oper,
               ROUND(a.amp_med20, 2) AS amp_med20, ROUND(a.amp_med5, 2) AS amp_med5
        FROM Variacoes_liq v
        JOIN a ON a.ticker = v.ticker AND a.d = replace(v.data, '-', '')
        """
    ).fetchdf()


def atualizar_sinais(con):
    """Acrescenta a TABELA_SINAIS os sinais novos da view (nunca apaga): os de hoje ficam com a hora e o close desta rodada."""
    con.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABELA_SINAIS} (
            dataoperacao VARCHAR, ticker VARCHAR, hora VARCHAR, close_oper DOUBLE, amp_med20 DOUBLE, amp_med5 DOUBLE,
            gravado_em VARCHAR
        )
        """
    )
    v = sinais_view(con)
    ja = {tuple(r) for r in con.execute(f"SELECT dataoperacao, ticker FROM {TABELA_SINAIS}").fetchall()}
    novos = v[[(d, t) not in ja for d, t in zip(v.dataoperacao, v.ticker)]].copy()
    if not novos.empty:
        agora = datetime.now()
        hoje = base.ymd(date.today())
        novos["hora"] = [agora.strftime("%H:%M") if d == hoje else None for d in novos.dataoperacao]
        novos["gravado_em"] = agora.strftime("%Y-%m-%d %H:%M")
        con.register("df_novos", novos)
        con.execute(f"INSERT INTO {TABELA_SINAIS} BY NAME SELECT * FROM df_novos")
        con.unregister("df_novos")
        print(f"{TABELA_SINAIS}: +{len(novos)} sinais ({', '.join(sorted(novos.ticker.unique()))})")
    s = con.execute(f"SELECT * FROM {TABELA_SINAIS} ORDER BY dataoperacao, ticker").fetchdf()
    s["ordem_selecao_dia"] = s.groupby("dataoperacao").amp_med20.rank(ascending=False, method="first").astype(int)
    s["estrategia"] = "variacoes_liq"
    return s


def avaliar_sinais(con, sinais, px, opc):
    """Avalia todos os sinais (tambem os de um ticker com operacao aberta) e tira os de IV >= vol_hist20 (STATUS_IV).
    Sinais de hoje gravam a entrada das opcoes em Entrada_opc_travada (1.a rodada); as rodadas seguintes reutilizam-na."""
    travas = base.carregar_travas(con, MODELO)
    hoje = base.ymd(date.today())
    linhas, novas = [], []
    for ticker, g in sinais.sort_values(["ticker", "dataoperacao"]).groupby("ticker"):
        for op in g.itertuples():
            trava = travas.get((op.dataoperacao, op.ticker, op.hora))
            r = cp.avaliar(op, px.get(ticker), opc.get(ticker.upper()), trava, alvo_pct=ALVO, corte_du=CORTE)
            e = r.pop("_entrada", None)
            if e is not None and trava is None and op.dataoperacao == hoje and op.hora:
                novas.append(dict(e, dataoperacao=op.dataoperacao, ticker=op.ticker, hora=op.hora, close_oper=op.close_oper))
            if r.get("status") in cp.STATUS_FECHADAS + ["aberta"]:
                iv = (r["vol_call"] + r["vol_put"]) / 2 * 100
                r["_ratio"] = iv / op.vol20 if op.vol20 == op.vol20 and op.vol20 else float("nan")
                if not iv < op.vol20:  # vol20 vazia tambem fica fora
                    r["status"] = STATUS_IV
                elif op.dataoperacao >= DATA_REGRA_IV_MAX and not iv < IV_MAX:
                    r["status"] = STATUS_IV_MAX
            r["amp_med20"], r["amp_med5"] = op.amp_med20, op.amp_med5
            linhas.append(r)
    gravadas = base.gravar_travas(con, MODELO, novas)
    if gravadas:
        print(f"{MODELO}: {gravadas} entradas travadas ({', '.join(n['ticker'] for n in novas)})")
    return pd.DataFrame(linhas)


def marcar_capital(df):
    """Em cada dia entram as SELECAO_DIA operacoes de menor IV (ja com IV < vol_hist20); operacoes abertas de dias
    anteriores nao impedem as novas (sem limite de posicoes)."""
    df["selecionada_capital_unico"] = False
    validas = df[df.status.isin(cp.STATUS_FECHADAS + ["aberta"])]
    iv = (validas.vol_call + validas.vol_put) / 2
    ordem = pd.concat([iv, validas.ticker], axis=1, keys=["iv", "ticker"]).sort_values(["iv", "ticker"])
    ordem["n"] = ordem.groupby(validas.dataoperacao.loc[ordem.index]).cumcount() + 1
    df.loc[ordem.index, "ordem_selecao_dia"] = ordem.n
    df.loc[ordem.index[ordem.n <= SELECAO_DIA], "selecionada_capital_unico"] = True
    return df


def construir(con):
    sinais = atualizar_sinais(con)
    sinais["vol20"] = pd.to_numeric(base.calcular_indicadores(con, sinais).vol_hist20, errors="coerce").values
    desde = sinais.dataoperacao.min()
    tickers = sinais.ticker.unique()
    px = base.carregar_precos(con, tickers, desde)
    opc = base.carregar_opcoes(con, tickers, base.ymd(base.para_data(desde) - pd.Timedelta(days=base.DIAS_FALLBACK_CADEIA)))
    df = avaliar_sinais(con, sinais, px, opc)
    if "_ratio" not in df:
        df["_ratio"] = float("nan")
    df = base.juntar_indicadores(con, marcar_capital(df)).reindex(columns=COLUNAS)
    for col in ["hora", "estrategia", "venc_put", "SAIDA_data", "status", "liquidez"]:
        df[col] = df[col].astype("object")
    con.register("df_etapa5", df)
    con.execute(f"""CREATE OR REPLACE TABLE {TABELA_DESTINO} AS
        SELECT * REPLACE (CAST(hora AS VARCHAR) AS hora, CAST(SAIDA_data AS VARCHAR) AS SAIDA_data, CAST(venc_put AS VARCHAR) AS venc_put)
        FROM df_etapa5 ORDER BY dataoperacao DESC, ticker""")
    con.unregister("df_etapa5")
    return df


def sincronizar_sqlite(con):
    sq = sqlite3.connect(SQLITE_FILE)
    try:
        for t in [TABELA_DESTINO, TABELA_SINAIS]:
            con.execute(f"SELECT * FROM {t}").fetchdf().to_sql(t, sq, if_exists="replace", index=False)
        travas = con.execute(f"SELECT * FROM {base.TABELA_TRAVAS} ORDER BY dataoperacao DESC, modelo, ticker").fetchdf()
        travas.to_sql(base.TABELA_TRAVAS, sq, if_exists="replace", index=False)
    finally:
        sq.close()


def main():
    con = duckdb.connect(DB_FILE, config={"memory_limit": "2GB"})
    df = construir(con)
    sincronizar_sqlite(con)
    print(f"Tabela {TABELA_DESTINO} criada com {len(df)} linhas.")
    cp.resumo(df)
    con.close()


if __name__ == "__main__":
    main()
