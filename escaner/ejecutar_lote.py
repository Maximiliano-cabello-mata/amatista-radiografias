"""Radiografía de modelos CC0 de Poly Haven en un runner Linux de GitHub Actions.

Subcomandos:
  planear  --partes N [--limite M]   -> imprime una matriz JSON con N partes de IDs pendientes
  lote     --ids a,b,c --blender RUTA --salida DIR
           -> por cada ID: descarga el .blend 1k con sus texturas (MD5 verificado), ejecuta
              escaner_blend.py en Blender headless y deja DIR/<id>/{ficha.json, miniaturas, procedencia.json}

Solo usa la biblioteca estándar de Python. Respeta la API de Poly Haven con un User-Agent propio y
descargas secuenciales por runner.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.polyhaven.com"
UA = {"User-Agent": "Amatista-Radiografias/1.0 (+https://github.com/Maximiliano-cabello-mata/amatista-radiografias)"}
AQUI = Path(__file__).resolve().parent
ESCANER = AQUI / "escaner_blend.py"
MAX_BYTES = 150_000_000          # tope por modelo (blend + texturas 1k)
TIEMPO_BLENDER_S = 600


def _get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    for intento in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if intento == 2:
                raise
            time.sleep(3 * (intento + 1))
    raise RuntimeError("inalcanzable")


def _json(url: str):
    return json.loads(_get(url).decode("utf-8"))


def planear(partes: int, limite: int) -> None:
    hechos = set()
    for nombre in ("hechos.txt", "excluir.txt"):        # ya radiografiados + excluidos a propósito
        ruta = AQUI.parent / nombre
        if ruta.exists():
            hechos |= {l.split("#")[0].strip() for l in ruta.read_text(encoding="utf-8-sig").splitlines() if l.split("#")[0].strip()}
    catalogo = _json(f"{API}/assets?t=models")
    pendientes = sorted((a for a in catalogo if a not in hechos), key=lambda a: -int(catalogo[a].get("download_count") or 0))
    if limite:
        pendientes = pendientes[:limite]
    partes = max(1, min(partes, len(pendientes) or 1))
    grupos = [pendientes[i::partes] for i in range(partes)]
    matriz = {"include": [{"parte": i, "ids": ",".join(g)} for i, g in enumerate(grupos) if g]}
    print(json.dumps(matriz, separators=(",", ":")))   # compacto: sin ": " que YAML confunda
    print(f"pendientes={len(pendientes)} partes={len(matriz['include'])}", file=sys.stderr)


def _descargar(aid: str, carpeta: Path) -> dict:
    meta = _json(f"{API}/info/{aid}")
    archivos = _json(f"{API}/files/{aid}")
    rama = archivos.get("blend") or {}
    res = "1k" if "1k" in rama else next(iter(rama), "")
    if not res:
        raise RuntimeError("sin .blend")
    blend = rama[res]["blend"]
    piezas = [(blend["url"].rsplit("/", 1)[-1], blend)] + list((blend.get("include") or {}).items())
    total = sum(int(p.get("size") or 0) for _, p in piezas)
    if total > MAX_BYTES:
        raise RuntimeError(f"demasiado grande: {total / 1e6:.0f} MB")
    for rel, info in piezas:
        destino = carpeta / rel
        destino.parent.mkdir(parents=True, exist_ok=True)
        datos = _get(info["url"], timeout=120)
        if info.get("md5") and hashlib.md5(datos).hexdigest() != info["md5"]:
            raise RuntimeError(f"MD5 distinto en {rel}")
        destino.write_bytes(datos)
    return {
        "fuente": "polyhaven", "id": aid, "nombre": meta.get("name") or aid, "licencia": "CC0-1.0",
        "url": f"https://polyhaven.com/a/{aid}", "autores": meta.get("authors") or {},
        "categorias": meta.get("categories") or [], "etiquetas": meta.get("tags") or [],
        "tipo_asset": "models", "dimensiones_mm": meta.get("dimensions"), "resolucion_texturas": res,
        "descargado_utc": datetime.now(timezone.utc).isoformat(), "bytes_descarga": total,
        "archivo_blend": piezas[0][0], "texturas": len(piezas) - 1,
    }


def lote(ids: list[str], blender: str, salida: Path) -> int:
    trabajo = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "fuentes"
    resumen = {"ok": [], "errores": {}}
    for aid in ids:
        t0 = time.perf_counter()
        fuente, dest = trabajo / aid, salida / aid
        dest.mkdir(parents=True, exist_ok=True)
        try:
            proc = _descargar(aid, fuente)
            (dest / "procedencia.json").write_text(json.dumps(proc, ensure_ascii=False, indent=1), encoding="utf-8")
            cmd = [blender, "--background", "--factory-startup", "--disable-autoexec", str(fuente / proc["archivo_blend"]),
                   "--python-exit-code", "1", "--python", str(ESCANER), "--",
                   "--salida", str(dest / "ficha.json"), "--miniaturas", str(dest)]
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=TIEMPO_BLENDER_S)
            if r.returncode != 0 or not (dest / "ficha.json").exists():
                raise RuntimeError(f"Blender código {r.returncode}: {(r.stdout + r.stderr)[-1500:]}")
            ficha = json.loads((dest / "ficha.json").read_text(encoding="utf-8"))
            sha = hashlib.sha256((fuente / proc["archivo_blend"]).read_bytes()).hexdigest()
            ficha["procedencia"] = {**proc, "sha256_archivo": sha}
            ficha["segundos_proceso"] = round(time.perf_counter() - t0, 1)
            ficha["procesado_en"] = "github-actions"
            (dest / "ficha.json").write_text(json.dumps(ficha, ensure_ascii=False, indent=1), encoding="utf-8")
            resumen["ok"].append(aid)
            print(f"OK {aid} ({ficha['segundos_proceso']} s, {proc['texturas']} texturas)", flush=True)
        except Exception as exc:
            resumen["errores"][aid] = str(exc)[:1500]
            (dest / "error.json").write_text(json.dumps({"error": str(exc)[:3000]}, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"ERROR {aid}: {str(exc)[:300]}", flush=True)
        finally:
            subprocess.run(["rm", "-rf", str(fuente)], check=False)   # libera disco del runner
    (salida / f"_resumen_{os.environ.get('PARTE', '0')}.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("planear"); p.add_argument("--partes", type=int, default=20); p.add_argument("--limite", type=int, default=0)
    l = sub.add_parser("lote"); l.add_argument("--ids", required=True); l.add_argument("--blender", required=True)
    l.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args()
    if a.cmd == "planear":
        planear(a.partes, a.limite)
    else:
        sys.exit(lote([i for i in a.ids.split(",") if i], a.blender, a.salida))


if __name__ == "__main__":
    main()
