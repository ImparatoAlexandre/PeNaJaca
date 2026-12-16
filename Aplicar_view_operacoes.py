# =========================
# RECRIA A VIEW Evolucao_put_operacoes (DuckDB e SQLite do Metabase) a partir de Evolucao_put_operacoes_view.sql
# =========================
# python Aplicar_view_operacoes.py
# A view lista as colunas uma a uma: depois de acrescentar colunas aos modelos (Opcoes_base.INDICADORES), correr isto
# depois de uma rodada do Operacoes_atualizacao (as tabelas dos modelos so ganham as colunas quando os modelos correm).
# Em cada base so aplica se as tabelas dos modelos ja tiverem todas as colunas que a view usa; senao avisa e nao mexe.
import sqlite3
from pathlib import Path

import duckdb

from Opcoes_base import DB_FILE, INDICADORES, SQLITE_FILE

SQL_FILE = Path(__file__).resolve().parent / "Evolucao_put_operacoes_view.sql"
TABELAS = ["Evolucao_call_put", "Evolucao_vol_call_put", "Evolucao_etapa3", "Evolucao_etapa13", "Evolucao_etapa5"]


def faltam(colunas_de):
    out = []
    for t in TABELAS:
        cols = colunas_de(t)
        if not cols:
            out.append(f"{t} (tabela nao existe)")
            continue
        sem = [c for c in INDICADORES if c not in cols]
        if sem:
            out.append(f"{t} sem {sem}")
    return out


def main():
    sql = SQL_FILE.read_text(encoding="utf-8")

    con = duckdb.connect(DB_FILE, config={"memory_limit": "2GB"})
    try:
        f = faltam(lambda t: {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?", [t]).fetchall()})
        if f:
            print("DuckDB: view NAO aplicada - correr antes uma rodada do Operacoes_atualizacao:\n  " + "\n  ".join(f))
        else:
            con.execute(sql)
            n = con.execute("SELECT count(*) FROM Evolucao_put_operacoes").fetchone()[0]
            print(f"DuckDB: view Evolucao_put_operacoes recriada ({n} linhas)")
    finally:
        con.close()

    sq = sqlite3.connect(SQLITE_FILE)
    try:
        f = faltam(lambda t: {r[1] for r in sq.execute(f"PRAGMA table_info('{t}')").fetchall()})
        if f:
            print("SQLite: view NAO aplicada - correr antes uma rodada do Operacoes_atualizacao:\n  " + "\n  ".join(f))
        else:
            sq.executescript(sql)
            n = sq.execute("SELECT count(*) FROM Evolucao_put_operacoes").fetchone()[0]
            print(f"SQLite: view Evolucao_put_operacoes recriada ({n} linhas)")
    finally:
        sq.close()


if __name__ == "__main__":
    main()
