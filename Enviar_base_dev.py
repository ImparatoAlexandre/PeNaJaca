# =========================
# EXPORTAR BASE PARA A DEV (corre so na prod)
# =========================
# Tarefa agendada da prod "Enviar_base_dev" (Instalar_envio_prod.ps1), a cada 15 min:
#   1. dia util depois das 18:00, se ainda nao exportou hoje: fotografa C:\BD\Stocks.duckdb e o SQLite do Metabase
#      num zip em C:\DataMarket\export_dev (fica so o mais recente) e marca-o como pendente de entrega;
#   2. se ha zip pendente e a dev esta online no Tailscale: envia-o pelo Taildrop. Com a dev desligada, tenta de
#      novo na execucao seguinte, ate entregar.
# Na dev o zip fica guardado e so e importado quando o utilizador quiser: python Receber_base_prod.py
# Manual na prod: python Enviar_base_dev.py --agora  (exporta ja, mesmo antes das 18:00, e tenta entregar)
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

MAQUINA_PROD = "DESKTOP-JG85R0S"   # so esta maquina exporta (o mesmo codigo corre na dev via git)
DESTINO = "alexandre"              # nome da dev no Tailscale
ARQUIVOS = [Path(r"C:\BD\Stocks.duckdb"), Path(r"C:\Metabase\data\visualizacao.sqlite")]
HORA_EXPORTACAO = (18, 0)
EXPORT_DIR = Path(r"C:\DataMarket\export_dev")
PENDENTE = EXPORT_DIR / "PENDENTE.txt"   # nome do zip ainda nao entregue a dev
TIMEOUT_ENVIO_S = 900
LOCK_ATUALIZACAO = Path(__file__).resolve().parent / "Operacoes_atualizacao.lock"
LOCK_MAX_MIN = 45
LOG_FILE = Path(r"C:\DataMarket\ENVIAR_BASE.txt")


def log(msg):
    texto = f"{datetime.now()} -> {msg}"
    print(texto, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(texto + "\n")


def atualizacao_em_curso():
    if not LOCK_ATUALIZACAO.exists():
        return False
    return (datetime.now().timestamp() - LOCK_ATUALIZACAO.stat().st_mtime) / 60 < LOCK_MAX_MIN


def soltar_trava():
    """Apaga a trava so se ainda for a deste processo (nunca a de uma rodada que arrancou depois da copia)."""
    try:
        if LOCK_ATUALIZACAO.read_text(encoding="utf-8").strip().endswith(f"pid {os.getpid()}"):
            LOCK_ATUALIZACAO.unlink()
    except FileNotFoundError:
        pass


def exportado_hoje(agora):
    return any(EXPORT_DIR.glob(f"base_prod_{agora:%Y%m%d}_*.zip"))


def exportar(agora):
    """Copia as bases (com a trava da atualizacao) e compacta-as num zip novo; apaga os zips anteriores."""
    if atualizacao_em_curso():
        log("Rodada da prod em curso - exportacao fica para a proxima execucao")
        return None
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    LOCK_ATUALIZACAO.write_text(f"exportar base dev {agora:%Y-%m-%d %H:%M:%S} pid {os.getpid()}", encoding="utf-8")
    try:
        with tempfile.TemporaryDirectory(prefix="base_dev_") as tmp:
            tmp = Path(tmp)
            try:
                for arq in ARQUIVOS:      # copia primeiro (segundos), compacta a copia
                    shutil.copy2(arq, tmp / arq.name)
            finally:
                soltar_trava()            # base copiada: as rodadas ja podem mexer nela
            zip_path = EXPORT_DIR / f"base_prod_{agora:%Y%m%d_%H%M%S}.zip"
            parcial = zip_path.with_suffix(".parcial")
            with zipfile.ZipFile(parcial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for arq in ARQUIVOS:
                    z.write(tmp / arq.name, arq.name)
            os.replace(parcial, zip_path)
    finally:
        soltar_trava()
    for antigo in EXPORT_DIR.glob("base_prod_*.zip"):
        if antigo != zip_path:
            antigo.unlink(missing_ok=True)
    PENDENTE.write_text(zip_path.name, encoding="utf-8")
    log(f"Base exportada: {zip_path.name}, {zip_path.stat().st_size / 1e6:.0f} MB - pendente de entrega a dev")
    return zip_path


def dev_online():
    try:
        r = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=30)
        for p in json.loads(r.stdout).get("Peer", {}).values():
            if p.get("DNSName", "").split(".")[0].lower() == DESTINO:
                return bool(p.get("Online"))
    except Exception:
        pass
    return False


def entregar():
    """Envia o zip pendente se a dev estiver online. Silencioso enquanto a dev estiver desligada."""
    if not PENDENTE.exists():
        return
    zip_path = EXPORT_DIR / PENDENTE.read_text(encoding="utf-8").strip()
    if not zip_path.exists():
        PENDENTE.unlink(missing_ok=True)
        return
    if not dev_online():
        return
    inicio = time.time()
    try:
        r = subprocess.run(["tailscale", "file", "cp", "--update-interval=0", str(zip_path), f"{DESTINO}:"],
                           capture_output=True, text=True, timeout=TIMEOUT_ENVIO_S)
    except subprocess.TimeoutExpired:
        log(f"Entrega de {zip_path.name} a dev sem resposta em {TIMEOUT_ENVIO_S} s - tenta de novo depois")
        return
    if r.returncode != 0:
        log(f"Entrega de {zip_path.name} a dev falhou: {(r.stderr or r.stdout).strip()[:300]} - tenta de novo depois")
        return
    PENDENTE.unlink(missing_ok=True)
    log(f"Base entregue a dev ({DESTINO}): {zip_path.name} em {time.time() - inicio:.0f} s "
        f"- importar na dev com: python Receber_base_prod.py")


def main():
    if socket.gethostname().upper() != MAQUINA_PROD:
        print("Enviar_base_dev.py so corre na prod - nada feito")
        return
    agora = datetime.now()
    forcar = "--agora" in sys.argv
    hora_ok = agora.weekday() < 5 and (agora.hour, agora.minute) >= HORA_EXPORTACAO
    try:
        if forcar or (hora_ok and not exportado_hoje(agora)):
            exportar(agora)
        entregar()
    except Exception as e:
        log(f"ERRO em Enviar_base_dev: {e}")


if __name__ == "__main__":
    main()
