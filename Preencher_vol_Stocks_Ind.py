# =========================
# PREENCHE AS COLUNAS DE VOLATILIDADE EM TODO O HISTORICO DA STOCKS_IND (corre uma vez em cada base)
# =========================
# python Preencher_vol_Stocks_Ind.py
# O Atualizar_Stocks_Ind so recalcula os ultimos 5 pregoes; este script calcula Opcoes_base.COLUNAS_VOL (vol10, vol20,
# vol40, Z60_vol20, vol10_40, vol20_40, cruz_vol10_40, cruz_vol20_40, mov_esperado_D5) para todas as linhas, a partir
# dos closes ja gravados, com a mesma funcao (Opcoes_base.colunas_vol). Depois regrava a Stocks_Ind inteira no SQLite.
# Pode correr de novo sem problema (recalcula tudo). Nao corre durante uma rodada do Operacoes_atualizacao.
import os
import sqlite3
from datetime import datetime

import duckdb
import pandas as pd

from Opcoes_base import COLUNAS_VOL, DB_FILE, SQLITE_FILE, colunas_vol
from Operacoes_atualizacao import LOCK_FILE, LOCK_MAX_MIN, processo_vivo

LOG_FILE = r"C:\DataMarket\FINAL_STATUS.txt"


def log(msg):
    texto = f"{datetime.now()} -> Preencher_vol_Stocks_Ind: {msg}"
    print(texto, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(texto + "\n")


def rodada_em_curso():
    if not LOCK_FILE.exists():
        return False
    texto = LOCK_FILE.read_text(encoding="utf-8").strip()
    idade_min = (datetime.now().timestamp() - LOCK_FILE.stat().st_mtime) / 60
    pid = texto.split("pid ")[-1] if "pid " in texto else None
    return idade_min < LOCK_MAX_MIN and not (pid and not processo_vivo(pid))


def main():
    if rodada_em_curso():
        log("rodada do Operacoes_atualizacao em curso - nada feito, tente depois")
        return
    LOCK_FILE.write_text(f"preencher vol {datetime.now():%Y-%m-%d %H:%M:%S} pid {os.getpid()}", encoding="utf-8")
    try:
        con = duckdb.connect(DB_FILE, config={"memory_limit": "2GB"})
        try:
            for col in COLUNAS_VOL:
                con.execute(f'ALTER TABLE Stocks_Ind ADD COLUMN IF NOT EXISTS "{col}" DOUBLE')
            base = con.execute(
                "SELECT Stock_ID, ticker, CAST(data AS VARCHAR) AS d, close FROM Stocks_Ind ORDER BY ticker, d"
            ).fetchdf()
            # um close por ticker e dia (a ultima linha, como o Atualizar_Stocks_Ind); a vol de cada dia vale para todas as linhas dele
            unicos = base.drop_duplicates(["ticker", "d"], keep="last").reset_index(drop=True)
            partes = [colunas_vol(g["close"]) for _, g in unicos.groupby("ticker", sort=False)]
            unicos = unicos.join(pd.concat(partes))
            calc = base[["Stock_ID", "ticker", "d"]].merge(unicos[["ticker", "d"] + COLUNAS_VOL], on=["ticker", "d"], how="left")
            calc = calc.drop(columns=["ticker", "d"]).drop_duplicates("Stock_ID", keep="last")
            con.register("calc_vol", calc)
            sets = ", ".join(f'"{c}" = calc_vol."{c}"' for c in COLUNAS_VOL)
            con.execute("BEGIN")
            con.execute(f"UPDATE Stocks_Ind SET {sets} FROM calc_vol WHERE Stocks_Ind.Stock_ID = calc_vol.Stock_ID")
            con.execute("COMMIT")
            resumo = con.execute(
                "SELECT count(*), count(vol20), count(Z60_vol20), sum(cruz_vol10_40), sum(cruz_vol20_40) FROM Stocks_Ind"
            ).fetchone()
            todas = con.execute("SELECT * FROM Stocks_Ind ORDER BY ticker, CAST(data AS VARCHAR)").fetchdf()
        finally:
            con.close()
        log(f"DuckDB: {resumo[0]} linhas, vol20 em {resumo[1]}, Z60_vol20 em {resumo[2]}, "
            f"cruzamentos vol10_40 {int(resumo[3] or 0)} / vol20_40 {int(resumo[4] or 0)}")

        # SQLite (Metabase): tabela inteira, como o Operacoes_atualizacao faz quando as colunas mudam
        sq = sqlite3.connect(SQLITE_FILE)
        try:
            todas.to_sql("Stocks_Ind", sq, if_exists="replace", index=False)
            sq.commit()
        finally:
            sq.close()
        log(f"SQLite: Stocks_Ind regravada ({len(todas)} linhas)")
    finally:
        LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
