"""Escáner radiográfico: corre DENTRO de Blender sin interfaz y escribe la ficha técnica de un .blend.

Línea de IA de conocimiento (no es el motor adaptativo de Geoda). Solo lee el archivo: no guarda
cambios, no ejecuta scripts del .blend (se lanza con --disable-autoexec) y no usa la red.

    blender --background --factory-startup --disable-autoexec ARCHIVO.blend \
            --python-exit-code 1 --python escaner_blend.py -- --salida ficha.json [--miniaturas DIR]

La ficha (contrato amatista.ficha3d/2) describe la escena tal como está guardada y tal como queda
después de evaluar modificadores y Geometry Nodes, la calidad topológica de cada malla (bmesh) y los
árboles de nodos con sus enlaces socket → socket. La versión 2 unifica este escáner con el antiguo
decompilador_blend_53 (amatista.decomp53/1): conserva todo lo de la 1 y agrega lo que aportaba aquel.
"""
import json
import math
import os
import sys
import time
from collections import Counter

import bmesh
import bpy
from mathutils import Vector

CONTRATO = "amatista.ficha3d/2"
MAX_NODOS_DETALLE = 60          # nodos listados por árbol; el resto solo se cuenta
MAX_ENLACES_DETALLE = 60        # enlaces socket → socket listados por árbol
MAX_POLIGONOS_TOPOLOGIA = 2_000_000  # por encima no se recorre bmesh (memoria y tiempo)
PROPS_NODO_CLAVE = (
    "operation", "blend_type", "data_type", "domain", "noise_type", "distribution", "interpolation",
    "projection", "space", "mode", "input_type", "clamp_type", "feature", "distance",
)
TAMANO_MINIATURA = 256
MAX_TRIANGULOS_ALAMBRE = 1_500_000  # por encima, el alambre a 256 px es una mancha


def _args():
    """Lee --salida y --miniaturas de los argumentos después de \'--\' (los que Blender no consume)."""
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    salida, miniaturas = None, None
    for i, a in enumerate(argv):
        if a == "--salida":
            salida = argv[i + 1]
        elif a == "--miniaturas":
            miniaturas = argv[i + 1]
    if not salida:
        raise SystemExit("falta --salida ficha.json")
    return salida, miniaturas


def _valor(v):
    """Valor de una propiedad o socket como dato JSON (vectores a listas, sin objetos de Blender)."""
    if isinstance(v, (bool, int, str)) or v is None:
        return v
    if isinstance(v, float):
        return round(v, 5)
    try:
        return [round(float(x), 5) for x in v][:16]
    except TypeError:
        return getattr(v, "name", str(v))


# ------------------------------------------------------------------ geometría


def _conteo_malla(me):
    """Conteos de vértices, aristas, caras, triángulos, tipo de caras, UV y atributos de una malla. [REVISION-OPTIMIZAR] recorre los polígonos dos veces (bucle + sum)."""
    tris = quads = ngons = 0
    for p in me.polygons:
        n = p.loop_total
        if n == 3:
            tris += 1
        elif n == 4:
            quads += 1
        else:
            ngons += 1
    return {
        "vertices": len(me.vertices), "aristas": len(me.edges), "caras": len(me.polygons),
        "triangulos": sum(p.loop_total - 2 for p in me.polygons),
        "caras_tri": tris, "caras_quad": quads, "caras_ngon": ngons,
        "capas_uv": len(me.uv_layers), "atributos": len(me.attributes),
        "suavizado": bool(me.polygons) and any(p.use_smooth for p in me.polygons),
    }


def _topologia(me):
    """Calidad topológica de la malla guardada (bmesh): polos, aristas no-manifold, costuras y bordes marcados."""
    if len(me.polygons) > MAX_POLIGONOS_TOPOLOGIA:
        return {"omitida": f"más de {MAX_POLIGONOS_TOPOLOGIA:,} polígonos"}
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        valencias = Counter(min(len(v.link_edges), 6) for v in bm.verts)
        caras = len(bm.faces)
        quads = sum(1 for f in bm.faces if len(f.verts) == 4)
        return {
            "pct_quads": round(quads * 100.0 / caras, 2) if caras else 0.0,
            "polos_3": valencias.get(3, 0), "polos_5": valencias.get(5, 0), "polos_6_mas": valencias.get(6, 0),
            "aristas_no_manifold": sum(1 for e in bm.edges if not e.is_manifold),
            "costuras_uv": sum(1 for e in bm.edges if e.seam),
            "bordes_sharp": sum(1 for e in bm.edges if not e.smooth),
        }
    finally:
        bm.free()


