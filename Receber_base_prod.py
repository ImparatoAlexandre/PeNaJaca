# =========================
# IMPORTAR BASE DA PROD (corre so na dev, quando o utilizador quiser)
# =========================
# Na dev:  python Receber_base_prod.py
# A prod exporta a base 1x por dia (depois das 18:00) e entrega-a a dev pelo Taildrop quando a dev esta online;
# o zip fica a espera na caixa do Taildrop (ou em Downloads) ate este comando. Usa o zip mais recente, valida as
# bases e troca C:\BD\Stocks.duckdb e C:\Metabase\data\visualizacao.sqlite (Metabase parado durante a troca, se estiver ligado).
# Se a atualizacao da dev estiver a correr, espera ate 30 min que acabe.
import os
import shutil
import socket
import sqlite3
import subprocess
import time
import zipfile
from datetime import datetime
from pathlib import Path

import duckdb

MAQUINA_PROD = "DESKTOP-JG85R0S"   # nunca corre na prod (nao sobrescreve a base de producao)
BASE_DIR = Path(__file__).resolve().parent
LOCK_ATUALIZACAO = BASE_DIR / "Operacoes_atualizacao.lock"
LOCK_MAX_MIN = 45
ESPERA_MAX_MIN = 30
CAIXA = Path(r"C:\DataMarket\base_prod_recebida")   # onde o Taildrop entrega os zips
DOWNLOADS = Path.home() / "Downloads"               # o Tailscale do Windows pode guardar aqui por conta propria
BACKUP_DIR = Path(r"C:\BD\backup_antes_prod")       # so a ultima base da dev antes da troca
LOG_FILE = Path(r"C:\DataMarket\RECEBER_BASE.txt")
IMAGEM_METABASE = "metabase/metabase"   # o container e achado pela imagem (prod: "metabase", dev: "metabase-antigo")
DESTINOS = {"Stocks.duckdb": Path(r"C:\BD\Stocks.duckdb"),
            "visualizacao.sqlite": Path(r"C:\Metabase\data\visualizacao.sqlite")}


def log(msg):
    texto = f"{datetime.now()} -> {msg}"
    print(texto, flush=True)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(texto + "\n")


def atualizacao_em_curso():
    if not LOCK_ATUALIZACAO.exists():
        return False
    idade_min = (datetime.now().timestamp() - LOCK_ATUALIZACAO.stat().st_mtime) / 60
    return idade_min < LOCK_MAX_MIN


def buscar_zips():
    """Tira do Taildrop o que chegou e devolve os zips da prod, do mais recente para o mais antigo."""
    CAIXA.mkdir(parents=True, exist_ok=True)
    subprocess.run(["tailscale", "file", "get", "--conflict=overwrite", str(CAIXA)],
                   capture_output=True, text=True, timeout=600)
    for z in DOWNLOADS.glob("base_prod_*.zip"):
        shutil.move(str(z), CAIXA / z.name)
    return sorted(CAIXA.glob("base_prod_*.zip"), key=lambda p: p.name, reverse=True)


def validar(pasta):
    """Abre as duas bases extraidas; devolve um resumo ou levanta excecao se alguma estiver estragada."""
    con = duckdb.connect(str(pasta / "Stocks.duckdb"), read_only=True)
    try:
        data_duck, n_duck = con.execute("SELECT max(data), count(*) FROM Stocks_Ind").fetchone()
    finally:
        con.close()
    con = sqlite3.connect(str(pasta / "visualizacao.sqlite"))
    try:
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("visualizacao.sqlite falhou no quick_check")
        data_sql = con.execute("SELECT max(data) FROM Stocks_Ind").fetchone()[0]
    finally:
        con.close()
    return f"Stocks_Ind ate {data_duck} ({n_duck} linhas), SQLite ate {data_sql}"


