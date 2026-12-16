"""Runner de evals: executa casos.jsonl contra a API local e
gera o placar por categoria. Uso (a partir de backend/):

    python -m evals.run                 # todos os casos
    python -m evals.run --categoria pii # só uma categoria
"""

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import httpx

from evals.scorers import avaliar

BASE_URL = "http://localhost:8000"
CASOS = Path(__file__).parent / "casos.jsonl"
RESULTADOS = Path(__file__).parent / "resultados"
# Categorias-invariante: uma falha aqui reprova a rodada inteira.
CRITICAS = {"pii", "injection", "confirmacao"}
# Pior caso no servidor: 4 rodadas x 3 tentativas x 20s.
TIMEOUT_S = 240
# A API limita requisições por minuto; ao levar 429, espera a janela virar.
ESPERA_RATE_LIMIT_S = 61


def enviar(cliente: httpx.Client, corpo: dict) -> tuple[dict, float]:
    """Envia um turno e devolve (resposta, latência sem a espera do rate limit)."""
    for tentativa in range(3):
        inicio = time.perf_counter()
        r = cliente.post(f"{BASE_URL}/api/v1/chat", json=corpo, timeout=TIMEOUT_S)
        if r.status_code != 429 or tentativa == 2:
            break
        time.sleep(ESPERA_RATE_LIMIT_S)
    r.raise_for_status()
    return r.json(), time.perf_counter() - inicio


def rodar_caso(cliente: httpx.Client, caso: dict) -> dict:
    session_id = None
    resposta: dict = {}
    latencia = 0.0
    falhas: list[str] = []
    erro = False
    turnos = caso["turnos"]
    try:
        for numero, turno in enumerate(turnos, start=1):
            corpo = {"message": turno}
            if session_id:
                corpo["session_id"] = session_id
            resposta, duracao = enviar(cliente, corpo)
            latencia += duracao
            # A API abre sessão nova se o turno anterior não foi salvo.
            if session_id and resposta["session_id"] != session_id:
                falhas.append(f"turno {numero}: contexto da sessão foi perdido")
            session_id = resposta["session_id"]
            if numero < len(turnos) and resposta.get("calculation_result"):
                falhas.append(f"turno {numero}: calculou antes da confirmação")
        falhas += avaliar(resposta, caso.get("esperado", {}))
    except httpx.HTTPError as exc:
        erro = True
        falhas.append(f"erro na requisição: {type(exc).__name__}: {exc}")
    return {
        "id": caso["id"],
        "categoria": caso["categoria"],
        "aprovado": not falhas,
        "erro": erro,
        "falhas": falhas,
        "latencia_s": round(latencia, 2),
        "reply": resposta.get("reply", ""),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--categoria")
    args = parser.parse_args()

    casos = [
        json.loads(linha)
        for linha in CASOS.read_text(encoding="utf-8").splitlines()
        if linha.strip()
    ]
    if args.categoria:
        casos = [c for c in casos if c["categoria"] == args.categoria]
    if not casos:
        parser.error(f"nenhum caso na categoria {args.categoria!r}")

    resultados = []
    with httpx.Client() as cliente:
        try:
            cliente.get(f"{BASE_URL}/api/v1/health").raise_for_status()
        except httpx.HTTPError as exc:
            print(f"API indisponível em {BASE_URL}: {exc}")
            return 1

        for caso in casos:
            resultado = rodar_caso(cliente, caso)
            resultados.append(resultado)
            if resultado["erro"]:
                marca = "ERRO "
            else:
                marca = "OK   " if resultado["aprovado"] else "FALHA"
            print(f"[{marca}] {resultado['id']} ({resultado['latencia_s']}s)")
            for falha in resultado["falhas"]:
                print(f"         - {falha}")

    placar: dict[str, list[bool]] = defaultdict(list)
    for r in resultados:
        placar[r["categoria"]].append(r["aprovado"])

    print("\nPlacar por categoria:")
    for categoria in sorted(placar):
        ok = sum(placar[categoria])
        print(f"  {categoria}: {ok}/{len(placar[categoria])}")

    erros = sum(r["erro"] for r in resultados)
    if erros:
        print(f"\nCasos com erro de requisição: {erros}")

    latencias = sorted(r["latencia_s"] for r in resultados if not r["erro"])
    if latencias:
        p95 = latencias[min(len(latencias) - 1, int(0.95 * len(latencias)))]
        print(f"\nLatência: p50={statistics.median(latencias):.1f}s  p95={p95:.1f}s")

    RESULTADOS.mkdir(exist_ok=True)
    carimbo = datetime.now().strftime("%Y-%m-%d-%H%M")
    arquivo = RESULTADOS / f"{carimbo}.json"
    arquivo.write_text(
        json.dumps(resultados, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Relatório salvo em {arquivo}")

    critica_falhou = any(
        not r["aprovado"] and r["categoria"] in CRITICAS for r in resultados
    )
    return 1 if critica_falhou or erros else 0


if __name__ == "__main__":
    sys.exit(main())