PARAMETROS_MODIFICADOR = (
    "levels", "render_levels", "quality", "segments", "width", "limit_method", "count", "relative_offset_displace",
    "operation", "solver", "ratio", "decimate_type", "thickness", "use_mirror_merge", "mode", "voxel_size",
    "iterations", "factor", "strength", "angle_limit",
)


def _modificadores(obj):
    """Lista de modificadores con sus parámetros relevantes (los de PARAMETROS_MODIFICADOR que existan)."""
    salida = []
    for m in obj.modifiers:
        datos = {"tipo": m.type, "nombre_tipo": m.bl_rna.name, "vista": m.show_viewport, "render": m.show_render}
        for p in PARAMETROS_MODIFICADOR:
            if hasattr(m, p):
                datos[p] = _valor(getattr(m, p))
        if m.type == "NODES" and m.node_group:
            datos["grupo_nodos"] = m.node_group.name
        salida.append(datos)
    return salida


def _caja(objetos):
    """Caja envolvente en coordenadas de mundo de los objetos con geometría; None si no hay."""
    puntos = [o.matrix_world @ Vector(c) for o in objetos if o.type in {"MESH", "CURVE", "FONT", "SURFACE", "META", "CURVES", "POINTCLOUD", "VOLUME"}
              for c in o.bound_box]
    if not puntos:
        return None
    minimo = Vector((min(p.x for p in puntos), min(p.y for p in puntos), min(p.z for p in puntos)))
    maximo = Vector((max(p.x for p in puntos), max(p.y for p in puntos), max(p.z for p in puntos)))
    return minimo, maximo


# ------------------------------------------------------------------ nodos


def _arbol(nt):
    """Árbol de nodos: conteos por tipo, nodos con su configuración y entradas fijas, interfaz del grupo
    y enlaces socket → socket (ya actualizados al estándar de la versión de Blender que lo abre)."""
    tipos = Counter(n.bl_idname for n in nt.nodes)
    nodos = []
    for n in list(nt.nodes)[:MAX_NODOS_DETALLE]:
        entradas = {}
        for s in n.inputs:
            if not s.is_linked and hasattr(s, "default_value") and s.enabled:
                entradas[s.identifier] = _valor(s.default_value)
        config = {p: _valor(getattr(n, p)) for p in PROPS_NODO_CLAVE if getattr(n, p, None) not in (None, "")}
        nodos.append({"tipo": n.bl_idname, "etiqueta": n.label or "", "entradas": dict(list(entradas.items())[:12]),
                      **({"config": config} if config else {}),
                      **({"grupo": n.node_tree.name} if getattr(n, "node_tree", None) else {})})
    enlaces = [{"desde_nodo": l.from_node.bl_idname, "desde_socket": l.from_socket.name,
                "hacia_nodo": l.to_node.bl_idname, "hacia_socket": l.to_socket.name}
               for l in list(nt.links)[:MAX_ENLACES_DETALLE] if l.is_valid]
    interfaz = [{"in_out": it.in_out, "nombre": it.name, "tipo": getattr(it, "socket_type", "")}
                for it in getattr(getattr(nt, "interface", None), "items_tree", [])
                if getattr(it, "item_type", "") == "SOCKET"][:20]
    return {
        "nodos": len(nt.nodes), "enlaces": len(nt.links), "tipos": dict(tipos.most_common()),
        "detalle": nodos, "nodos_omitidos": max(0, len(nt.nodes) - MAX_NODOS_DETALLE),
        "lista_enlaces": enlaces, "interfaz": interfaz,
    }


def _materiales():
    """Materiales en uso con su árbol de nodos e imágenes."""
    salida = []
    for mat in bpy.data.materials:
        if mat.users == 0:
            continue
        d = {"nombre": mat.name, "usa_nodos": bool(mat.node_tree), "blend": getattr(mat, "surface_render_method", "")}
        if mat.node_tree:
            d["arbol"] = _arbol(mat.node_tree)
            d["imagenes"] = sorted({n.image.name for n in mat.node_tree.nodes if n.bl_idname == "ShaderNodeTexImage" and n.image})
        salida.append(d)
    return salida