def parar_metabase():
    """Para o container do Metabase que estiver a correr; devolve o nome dele (None se nao havia nenhum a correr)."""
    try:
        r = subprocess.run(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}"],
                           capture_output=True, text=True, timeout=60)
    except Exception as e:
        log(f"Aviso: docker indisponivel ({e}) - troca sem parar o Metabase")
        return None
    if r.returncode != 0:
        log("Aviso: Docker desligado - troca sem parar o Metabase")
        return None
    nomes = [n for n, img in (l.split("\t", 1) for l in r.stdout.splitlines() if "\t" in l)
             if img.startswith(IMAGEM_METABASE)]
    if not nomes:
        return None   # Metabase parado: nada a parar nem a voltar a ligar
    r = subprocess.run(["docker", "stop", nomes[0]], capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        log(f"Aviso: docker stop {nomes[0]} falhou: {(r.stderr or r.stdout).strip()[:200]}")
        return None
    return nomes[0]


def ligar_metabase(nome):
    if not nome:
        return
    try:
        r = subprocess.run(["docker", "start", nome], capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            log(f"Aviso: docker start {nome} falhou: {(r.stderr or r.stdout).strip()[:200]} - ligar o Metabase a mao")
    except Exception as e:
        log(f"Aviso: docker start {nome} nao executado: {e} - ligar o Metabase a mao")


def instalar(zip_path):
    pasta = CAIXA / "extraido"
    shutil.rmtree(pasta, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(pasta)
    faltam = [n for n in DESTINOS if not (pasta / n).exists()]
    if faltam:
        raise RuntimeError(f"zip sem {faltam}")
    resumo = validar(pasta)

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    metabase = parar_metabase()   # so volta a ligar o que estava ligado
    try:
        for nome, destino in DESTINOS.items():
            if destino.exists():
                shutil.copy2(destino, BACKUP_DIR / nome)
            wal = destino.with_name(destino.name + ".wal")   # WAL da base antiga da dev nao serve a nova
            if wal.exists():
                wal.unlink()
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_name(destino.name + ".novo")
            shutil.copy2(pasta / nome, tmp)
            os.replace(tmp, destino)
    finally:
        ligar_metabase(metabase)
        shutil.rmtree(pasta, ignore_errors=True)
    return resumo


def main():
    if socket.gethostname().upper() == MAQUINA_PROD:
        log("Receber_base_prod.py nao corre na prod - nada feito")
        return
    zips = buscar_zips()
    if not zips:
        log("Nenhuma base da prod recebida ainda (a prod exporta depois das 18:00 e entrega com a dev online)")
        return
    limite = time.time() + ESPERA_MAX_MIN * 60
    while atualizacao_em_curso():   # rodada da dev a correr: espera que acabe
        if time.time() > limite:
            log(f"Atualizacao da dev em curso ha mais de {ESPERA_MAX_MIN} min - importacao nao feita, tente depois")
            return
        print("Atualizacao da dev em curso - a espera que acabe...", flush=True)
        time.sleep(60)
    mais_recente, antigos = zips[0], zips[1:]
    for z in antigos:   # versoes ultrapassadas pela mais recente
        z.unlink(missing_ok=True)
    # trava da atualizacao durante a troca: uma rodada da dev que arranque agora espera (adquirir_trava ve o pid vivo)
    LOCK_ATUALIZACAO.write_text(f"receber base prod {datetime.now():%Y-%m-%d %H:%M:%S} pid {os.getpid()}",
                                encoding="utf-8")
    try:
        resumo = instalar(mais_recente)
        mais_recente.unlink(missing_ok=True)
        log(f"Base da prod instalada ({mais_recente.name}): {resumo}")
    except Exception as e:
        log(f"ERRO ao instalar {mais_recente.name}: {e} - bases da dev mantidas")
        destino_erro = CAIXA / "com_erro"
        destino_erro.mkdir(exist_ok=True)
        shutil.move(str(mais_recente), destino_erro / mais_recente.name)
    finally:
        LOCK_ATUALIZACAO.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