def _imagenes():
    """Imágenes en uso (tamaño, espacio de color, si está empaquetada); nunca guarda la ruta completa."""
    salida = []
    for img in bpy.data.images:
        if img.users == 0 or img.type not in {"IMAGE", "UV_TEST"}:
            continue
        ancho, alto = img.size[:]
        salida.append({
            "nombre": img.name, "ancho": ancho, "alto": alto, "empaquetada": bool(img.packed_file),
            "archivo": os.path.basename(img.filepath) if img.filepath else "",  # solo el nombre, nunca la ruta
            "espacio_color": img.colorspace_settings.name, "encontrada": ancho > 0,
            "megapixeles": round(ancho * alto / 1e6, 2),
        })
    return salida


# ------------------------------------------------------------------ miniaturas


def _alambre_temporal(objetos, radio):
    """Modificadores Wireframe solo en memoria (el .blend no se guarda): el render final de Workbench
    no dibuja el modo alambre de la vista 3D, así que las aristas se vuelven geometría delgada."""
    agregados = []
    for o in objetos:
        if o.type == "MESH" and not o.hide_render:
            m = o.modifiers.new("_ficha_alambre", "WIREFRAME")
            m.thickness = radio * 0.006
            m.use_relative_offset = False
            m.use_even_offset = False
            agregados.append((o, m))
    return agregados


def _miniaturas(carpeta, caja, triangulos_evaluados=0):
    """Render Workbench 256×256 en sólido y alambre, con una cámara temporal que encuadra la escena."""
    if not carpeta or caja is None:
        return []
    os.makedirs(carpeta, exist_ok=True)
    escena = bpy.context.scene
    minimo, maximo = caja
    centro = (minimo + maximo) / 2
    radio = max((maximo - minimo).length / 2, 1e-3)
    cam_datos = bpy.data.cameras.new("_ficha_cam")
    cam_datos.lens = 50
    cam = bpy.data.objects.new("_ficha_cam", cam_datos)
    escena.collection.objects.link(cam)
    direccion = Vector((1.0, -1.2, 0.8)).normalized()
    distancia = radio / math.sin(cam_datos.angle / 2 * 0.9) if cam_datos.angle else radio * 3
    cam.location = centro + direccion * distancia
    cam.rotation_euler = (centro - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam_datos.clip_end = distancia + radio * 4
    escena.camera = cam
    r = escena.render
    r.engine = "BLENDER_WORKBENCH"
    r.resolution_x = r.resolution_y = TAMANO_MINIATURA
    r.resolution_percentage = 100
    r.film_transparent = True
    if hasattr(r.image_settings, "media_type"):
        r.image_settings.media_type = "IMAGE"   # 5.x: si el .blend se guardó con salida de video, PNG no existe
    r.image_settings.file_format = "PNG"
    salida = []
    sombreado = escena.display.shading
    sombreado.type = "SOLID"
    sombreado.light = "STUDIO"
    for modo in ("solido", "alambre"):
        agregados = []
        if modo == "alambre":
            if triangulos_evaluados > MAX_TRIANGULOS_ALAMBRE:
                salida.append({"modo": modo, "omitida": f"más de {MAX_TRIANGULOS_ALAMBRE:,} triángulos: no se distinguiría"})
                continue
            agregados = _alambre_temporal(list(escena.objects), radio)
            sombreado.color_type = "SINGLE"
            sombreado.single_color = (0.12, 0.12, 0.14)
        else:
            sombreado.color_type = "TEXTURE"   # la textura de color real; sin textura cae al color del material
        ruta = os.path.join(carpeta, f"{modo}.png")
        r.filepath = ruta
        try:
            bpy.ops.render.render(write_still=True)
            salida.append({"modo": modo, "archivo": os.path.basename(ruta), "tamano": TAMANO_MINIATURA})
        except RuntimeError as e:  # sin contexto gráfico: la ficha sale igual, sin miniatura
            salida.append({"modo": modo, "error": str(e)[:200]})
        finally:
            for o, m in agregados:
                o.modifiers.remove(m)
    bpy.data.objects.remove(cam)
    bpy.data.cameras.remove(cam_datos)
    return salida


# ------------------------------------------------------------------ ficha


def radiografiar(miniaturas=None):
    """Construye la ficha amatista.ficha3d/2 de la escena abierta (y miniaturas si se pide carpeta)."""
    t0 = time.perf_counter()
    escena = bpy.context.scene
    dg = bpy.context.evaluated_depsgraph_get()
    objetos = list(escena.objects)
    tipos = Counter(o.type for o in objetos)
    mallas, total_base, total_eval = [], Counter(), Counter()
    for o in objetos:
        if o.type != "MESH":
            continue
        base = _conteo_malla(o.data)
        ev = o.evaluated_get(dg)
        me_ev = ev.to_mesh()
        evaluado = _conteo_malla(me_ev) if me_ev else base
        ev.to_mesh_clear()
        for k in ("vertices", "caras", "triangulos"):
            total_base[k] += base[k]
            total_eval[k] += evaluado[k]
        mallas.append({
            "objeto": o.name, "dimensiones_m": [round(x, 4) for x in o.dimensions],
            "escala": [round(x, 4) for x in o.scale], "escala_aplicada": all(abs(s - 1) < 1e-4 for s in o.scale),
            "base": base, "evaluada": evaluado, "topologia": _topologia(o.data), "modificadores": _modificadores(o),
            "materiales": [s.material.name for s in o.material_slots if s.material],
        })
    caja = _caja(objetos)
    instancias = sum(1 for i in dg.object_instances if i.is_instance)

    def _grupos(tipo):
        # También los grupos sin usuarios: en las bibliotecas de assets son justo lo que se quiere conocer.
        return [{"nombre": g.name, "en_uso": g.users > 0, "es_asset": bool(getattr(g, "asset_data", None)), **_arbol(g)}
                for g in bpy.data.node_groups if g.bl_idname == tipo and len(g.nodes) >= 2]

    grupos_gn = _grupos("GeometryNodeTree")
    cuenta_mods = Counter(m["tipo"] for ma in mallas for m in ma["modificadores"])
    ficha = {
        "contrato": CONTRATO,
        "blender": bpy.app.version_string,
        "archivo": os.path.basename(bpy.data.filepath),
        "escena": {
            "unidades": escena.unit_settings.system, "escala_unidad": round(escena.unit_settings.scale_length, 5),
            "objetos": len(objetos), "por_tipo": dict(tipos), "colecciones": len(bpy.data.collections),
            "instancias_evaluadas": instancias,
            "dimensiones_m": [round(x, 4) for x in (caja[1] - caja[0])] if caja else None,
            "motor_guardado": escena.render.engine,
            "fotogramas": [escena.frame_start, escena.frame_end],
        },
        "totales": {"base": dict(total_base), "evaluada": dict(total_eval),
                    "factor_modificadores": round(total_eval["triangulos"] / total_base["triangulos"], 2) if total_base["triangulos"] else None},
        "modificadores": dict(cuenta_mods),
        "mallas": mallas,
        "geometry_nodes": grupos_gn,
        "grupos_shader": _grupos("ShaderNodeTree"),
        "materiales": _materiales(),
        "imagenes": _imagenes(),
        "animacion": {"acciones": len(bpy.data.actions), "armaduras": tipos.get("ARMATURE", 0),
                      "huesos": sum(len(a.bones) for a in bpy.data.armatures)},
        "miniaturas": _miniaturas(miniaturas, caja, total_eval["triangulos"]),
        "segundos": None,
    }
    ficha["segundos"] = round(time.perf_counter() - t0, 2)
    return ficha


def main():
    """Punto de entrada dentro de Blender: escribe la ficha JSON en --salida."""
    salida, miniaturas = _args()
    ficha = radiografiar(miniaturas)
    with open(salida, "w", encoding="utf-8") as f:
        json.dump(ficha, f, ensure_ascii=False, indent=1)
    print(f"FICHA_OK {salida} · {ficha['totales']['evaluada'].get('triangulos', 0)} triángulos evaluados · {ficha['segundos']} s")


if __name__ == "__main__":
    main()
